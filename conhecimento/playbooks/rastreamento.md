---
prefixo: RAST
titulo: Rastreamento e conversões
versao: 1
status: rascunho
revisado_por:
revisado_em:
---
# Rastreamento e conversões

O que a IA confere para o número ser confiável, e o passo a passo que entrega ao gestor
quando não é. Usado pelas checagens da seção 8.9 e pela auditoria de rastreamento.

## RAST-01 Evento otimizado precisa disparar
Etiquetas: rastreamento, pixel, critico

### Quando se aplica
Conjunto otimizando para um evento do pixel que não aparece nos últimos 7 dias.

### O que fazer
Parar de julgar o conjunto por resultado e corrigir o disparo: conferir no Gerenciador de
Eventos se o evento chega, em qual página dispara e se o nome é o mesmo escolhido no
conjunto. Enquanto não corrigir, a otimização está às cegas.

### Por quê
Sem o evento, a Meta não sabe quem converte e entrega para qualquer um.

### Como explicar ao gestor
"Esse conjunto otimiza para 'Compra', mas a compra não chega no pixel há uma semana. A Meta
está procurando cliente sem saber quem compra."
