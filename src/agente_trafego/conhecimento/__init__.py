"""Base de conhecimento: o método sênior escrito (ARQUITETURA.md, seção 10.3).

Os playbooks ficam em `conhecimento/playbooks/*.md` na raiz do repositório e os números
de referência do motor em `conhecimento/referencias.yaml`. `carregar_base()` lê e valida
tudo; qualquer item malformado faz o carregamento falhar (a API não sobe com base quebrada).
"""

from agente_trafego.conhecimento.carregador import (
    BaseConhecimento,
    ErroBase,
    Item,
    Playbook,
    Referencias,
    carregar_base,
)

__all__ = ["BaseConhecimento", "ErroBase", "Item", "Playbook", "Referencias", "carregar_base"]
