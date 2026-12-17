"""Chamada à Messages API do Claude, comum aos provedores (Bedrock e API direta).

`estruturar` usa a saída estruturada da API (o schema do modelo Pydantic vai em
`output_config.format`) e valida a resposta. Se a validação falhar, repete até 2 vezes
mostrando o erro ao modelo (ARQUITETURA.md, seção 12.1, item 1) e depois desiste com
`FormatoInvalido`, para o grafo cair numa resposta controlada.

O schema vai com todos os campos obrigatórios (`formato_enviado`): a saída estruturada
recusa schemas com muitos campos opcionais ("Schema is too complex"), e campo que não se
aplica continua podendo vir nulo. A resposta volta para o modelo original.
"""

import functools
import logging
from typing import Any

from pydantic import BaseModel, Field, ValidationError, create_model

from agente_trafego.llm.base import (
    ChamadaFerramenta,
    Executor,
    FormatoInvalido,
    LLMRecusou,
    RespostaAgente,
    RespostaLLM,
    T,
)

log = logging.getLogger(__name__)

TENTATIVAS_FORMATO = 3  # a primeira e mais duas


@functools.cache
def formato_enviado(formato: type[BaseModel]) -> type[BaseModel]:
    """O mesmo formulário com todos os campos obrigatórios (tipos e descrições iguais)."""
    campos = {
        nome: (f.annotation, Field(..., description=f.description))
        for nome, f in formato.model_fields.items()
    }
    return create_model(formato.__name__, __doc__=formato.__doc__, **campos)


class ClaudeMensagens:
    def __init__(
        self,
        cliente: Any,
        modelo: str,
        effort: str,
        extra: dict[str, Any] | None = None,
        *,
        modelo_rapido: str | None = None,
        effort_rapido: str = "low",
    ):
        self.cliente = cliente
        self.modelo = modelo
        self.effort = effort
        self.extra = extra or {}
        self.modelo_rapido = modelo_rapido or modelo
        self.effort_rapido = effort_rapido
        self.uso: dict[str, dict[str, int]] = {}  # por modelo: tokens de entrada e saída

    def _contar(self, modelo: str, resp: Any) -> None:
        u = getattr(resp, "usage", None)
        if u is None:
            return
        total = self.uso.setdefault(modelo, {"entrada": 0, "saida": 0})
        total["entrada"] += getattr(u, "input_tokens", 0) or 0
        total["saida"] += getattr(u, "output_tokens", 0) or 0

    async def estruturar(
        self,
        mensagens: list[dict[str, Any]],
        formato: type[T],
        *,
        system: str | None = None,
        rapido: bool = False,
        max_tokens: int = 8000,
    ) -> T:
        modelo = self.modelo_rapido if rapido else self.modelo
        effort = self.effort_rapido if rapido else self.effort
        kwargs = dict(self.extra)
        if system:
            kwargs["system"] = system
        conversa = list(mensagens)
        erro = None
        for _ in range(TENTATIVAS_FORMATO):
            try:
                resp = await self.cliente.beta.messages.parse(
                    model=modelo,
                    max_tokens=max_tokens,
                    output_config={"effort": effort},
                    output_format=formato_enviado(formato),
                    messages=conversa,
                    **kwargs,
                )
            except ValidationError as e:
                erro = str(e)
            else:
                self._contar(modelo, resp)
                if resp.stop_reason == "refusal":
                    raise LLMRecusou(getattr(resp.stop_details, "explanation", None) or "recusa")
                if resp.parsed_output is not None:
                    return formato.model_validate(resp.parsed_output.model_dump())
                erro = f"resposta incompleta (stop_reason={resp.stop_reason})"
            conversa = [
                *mensagens,
                {"role": "user", "content": f"A resposta anterior não passou na validação: "
                 f"{erro[:800]}. Responda de novo seguindo o formato."},
            ]  # fmt: skip
        raise FormatoInvalido(erro or "formato inválido")

    async def gerar(
        self,
        mensagens: list[dict[str, Any]],
        *,
        system: str | None = None,
        max_tokens: int = 16000,
    ) -> RespostaLLM:
        # Opus 5.5: o thinking é sempre adaptativo; a profundidade é controlada pelo effort.
        kwargs = dict(self.extra)
        if system:
            kwargs["system"] = system
        resp = await self.cliente.beta.messages.create(
            model=self.modelo,
            max_tokens=max_tokens,
            output_config={"effort": self.effort},
            messages=mensagens,
            **kwargs,
        )
        if resp.stop_reason == "refusal":
            raise LLMRecusou(getattr(resp.stop_details, "explanation", None) or "recusa")
        texto = "".join(b.text for b in resp.content if b.type == "text")
        return RespostaLLM(
            texto=texto,
            modelo=resp.model,
            tokens_entrada=resp.usage.input_tokens,
            tokens_saida=resp.usage.output_tokens,
        )

    async def ping(self) -> RespostaLLM:
        """Chamada mínima para validar credenciais e acesso ao modelo."""
        return await self.gerar(
            [{"role": "user", "content": "Responda apenas: OK"}], max_tokens=1024
        )

    async def agir(
        self,
        mensagens: list[dict[str, Any]],
        *,
        system: str,
        ferramentas: list[dict[str, Any]],
        executar: Executor,
        max_rodadas: int = 10,
        max_tokens: int = 4000,
    ) -> RespostaAgente:
        """Ciclo de ferramentas: o modelo pede consultas, o código executa, até ele responder.

        As ferramentas são todas de leitura e o código confere cada entrada (permissão,
        conta, objeto). Depois de `max_rodadas` rodadas com consultas, a última chamada vai
        com `tool_choice: none`: o modelo responde com o que já tem, sem saber de limite
        nenhum (com `max_rodadas=0`, responde sem consultar nada).
        """
        conversa = list(mensagens)
        chamadas: list[ChamadaFerramenta] = []
        kwargs = dict(self.extra)
        texto = ""
        for rodada in range(max_rodadas + 1):
            sem_consulta = {"tool_choice": {"type": "none"}} if rodada >= max_rodadas else {}
            resp = await self.cliente.beta.messages.create(
                model=self.modelo,
                max_tokens=max_tokens,
                output_config={"effort": self.effort},
                system=system,
                tools=ferramentas,
                messages=conversa,
                **sem_consulta,
                **kwargs,
            )
            self._contar(self.modelo, resp)
            if resp.stop_reason == "refusal":
                raise LLMRecusou(getattr(resp.stop_details, "explanation", None) or "recusa")
            texto = "".join(b.text for b in resp.content if b.type == "text")
            usos = [b for b in resp.content if b.type == "tool_use"]
            if not usos:
                return RespostaAgente(texto, chamadas)
            conversa.append({"role": "assistant", "content": [_bloco(b) for b in resp.content]})
            resultados = []
            for u in usos:
                entrada = u.input if isinstance(u.input, dict) else {}
                try:
                    saida = await executar(u.name, entrada)
                except Exception:  # erro de uma consulta não derruba a conversa
                    log.exception("ferramenta %s falhou", u.name)
                    saida = "erro ao consultar: tente outra consulta ou responda sem ela"
                chamadas.append(ChamadaFerramenta(u.name, entrada, _so_texto(saida)))
                resultados.append({"type": "tool_result", "tool_use_id": u.id, "content": saida})
            conversa.append({"role": "user", "content": resultados})
        return RespostaAgente(texto, chamadas)


def _so_texto(saida: str | list[dict[str, Any]]) -> str:
    if isinstance(saida, str):
        return saida
    return "\n".join(b.get("text", "") for b in saida if b.get("type") == "text")


def _bloco(b: Any) -> dict[str, Any]:
    """Bloco da resposta de volta para o histórico (texto, ferramenta ou raciocínio)."""
    if b.type == "text":
        return {"type": "text", "text": b.text}
    if b.type == "tool_use":
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
    return b.model_dump(exclude_none=True)
