"""Escrita nas plataformas de anúncio (ARQUITETURA.md, seções 7.6 e 7.10).

Toda ação passa pelo mesmo caminho: proposta com a análise, confirmação do gestor por
botão, execução com trava por conta e chave de idempotência, conferência na plataforma
e registro em `acoes_executadas`. Tudo o que é criado nasce pausado.
"""
