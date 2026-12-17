import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKeyConstraint, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum


class Plataforma(enum.StrEnum):
    META = "meta"
    GOOGLE_ADS = "google_ads"
    GA4 = "ga4"


class StatusConexao(enum.StrEnum):
    ATIVA = "ativa"
    EXPIRADA = "expirada"  # token vencido ou revogado; o admin precisa reconectar
    DESCONECTADA = "desconectada"


class Conexao(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Facebook (ou Google) de um usuário conectado à plataforma (ARQUITETURA.md, 4.3).

    Uma conexão por usuário e plataforma: o token é o do próprio usuário, e ele enxerga
    exatamente as contas que o perfil dele enxerga na Meta. O token fica só cifrado.
    """

    __tablename__ = "conexoes"
    __table_args__ = (
        UniqueConstraint("usuario_id", "plataforma", name="uq_conexoes_usuario_id_plataforma"),
        UniqueConstraint("organizacao_id", "id", name="uq_conexoes_organizacao_id_id"),
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_conexoes_usuario",
            ondelete="CASCADE",
        ),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)

    plataforma: Mapped[Plataforma] = mapped_column(
        pg_enum(Plataforma, "plataforma"), nullable=False
    )
    token_criptografado: Mapped[str] = mapped_column(Text, nullable=False)
    business_id: Mapped[str | None] = mapped_column(String(64))
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Quando o primeiro resumo depois da conexão foi entregue. Vazio = a ser retomado se o
    # servidor reiniciar no meio da coleta (canais/conexao.py, retomar_boas_vindas).
    boas_vindas_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Só o login pelo botão começa boas-vindas; a atualização de acessos (rotina diária,
    # "atualiza minhas contas") nunca mexe nestas duas datas.
    boas_vindas_iniciada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Último aviso de que o acesso vai vencer (rotina diária, rotina/avisos.py).
    aviso_vencimento_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ID do usuário na Meta (escopo do app): é por ele que a Meta pede desautorização e
    # exclusão de dados (canais/privacidade.py).
    meta_usuario_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[StatusConexao] = mapped_column(
        pg_enum(StatusConexao, "status_conexao"), nullable=False, default=StatusConexao.ATIVA
    )
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AcessoConta(OrganizacaoScoped, Base):
    """Conta de anúncio que o Facebook de um usuário enxerga (atualizado a cada conexão)."""

    __tablename__ = "acessos_conta"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_acessos_conta_usuario",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_acessos_conta_conta",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "conexao_id"],
            ["conexoes.organizacao_id", "conexoes.id"],
            name="fk_acessos_conta_conexao",
            ondelete="CASCADE",
        ),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    conexao_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    visto_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LinkConexao(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Link de uso único que leva o usuário do WhatsApp ao login do Facebook.

    Só o hash do segredo do link é gravado. Vale 15 minutos e uma vez (seção 5.4).
    """

    __tablename__ = "links_conexao"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_links_conexao_usuario",
            ondelete="CASCADE",
        ),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    segredo_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expira_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    usado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PedidoExclusao(Base):
    """Pedido de exclusão de dados recebido da Meta (quem removeu o app no Facebook).
    Sem organização: chega antes de sabermos de quem é, e a confirmação é pública."""

    __tablename__ = "pedidos_exclusao"

    codigo: Mapped[str] = mapped_column(String(32), primary_key=True)
    meta_usuario_id: Mapped[str] = mapped_column(String(64), nullable=False)
    conexoes_removidas: Mapped[int] = mapped_column(nullable=False, default=0)
    recebido_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
