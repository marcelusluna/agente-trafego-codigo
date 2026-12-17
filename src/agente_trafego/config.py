from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = "postgresql+asyncpg://localhost:5432/agente_trafego"
    # Na AWS o banco vem em partes do segredo gerado pelo RDS (Secrets Manager). Com DB_HOST
    # preenchido, a DATABASE_URL é montada a partir delas.
    db_host: str = ""
    db_port: int = 5432
    db_name: str = "agente_trafego"
    db_user: str = ""
    db_password: SecretStr = SecretStr("")

    # Provedor do Claude: "bedrock" (AWS, endpoint de mensagens), "bedrock_classico" (AWS,
    # InvokeModel com perfis de inferência, para contas que só têm modelos por esse caminho)
    # ou "anthropic" (API direta da Anthropic)
    llm_provider: Literal["bedrock", "bedrock_classico", "anthropic"] = "bedrock"

    aws_region: str = "us-east-1"
    aws_profile: str | None = None
    bedrock_model_id: str = "anthropic.claude-opus-5-5"
    bedrock_fallback_model_id: str | None = "anthropic.claude-opus-4-8"
    bedrock_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # Conta e região do Bedrock, quando diferentes das do resto da AWS (KMS, S3). Na AWS,
    # enquanto a conta de produção não tem os modelos liberados, o perfil assume um papel
    # na conta que tem.
    bedrock_aws_profile: str | None = None
    bedrock_aws_region: str | None = None

    # API direta da Anthropic (usada quando llm_provider = "anthropic")
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_model_id: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # Fallback no servidor quando o modelo recusa (escolhe o modelo pela categoria da recusa)
    anthropic_fallbacks: bool = True

    # Modelo rápido: entende o pedido do gestor em toda mensagem (ARQUITETURA.md, seção
    # 7.2). O modelo principal (acima) redige análises e causas, onde a qualidade pesa.
    anthropic_modelo_rapido: str = "claude-sonnet-5-5"
    bedrock_modelo_rapido: str = "anthropic.claude-sonnet-5-5"
    effort_rapido: Literal["low", "medium", "high", "xhigh", "max"] = "low"

    # Bedrock clássico (llm_provider = "bedrock_classico"): ids de perfil de inferência.
    # Padrão: o que a conta de testes tem liberado hoje (Sonnet 4.6 nos dois papéis).
    bedrock_classico_modelo: str = "us.anthropic.claude-sonnet-4-6"
    bedrock_classico_modelo_rapido: str = "us.anthropic.claude-sonnet-4-6"

    # Transcrição de áudio do WhatsApp: "aws" usa o Amazon Transcribe com o bucket abaixo
    # (o áudio fica no S3 antes de qualquer processamento, seção 5.3). "nenhum" responde
    # pedindo texto.
    transcricao_provider: Literal["nenhum", "aws"] = "nenhum"
    transcricao_bucket: str = ""

    # Criptografia de tokens das plataformas (ARQUITETURA.md, seção 11.1): "kms" em produção.
    # "local" usa uma chave AES-256 do .env e só é aceito fora de produção.
    cripto_provider: Literal["local", "kms"] = "local"
    cripto_chave_local: SecretStr = SecretStr("")  # base64 de 32 bytes
    kms_key_id: str = ""  # ARN ou alias da chave KMS (ex.: alias/agente-trafego-tokens)

    # Meta Marketing API. App ID/Secret são opcionais, mas recomendados:
    # habilitam o appsecret_proof e a checagem de validade e permissões do token.
    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    meta_graph_version: str = "v27.0"
    # Login do Facebook para Empresas: ID da configuração criada no app da Meta. Sem ele,
    # o login pede as permissões de anúncios pelo escopo clássico.
    meta_login_config_id: str = ""
    # Desligamento de emergência da escrita na Meta: desligado, a IA não cria nem altera
    # nada nas contas (só analisa). Em produção é ligado pela infraestrutura.
    meta_escrita_ativa: bool = False

    # Endereço público da API (o retorno do login da Meta volta para cá), sem barra final.
    app_url_publica: str = ""
    # Número desconhecido que escreve no WhatsApp ganha um espaço e recebe o botão de
    # conexão. Desligado, a plataforma ignora quem não foi cadastrado.
    whatsapp_aceitar_novos: bool = True
    # Páginas de privacidade e exclusão de dados: só ficam públicas depois de revisadas.
    paginas_legais_publicadas: bool = False
    privacidade_email: str = ""

    # WhatsApp Cloud API (um número da plataforma atende todos os usuários)
    whatsapp_verify_token: SecretStr = SecretStr("")
    whatsapp_app_secret: SecretStr = SecretStr("")
    whatsapp_access_token: SecretStr = SecretStr("")
    whatsapp_phone_number_id: str = ""
    whatsapp_intervalo_mensagens: float = 3.0  # pausa mínima entre mensagens de uma resposta
    whatsapp_agrupar_segundos: float = 10.0  # espera para juntar mensagens seguidas do gestor
    whatsapp_agrupar_midia_segundos: float = 20.0  # espera para juntar fotos e vídeos de um lote
    whatsapp_graph_version: str = "v23.0"

    @model_validator(mode="after")
    def _montar_database_url(self) -> "Settings":
        if self.db_host:
            senha = quote(self.db_password.get_secret_value(), safe="")
            self.database_url = (
                f"postgresql+asyncpg://{quote(self.db_user, safe='')}:{senha}"
                f"@{self.db_host}:{self.db_port}/{self.db_name}"
            )
        return self

    @property
    def bedrock_perfil(self) -> str | None:
        return self.bedrock_aws_profile or self.aws_profile

    @property
    def bedrock_regiao(self) -> str:
        return self.bedrock_aws_region or self.aws_region


@lru_cache
def get_settings() -> Settings:
    return Settings()
