"""Resumo da manhã (fase do piloto): o que foi apontado a cada gestor em cada dia.

Guarda os itens para o botão "Ver resumo" da mensagem modelo, para os botões de ação
de cada item e para não repetir no dia seguinte o que o gestor marcou como já visto.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk


class ResumoDiario(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    __tablename__ = "resumos_diarios"
    __table_args__ = (
        UniqueConstraint("usuario_id", "data", name="uq_resumos_diarios_usuario_data"),
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_resumos_diarios_usuario",
            ondelete="CASCADE",
        ),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    data: Mapped[date] = mapped_column(Date, nullable=False)  # dia local (Brasília)
    # enviado | aguardando_ver (foi a mensagem modelo) | visto | sem_itens | adiado
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    itens: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    vistos: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)  # chaves
    enviado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def itens_validos(self) -> list[dict[str, Any]]:
        return [i for i in self.itens or [] if "chave" in i]

    def relatorios(self) -> list[str]:
        return [i["relatorio"] for i in self.itens or [] if "relatorio" in i]

    def resultado(self) -> str | None:
        return next((i["resultado"] for i in self.itens or [] if "resultado" in i), None)


class ResumoSemanal(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Resumo da semana do time para o dono e os coordenadores (equipe.py, semanal.py).

    Guarda as mensagens para o botão "Ver resumo" quando a segunda chega fora da janela
    de 24 horas e só a mensagem modelo pode ser enviada.
    """

    __tablename__ = "resumos_semanais"
    __table_args__ = (
        UniqueConstraint("usuario_id", "semana", name="uq_resumos_semanais_usuario_semana"),
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_resumos_semanais_usuario",
            ondelete="CASCADE",
        ),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    semana: Mapped[date] = mapped_column(Date, nullable=False)  # segunda-feira da semana
    status: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # enviado | aguardando_ver | visto
    textos: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    enviado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConviteTime(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Convite do dono (ou coordenador) para um gestor entrar no time da agência.

    O gestor só entra se aceitar: as contas vêm do Facebook dele, e o dono passa a
    acompanhá-las. Vale 7 dias.
    """

    __tablename__ = "convites_time"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "convidado_por_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_convites_time_convidado_por",
            ondelete="CASCADE",
        ),
    )

    convidado_por_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    telefone: Mapped[str] = mapped_column(String(15), nullable=False, index=True)
    nome: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # pendente | aceito | recusado
    expira_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    mostrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    respondido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Acompanhamento(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Problema apontado ao gestor, a solução combinada e quando conferir se resolveu.

    Cada problema tem uma escada de soluções (resumo/acompanhamento.py). O gestor escolhe
    uma; no dia marcado, o resumo da manhã confere: resolveu, encerra; não resolveu, traz o
    próximo degrau; acabou a escada, diz isso e encerra. Enquanto está aberto, o mesmo
    problema não volta como alerta novo.

    status: proposto (opção mostrada, gestor ainda não escolheu) | aberto (combinado,
    esperando a data) | resolvido | esgotado (escada acabou) | nao_resolvido (combinado na
    conversa; o gestor disse que não resolveu) | encerrado.
    """

    __tablename__ = "acompanhamentos"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_acompanhamentos_usuario",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_acompanhamentos_conta",
            ondelete="CASCADE",
        ),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    chave: Mapped[str] = mapped_column(String(300), nullable=False)
    tipo: Mapped[str] = mapped_column(String(30), nullable=False)  # tipo do problema ou "livre"
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    passo: Mapped[int] = mapped_column(nullable=False, default=0)
    reavaliar_em: Mapped[date | None] = mapped_column(Date)
    objetos: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    # o que vale para o texto do retorno: nome da conta, custo de antes, problema e solução
    contexto: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    historico: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)


class RelatorioDiario(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Relatório diário de uma conta para um gestor (resumo/relatorio.py): vem todo dia,
    sem pedir; a linha guarda o último envio e se o gestor desligou essa conta."""

    __tablename__ = "relatorios_diarios"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_relatorios_diarios_usuario",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_relatorios_diarios_conta",
            ondelete="CASCADE",
        ),
        UniqueConstraint("usuario_id", "conta_id", name="uq_relatorios_diarios_usuario_conta"),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    ultimo_envio: Mapped[date | None] = mapped_column(Date)  # dia do relatório já enviado
    ativo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True,
                                        server_default="true")  # fmt: skip
