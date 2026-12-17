"""LLM de mentira para os testes dos grafos e do webhook: devolve respostas roteirizadas."""

from agente_trafego.grafos.comando.oferta import FatoOferta
from agente_trafego.grafos.comando.pedido import Pedido, TipoPedido
from agente_trafego.llm.base import ChamadaFerramenta, RespostaAgente, RespostaLLM


class FakeLLM:
    def __init__(self, texto: str = "Resposta do agente", erro: Exception | None = None):
        self.texto, self.erro = texto, erro
        self.pedidos: list[Pedido] = []
        self.ofertas: list[FatoOferta] = []  # oferta de anotação depois do copiloto
        # cada roteiro do copiloto: ([(ferramenta, entrada), ...], texto final)
        self.roteiros: list[tuple[list[tuple[str, dict]], str]] = []
        self.agentes: list[dict] = []
        self.chamadas: list[dict] = []

    async def gerar(self, mensagens, *, system=None, max_tokens=16000):
        self.chamadas.append({"mensagens": mensagens, "system": system, "formato": None})
        if self.erro:
            raise self.erro
        return RespostaLLM(self.texto, "fake", 1, 1)

    async def estruturar(self, mensagens, formato, *, system=None, rapido=False, max_tokens=8000):
        self.chamadas.append(
            {"mensagens": mensagens, "system": system, "formato": formato, "rapido": rapido}
        )
        if self.erro:
            raise self.erro
        if formato is Pedido:
            return self.pedidos.pop(0) if self.pedidos else Pedido(tipo=TipoPedido.CONVERSA)
        if formato is FatoOferta:
            return self.ofertas.pop(0) if self.ofertas else FatoOferta(anotar=False)
        raise AssertionError(f"formato inesperado: {formato}")

    async def agir(self, mensagens, *, system, ferramentas, executar, max_rodadas=10,
                   max_tokens=4000):  # fmt: skip
        chamada = {"mensagens": mensagens, "system": system, "ferramentas": ferramentas,
                   "resultados": []}  # fmt: skip
        self.agentes.append(chamada)
        if self.erro:
            raise self.erro
        consultas, texto = self.roteiros.pop(0) if self.roteiros else ([], self.texto)
        feitas = []
        for nome, entrada in consultas:
            saida = await executar(nome, entrada)
            chamada["resultados"].append(saida)
            feitas.append(ChamadaFerramenta(nome, entrada, saida))
        return RespostaAgente(texto, feitas)

    def de(self, formato) -> list[dict]:
        return [c for c in self.chamadas if c["formato"] is formato]
