import enum
import uuid

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum


class DirecaoMensagem(enum.StrEnum):
    ENTRADA = "entrada"
    SAIDA = "saida"


class MensagemWhatsApp(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Mensagens trocadas com um usuário pelo número da plataforma.

    `usuario_id` diz de qual conversa a mensagem faz parte (uma organização tem várias
    pessoas). `wa_message_id` único evita processar duas vezes a mesma mensagem quando
    a Meta reenvia o webhook.
    """

    __tablename__ = "mensagens_whatsapp"

    usuario_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("usuarios.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    wa_message_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    direcao: Mapped[DirecaoMensagem] = mapped_column(
        pg_enum(DirecaoMensagem, "direcao_mensagem"), nullable=False
    )
    tipo: Mapped[str] = mapped_column(String(30), nullable=False)
    conteudo: Mapped[str | None] = mapped_column(Text)
    # Foto ou vídeo recebido: {"id", "mime"} para baixar depois (lote de criativos).
    midia: Mapped[dict | None] = mapped_column(JSONB)
