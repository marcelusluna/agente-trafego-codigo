# Base de conhecimento

O método sênior escrito. Nesta versão pública cada playbook traz só um item de exemplo. Toda recomendação da IA
cita os ids dos itens daqui (por exemplo `RAST-05`), e o gestor pode pedir "explica o
RAST-05".

- `playbooks/*.md`: um arquivo por playbook. O formato está no topo de
  `src/agente_trafego/conhecimento/carregador.py`.
- `referencias.yaml`: os números que o motor de decisão usa nas checagens, com as fontes.

## Como revisar um playbook

1. Leia item por item. Corrija o texto direto no arquivo, ou peça a correção ao Claude Code.
2. Quando o playbook inteiro estiver certo, troque no cabeçalho:
   ```
   status: aprovado
   revisado_por: Marcelus
   revisado_em: 2026-12-15
   ```
3. Rode `uv run pytest tests/test_conhecimento.py` e faça o commit.

Enquanto um playbook está em `rascunho`, nenhum módulo da IA usa os itens dele. Item
malformado (seção faltando, id repetido, fonte sem link) impede a API de subir.

## Regras para escrever

- Número de referência sempre com a fonte. O que não é regra oficial da Meta vem marcado
  como referência interna ou de mercado.
- "Como explicar ao gestor" em linguagem de conversa, do jeito que a IA vai falar no
  WhatsApp.
- Um item, uma decisão. Item que precisa de "depende" vira dois itens com "Quando se
  aplica" diferentes.
