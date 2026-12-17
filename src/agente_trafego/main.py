import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.canais.conexao import retomar_boas_vindas
from agente_trafego.canais.conexao import router as conexao_router
from agente_trafego.canais.privacidade import router as privacidade_router
from agente_trafego.canais.whatsapp.webhook import router as whatsapp_router
from agente_trafego.conhecimento import carregar_base
from agente_trafego.db.session import get_session
from agente_trafego.escrita.lote import retomar_lotes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI):
    # A base de conhecimento é validada ao subir: item malformado impede a API de iniciar.
    app.state.conhecimento = carregar_base()
    logging.getLogger(__name__).info(
        "base de conhecimento %s carregada", app.state.conhecimento.versao
    )
    # Termina boas-vindas que um reinício do servidor interrompeu (deploy no meio).
    retomada = asyncio.create_task(retomar_boas_vindas())
    # Termina lotes de criativos que um reinício interrompeu no meio.
    lotes = asyncio.create_task(retomar_lotes())
    yield
    retomada.cancel()
    lotes.cancel()


app = FastAPI(title="Agente de Tráfego", version="0.1.0", lifespan=ciclo_de_vida)
app.include_router(whatsapp_router)
app.include_router(conexao_router)
app.include_router(privacidade_router)

Sessao = Annotated[AsyncSession, Depends(get_session)]


@app.get("/health")
async def health(session: Sessao) -> dict:
    await session.execute(text("select 1"))
    return {"status": "ok", "db": "ok"}
