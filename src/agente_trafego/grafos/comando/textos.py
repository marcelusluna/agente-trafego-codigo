"""Mensagens fixas do copiloto (sem LLM): curtas e sempre com o próximo passo (seção 5.5)."""

AJUDA = (
    "Sou seu copiloto de tráfego. Por aqui eu:\n"
    "• mostro os números das suas contas, do jeito que estão na BM\n"
    "• explico por que um resultado mudou (leilão, criativo ou depois do clique)\n"
    "• analiso a conta com as metas que você definir e digo o que eu faria\n"
    "• anoto o que você me ensinar sobre cada cliente e as vendas que você fechar\n"
    "• pauso, reativo, mudo orçamento e duplico, sempre com a sua confirmação\n"
    "• subo como anúncio pausado a foto ou o vídeo que você me mandar, ou o link de um "
    "post do Instagram do cliente\n\n"
    'Para mudar de assunto do zero, escreva "nova conversa".\n'
    "Quer começar por uma visão geral das suas contas?"
)
NAO_ENTENDI = (
    "Não consegui entender esse pedido. Você pode, por exemplo:\n"
    '• "como está a conta X?"\n'
    '• "por que o custo da X subiu?"\n'
    '• "o que você faria na X?"\n'
    '• "não mexe no anúncio Y até dia 20"'
)
ERRO = "Tive um problema para responder agora. Tenta de novo em alguns minutos."
SEM_CONTAS = (
    "Ainda não vejo nenhuma conta de anúncio sua. Assim que a sua BM estiver conectada e "
    "as contas vinculadas, eu consigo analisar. Fale com a equipe da Luna se precisar."
)
QUAL_CONTA = "De qual conta você está falando?"
CANCELADO = "Tudo bem, não anotei nada. Em que mais posso ajudar?"
MODO = {
    "direto": "Combinado: vou direto ao ponto. Se quiser o porquê de algo, é só pedir.",
    "mentor": "Combinado: vou explicar o porquê das coisas junto com os números.",
}
SO_TEXTO = "Por enquanto eu ainda não ouço áudio. Me manda por texto, por favor."
AUDIO_LONGO = "Esse áudio ficou longo. Me manda em partes menores ou escreve o principal."
AUDIO_INAUDIVEL = "Esse áudio ficou difícil de entender. Me escreve o que você precisa?"
NAO_SUPORTADO = "Por enquanto eu só entendo mensagens de texto."
SUSPENSO = "Seu acesso ao agente está suspenso. Fale com a Luna Consulting para reativar."
SUGESTAO_LEGIVEL = {
    "pausar": "pausar",
    "aumentar_orcamento": "aumentar a verba",
    "reduzir_orcamento": "reduzir a verba",
    "pedido_criativo": "trocar o criativo",
}

NOVA_CONVERSA = (
    "Pronto, começamos uma conversa nova. Esqueci o assunto anterior, mas continuo "
    "lembrando de tudo que você me ensinou sobre as contas. Sobre o que vamos falar?"
)
