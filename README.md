# Agente de Tráfego

Plataforma em que uma IA opera contas de anúncio de muitos clientes ao mesmo tempo, com poucos
gestores supervisionando (Luna Consulting).

Esta é a versão pública do código. A documentação de arquitetura, a infraestrutura de produção
e a base de conhecimento completa ficam em um repositório privado; as referências a
"ARQUITETURA.md" nos comentários do código apontam para esse documento. A pasta
`conhecimento/` traz só um item de exemplo por playbook.

## Arquitetura em uma página

```
Canais (WhatsApp, Slack, cockpit)
  → Grafo de Entrada            normaliza, identifica o usuário, classifica
  → Grafos de Comando, Escuta, Otimização e Portfólio (LangGraph + Claude)
       ↕ Motor de decisão (Python puro)   ↕ Memória (Postgres + pgvector)
  → Grafo de Execução           única porta de saída: valida, trava, executa, confere, registra
  → Meta Ads, Google Ads, ...
Temporal cuida do tempo: rotinas diárias, esperas por aprovação, prazos e escalonamento.
```

Princípios que valem para todo código (seção 2): a IA não decide orçamento (números vêm do motor
de decisão); nada chega a uma plataforma sem o Grafo de Execução; escuta passiva nunca executa;
falta de resposta nunca vira aprovação; nenhuma consulta cruza organizações; tudo é auditável;
contratos Pydantic entre camadas.

## Modelo de organização

- **Organização** (`organizacoes`): a agência que contrata a plataforma. Unidade de isolamento:
  toda tabela de negócio tem `organizacao_id` (mixin `OrganizacaoScoped`).
- **Usuário** (`usuarios`): uma pessoa da organização, com papel `admin`, `coordenador`, `gestor`
  ou `assistente`. O telefone de WhatsApp é único na plataforma inteira (um só número atende todos).
  Assistentes têm um `gestor_responsavel_id` e enxergam a carteira desse gestor.
- **Cliente** (`clientes`): empresa atendida, com apelidos e ficha (validada por `FichaCliente`).
- **Carteira** (`carteiras`): gestor responsável e coordenador (obrigatório; pode ser o admin) de cada cliente.
- **Conta de anúncio** (`contas_anuncio`): conta na plataforma, ligada a um cliente. Começa no
  nível de autonomia 1; cada mudança de nível fica em `historico_autonomia` com quem, quando e por quê.
- **Regras da conta** (`regras_conta`): limites da seção 8.2, versionados (cada alteração é uma versão nova).
- **Conexão** (`conexoes`): o acesso da organização a uma plataforma (token cifrado da BM).

Permissões por papel (seção 4.3) ficam em `seguranca/permissoes.py`, uma função pura testada
para todo papel x toda ação. Os vínculos entre tabelas usam FKs compostas com `organizacao_id`:
o próprio banco recusa ligar dados de organizações diferentes.

## Estado atual

- Etapa 0 concluída: base alinhada à arquitetura (organizações e usuários, pastas da seção 15).
- Etapa 1 concluída: clientes, carteiras, contas, regras versionadas, histórico de autonomia,
  permissões e importação das contas da Meta.
- Etapa 5 em teste: conversa no WhatsApp, só leitura (`grafos/entrada` e `grafos/comando`).
  O gestor pergunta de uma conta, pede análise ou a causa de uma variação, ensina, protege
  anúncios e informa vendas; os números vêm do motor e são conferidos antes de sair.
- Conexão com a Meta por organização (token cifrado) e listagem das contas de anúncio.
- Claude via Bedrock ou API direta da Anthropic. Pendente: liberação do Opus 5.5 no Bedrock
  (até lá, `LLM_PROVIDER=anthropic`).
- Etapa 2 concluída: integração Meta completa. Estrutura (campanhas, conjuntos e anúncios com
  objetivo, evento de otimização, atribuição, público e URL), métricas diárias por anúncio com
  as ações do funil, textos dos anúncios, eventos dos pixels por origem e histórico de alterações
  da conta. Ações de orçamento e status prontas (só serão usadas pelo Grafo de Execução).
  Controle dos limites de chamada da Meta e novas tentativas automáticas.
- Etapa 3 concluída: motor de decisão em `decisao/` (Python puro, sem rede e sem LLM).
  Métricas e funil, classificação estatística dos anúncios, ações com a política de
  segurança, prioridade da fila, decomposição de causa e checagens de rastreamento e
  estrutura. Cobertura de 99% e testes por propriedade da política.
- Etapa 4 em revisão: base de conhecimento (`conhecimento/`, 4 playbooks em rascunho
  aguardando revisão), memória do gestor (ensinamentos, opiniões, vendas informadas),
  ciclo de aprendizado (o motor respeita proteções e recusas; ajuste de regra só com
  confirmação) e bloco de contexto com tamanho máximo.

## Rodando localmente

Requisitos: [uv](https://docs.astral.sh/uv/) e PostgreSQL 17.

```bash
uv sync                                   # instala Python 3.12 e dependências
cp .env.example .env                      # ajuste os valores
createdb agente_trafego && createdb agente_trafego_test
uv run alembic upgrade head               # cria as tabelas
uv run pytest                             # testes (usam agente_trafego_test)
uv run ruff check . && uv run ruff format --check .
uv run python scripts/check_llm.py        # valida o provedor do Claude
uv run python scripts/criar_organizacao.py --nome "Agência X" \
    --admin-nome "Fulano" --admin-telefone "+55 11 99999-8888"
uv run uvicorn agente_trafego.main:app --reload       # API em http://localhost:8000/health
```

## Operação (scripts)

```bash
# pessoas (assistente precisa de --gestor-responsavel)
uv run python scripts/criar_usuario.py --organizacao-id <uuid> --nome "Beltrano" --papel gestor --telefone "+55 21 98888-7777"
# contas da Meta: grava todas e pergunta o cliente de cada uma (admin)
uv run python scripts/importar_contas_meta.py --telefone 5511999998888
uv run python scripts/importar_contas_meta.py --telefone 5511999998888 --vincular act_123="Clínica X" --sem-perguntas
# coleta de uma conta: estrutura, 90 dias de métricas, textos, pixels e alterações (só leitura)
uv run python scripts/coletar_conta.py --telefone 5511999998888 --conta act_123 [--dias 90]
# respostas reais anonimizadas para os testes (revise o arquivo antes de commitar)
uv run python scripts/gravar_respostas_meta.py --telefone 5511999998888 --conta act_123 --saida tests/integracoes/respostas/meta_conta_x.json
# relatório da conta: espelho da BM e, com metas definidas, a análise (só leitura)
uv run python scripts/relatorio_decisao.py --telefone 5511999998888 --conta act_123
# o gestor ensina a IA (nota, nao-mexer, opiniao, correcao, venda, listar, ajustes...)
uv run python scripts/ensinar.py nao-mexer --telefone <tel> --conta act_123 --objeto <id> --motivo "anúncio novo"
uv run python scripts/ensinar.py opiniao --telefone <tel> --conta act_123 --sugestao reduzir_orcamento --decisao discorda --motivo "sazonal" --objeto <id>
uv run python scripts/ensinar.py ajustes --telefone <tel> --conta act_123
# conversa com o copiloto pelo terminal (mesmo caminho do WhatsApp; usa o LLM do .env)
uv run python scripts/conversar.py --telefone 5511999998888
# evals da interpretação de pedidos (chama o modelo rápido uma vez por caso: tem custo)
uv run python scripts/avaliar_interpretacao.py [--limite 10] [--mostrar-erros]
# clientes e carteiras
uv run python scripts/criar_cliente.py --organizacao-id <uuid> --nome "Clínica X" --apelido clinica
uv run python scripts/atribuir_carteira.py --organizacao-id <uuid> --cliente "Clínica X" --gestor <tel> --coordenador <tel>
# regras e autonomia (coordenador ou admin)
uv run python scripts/definir_regras.py --telefone <tel> --conta act_123 --metrica cpa --alvo-cpa 40 --teto-diario 500 --teto-mensal 12000 [--evento-conversao lead]
uv run python scripts/alterar_autonomia.py --telefone <tel> --conta act_123 --nivel 2 --motivo "..."
```

Telefones sempre com o código do país (55).

## Provedor do Claude

`LLM_PROVIDER` no `.env` escolhe por onde o Claude é chamado:

- `bedrock` (padrão): AWS Bedrock, modelo em `BEDROCK_MODEL_ID`, credenciais AWS.
- `bedrock_classico`: AWS Bedrock pelo InvokeModel com perfis de inferência (`us.anthropic...`),
  para contas em que os modelos só estão liberados por esse caminho. Modelos em
  `BEDROCK_CLASSICO_MODELO` e `BEDROCK_CLASSICO_MODELO_RAPIDO` (padrão: Sonnet 4.6, o que a
  conta de testes tem liberado; serve para testar, não para medir a qualidade final).
- `anthropic`: API direta da Anthropic, modelo em `ANTHROPIC_MODEL_ID`, chave em `ANTHROPIC_API_KEY`.
  Liga o fallback no servidor quando o modelo recusa (`ANTHROPIC_FALLBACKS=true`).

Teste a conexão com `uv run python scripts/check_llm.py`.

## Conexão com a Meta

A organização conecta a própria BM uma vez; as contas dos clientes são compartilhadas com ela como
parceira, e o token do Usuário do Sistema enxerga todas (seção 4.2).

1. Gere a chave de criptografia de desenvolvimento e cole no `.env`:
   `uv run python scripts/gerar_chave_local.py`
2. (Recomendado) Preencha `META_APP_ID` e `META_APP_SECRET` com os dados do app na Meta.
   Assim cada chamada vai assinada (`appsecret_proof`) e a conexão confere validade e permissões do token.
3. Um **admin** da organização conecta a BM (o token é pedido sem aparecer na tela):
   `uv run python scripts/conectar_meta.py --telefone 5511999998888`
4. Liste as contas usando o token guardado:
   `uv run python scripts/listar_contas_meta.py --telefone 5511999998888`

Segurança dos tokens:
- O token só vai para o banco cifrado (`conexoes.token_criptografado`).
- A cifra é amarrada à organização e à plataforma: o valor copiado para outra organização não abre.
- Em produção use `CRIPTO_PROVIDER=kms` com `KMS_KEY_ID`; a chave local é recusada com `APP_ENV=prod`.
- Cada organização usa uma instância própria do SDK da Meta, nunca a configuração global.
- Token vencido ou revogado (erro 190) marca a conexão como `expirada` e pede reconexão.

Permissões do Usuário do Sistema: `ads_read` e `ads_management`.

## WhatsApp (Cloud API)

1. Preencha as variáveis `WHATSAPP_*` do `.env` com os dados do app na Meta.
2. Exponha a API com HTTPS (ex.: `ngrok http 8000`) e cadastre na Meta a URL
   `https://<seu-endereco>/webhook/whatsapp` com o mesmo `WHATSAPP_VERIFY_TOKEN`.
3. Assine o campo `messages` do webhook.

Como funciona:
- Toda requisição tem a assinatura `X-Hub-Signature-256` conferida com o App Secret.
- O usuário é identificado pelo número na tabela `usuarios` (aceita o wa_id brasileiro com ou sem
  o nono dígito), e a organização vem junto.
- Número não cadastrado é ignorado, sem resposta. Organização suspensa ou usuário inativo recebe aviso fixo.
- Cada mensagem é gravada em `mensagens_whatsapp` com organização e usuário; reenvios da Meta
  (mesmo id) são descartados.
- A resposta é gerada e enviada em segundo plano; a Meta recebe o 200 na hora.
- Perguntas de escolha e confirmações vão com botões (até 3); o toque no botão chega como texto.
- Áudio: com `TRANSCRICAO_PROVIDER=aws` e `TRANSCRICAO_BUCKET`, vai para o S3 e o Amazon
  Transcribe devolve o texto em português. Sem isso, o gestor recebe o pedido para escrever.
- Mensagem com cara de token ou chave não é gravada nem vai para o LLM.

## Estrutura (seção 15)

```
src/agente_trafego/
  main.py, config.py
  canais/whatsapp/     webhook, assinatura, payload, envio e resposta
  canais/slack/        (etapa 8)
  grafos/              entrada, comando, escuta, otimizacao, portfolio, execucao (etapas 4 a 10)
  decisao/             motor de decisão em Python puro (regras.py: RegrasConta; resto na etapa 3)
  memoria/             memória dos clientes (ficha.py: FichaCliente; pgvector na etapa 8)
  integracoes/meta/    Marketing API via facebook-business e conexão da organização
  integracoes/         google_ads, ga4 (fase 2)
  workflows/           Temporal (etapa 5)
  cockpit/             rotas do painel (etapa 10)
  llm/                 Claude via Bedrock ou API direta
  db/                  Base, mixin OrganizacaoScoped, models, sessão e repositórios
  db/contas.py         clientes, carteiras, contas, regras e autonomia (sempre por organização)
  db/anuncios.py       gravação por upsert da estrutura, métricas, textos, sinais e alterações
  db/leitura_decisao.py  monta a entrada do motor a partir do banco
  db/memoria.py        ensinamentos, opiniões e vendas informadas do gestor
  memoria/             ficha do cliente, ciclo de aprendizado e bloco de contexto do LLM
  conhecimento/        carregador e busca da base de conhecimento
  decisao/             motor de decisão (seção 8): métricas, estatística, classificação,
                       ações, política, prioridade, causa, rastreamento e estrutura
  integracoes/base.py  contrato PlataformaAnuncios (seção 11), que os grafos usam
  integracoes/coleta.py  coleta de uma conta, independente da plataforma
  integracoes/meta/    cliente da Meta, conversores e limites de chamada
  seguranca/cripto.py  cifra de tokens (KMS em produção, AES local em dev)
  seguranca/permissoes.py  tabela de permissões da seção 4.3
  telefone.py          normalização de números
cockpit-web/           Next.js (etapa 10)
migrations/            Alembic
scripts/               criar_organizacao, criar_usuario, criar_cliente, atribuir_carteira,
                       conectar_meta, listar_contas_meta, importar_contas_meta, definir_regras,
                       alterar_autonomia, coletar_conta, gravar_respostas_meta, relatorio_decisao,
                       ensinar,
                       gerar_chave_local, check_llm, check_bedrock
tests/
```

## Convenções

- Toda tabela de negócio herda `OrganizacaoScoped`, que cria `organizacao_id` com FK e índice.
- Telefone em E.164 sem `+` (ex.: `5511999998888`), garantido por CHECK no banco.
- Mudanças de schema via `uv run alembic revision --autogenerate -m "..."`, sempre com `downgrade`
  funcional, testadas com upgrade, downgrade e upgrade de novo.
- Segredos só no `.env` local e no AWS Secrets Manager em produção; nunca em código, log ou commit.
