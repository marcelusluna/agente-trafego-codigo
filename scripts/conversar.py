"""Conversa com o copiloto pelo terminal: o mesmo caminho do WhatsApp (etapa 5).

Uso:
  uv run python scripts/conversar.py --telefone 5511999998888

Escreva como escreveria no WhatsApp. Para responder a uma pergunta com botões, digite o
número da opção, o nome, "sim" ou "não". Ctrl+C ou "sair" encerra.

Usa o LLM configurado no .env (LLM_PROVIDER) e grava a conversa como se fosse o WhatsApp
(mensagens com id "local-..."), para o histórico funcionar. Nada é alterado na Meta.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime

from agente_trafego.config import get_settings
from agente_trafego.conhecimento import carregar_base
from agente_trafego.db.models import DirecaoMensagem
from agente_trafego.db.repositorios import registrar_mensagem, usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.grafos.entrada.grafo import Contexto, novo_id, parece_segredo, processar
from agente_trafego.llm.fabrica import criar_llm


async def main(telefone: str) -> int:
    settings = get_settings()
    ctx = Contexto(llm=criar_llm(settings), base=carregar_base(),
                   usar_rascunhos=settings.app_env != "prod")  # fmt: skip
    sm = get_sessionmaker()
    async with sm() as s:
        achado = await usuario_por_telefone(s, telefone)
    if achado is None:
        print("Telefone não cadastrado.", file=sys.stderr)
        return 1
    usuario, _ = achado
    print(f"Conversando como {usuario.nome}. Digite 'sair' para encerrar.\n")
    while True:
        try:
            texto = await asyncio.to_thread(input, "você> ")
        except (EOFError, KeyboardInterrupt):
            break
        if texto.strip().lower() in {"sair", "exit", "quit"}:
            break
        async with sm() as s:
            await registrar_mensagem(
                s, organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                wa_message_id=novo_id(), direcao=DirecaoMensagem.ENTRADA, tipo="text",
                conteudo=None if parece_segredo(texto) else texto,
            )  # fmt: skip
            saida = await processar(s, usuario, texto, agora=datetime.now(UTC), ctx=ctx)
            for t in saida.textos:
                await registrar_mensagem(
                    s, organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                    wa_message_id=novo_id(), direcao=DirecaoMensagem.SAIDA, tipo="text",
                    conteudo=t,
                )  # fmt: skip
            await s.commit()
        for t in saida.textos:
            print(f"\nIA> {t}")
        for i, b in enumerate(saida.botoes, 1):
            print(f"   [{i}] {b.titulo}  (digite: {b.id})")
        print()
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--telefone", required=True)
    sys.exit(asyncio.run(main(p.parse_args().telefone)))
