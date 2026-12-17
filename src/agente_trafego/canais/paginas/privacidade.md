# Política de Privacidade do Copiloto de Tráfego da Luna

Versão de 11 de dezembro de 2026.

O Copiloto de Tráfego é um assistente de inteligência artificial da **Luna Consulting** que conversa pelo WhatsApp com gestores de tráfego e analisa, junto com eles, as contas de anúncio da Meta (Facebook e Instagram) que eles já administram. Esta política explica quais dados usamos, para quê, onde ficam e como você pede a exclusão.

## Quais dados usamos

- **WhatsApp:** seu número, o nome do seu perfil e as mensagens que você troca com o copiloto. Quando você manda um áudio, ele é transformado em texto e o copiloto guarda só o texto.
- **Acesso ao Facebook:** quando você conecta o Facebook, a Meta nos entrega um token de acesso. Ele é guardado cifrado (chave no AWS KMS) e nunca aparece em mensagens nem em registros.
- **Dados de anúncios das contas que o seu Facebook enxerga:** contas de anúncio, campanhas, conjuntos, anúncios, textos e miniaturas dos criativos, métricas de desempenho (gasto, alcance, cliques, resultados), recortes agregados por idade, gênero, posicionamento, região e horário, sinais do pixel e o histórico de alterações das contas (que inclui o nome de quem fez cada alteração).
- **O que você ensina ao copiloto:** metas, contexto dos clientes, anúncios que não devem ser mexidos e vendas que você informa.

Não recebemos dados individuais das pessoas alcançadas pelos anúncios: os recortes de público vêm agregados pela Meta.

## Para que usamos

Somente para analisar as contas com você, explicar o desempenho e sugerir o que fazer. Nada é alterado nas contas sem um pedido seu, com confirmação. Não vendemos dados, não os usamos para anunciar e não os compartilhamos com terceiros, exceto os fornecedores abaixo, que processam os dados em nosso nome.

## Onde os dados ficam e quem processa

- **Amazon Web Services (AWS),** nos Estados Unidos (regiões de Ohio e da Virgínia): servidor, banco de dados e chaves de criptografia.
- **Amazon Transcribe (AWS):** transforma seus áudios em texto. O áudio e a transcrição são apagados assim que o texto é lido e, em qualquer caso, em no máximo 1 dia.
- **Modelos de IA da Anthropic na Amazon Bedrock:** leem o necessário para responder cada pergunta. Pelos termos da AWS, esses dados não são usados para treinar modelos.
- **Meta:** WhatsApp Business e API de Marketing, de onde os dados de anúncios vêm.

A transferência internacional segue a Lei Geral de Proteção de Dados (LGPD), com fornecedores que adotam salvaguardas contratuais.

## Por quanto tempo

Enquanto você usar o copiloto. O token de acesso é apagado quando você desconecta ou remove o app no Facebook. Registros técnicos do servidor são apagados em 30 dias.

## Seus direitos e como excluir os dados

Você pode pedir acesso, correção ou exclusão dos seus dados a qualquer momento:

- **Removendo o app Luna Connect** no Facebook (Configurações > Integrações comerciais): apagamos na hora o token e a lista de contas que o seu Facebook enxergava. Você recebe um código de confirmação, que pode consultar em https://agente.lunaconsulting.com.br/exclusao-de-dados.
- **Pelo e-mail {email},** para excluir também as conversas, o que você ensinou e os dados de anúncios coletados. Atendemos em até 15 dias.

## Contato

Luna Consulting, {email}.
