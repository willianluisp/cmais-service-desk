# Status "Aguardando" (bucket Aguardando do Planner)

O portal mostra quatro status aos colaboradores, cada um com uma cor:

| Status no portal | Bucket do Planner | Código interno (`Ticket.status`) | Cor base | Texto / fundo |
| --- | --- | --- | --- | --- |
| Em aberto | Tarefas pendentes | `ABERTO` | #64748B | #475569 / #F1F5F9 |
| Em andamento | Desenvolvendo | `EM_ATENDIMENTO` | #3B82F6 | #1D4ED8 / #EFF6FF |
| Aguardando | Aguardando | `AGUARDANDO_SOLICITANTE` | #EAB308 | #854D0E / #FEF9C3 |
| Finalizada | Finalizada | `RESOLVIDO` e `FECHADO` | #22C55E | #15803D / #DCFCE7 |

A cor base marca os indicadores: o ponto da etiqueta, o ícone, a borda do contador e a barra de
progresso. O texto usa o tom escuro sobre o fundo claro, com contraste AA (de 4,6:1 a 6,9:1).

## Sem migração de banco

O código `AGUARDANDO_SOLICITANTE` já existia no campo de status (antes era mostrado como
"Em andamento"). O nome interno foi mantido para não exigir migração. O bucket fica no JSON
`PlannerConfiguration.bucket_mapping`, na chave `PLANNER_WAITING_BUCKET_ID`. Sem configuração
salva no banco, vale a variável `PLANNER_BUCKET_AGUARDANDO_ID`.

## Regra de status (`derive_status`)

1. Bucket Finalizada → Finalizada; Desenvolvendo → Em andamento; Tarefas pendentes → Em aberto
   (sem mudança).
2. Bucket Aguardando → Aguardando. **Se a tarefa for concluída (100%) e continuar no bucket
   Aguardando, o chamado vai para Finalizada.** Concluir a tarefa encerra a espera.
   Desmarcar a conclusão no mesmo bucket volta o chamado para Aguardando.
3. Qualquer outro bucket mantém a regra anterior: 100% → Finalizada, progresso → Em andamento,
   sem progresso → Em aberto.

O botão "Atualizar status" e a sincronização automática usam a mesma regra.

## Ativação segura (sem e-mails em massa)

1. Faça o deploy. Enquanto o bucket não for mapeado, nada muda: o comportamento é o de antes.
2. Em **Integrações → Mapeamento**, clique em consultar buckets, escolha o bucket **Aguardando** em
   "Aguardando → Aguardando (opcional)" e salve.
3. A sincronização automática passa por todos os chamados vinculados. Os chamados que já
   estavam no bucket Aguardando mudam para "Aguardando" **sem e-mail**.

A regra que impede os disparos está em `sync_ticket`: quando a tarefa continua **no mesmo
bucket e com o mesmo percentual** que o portal já tinha registrado, mas o status calculado
é outro, a tarefa não mudou. Mudou só o mapeamento. O chamado é corrigido e o histórico ganha
o registro "Status ajustado à configuração das colunas do Planner", com
`payload.reclassified = true`. A fila de e-mails ignora esse evento. A mesma proteção vale
se o mapeamento for retirado ou trocado depois.

Mudanças reais (a tarefa trocou de bucket ou de percentual) continuam gerando histórico e
os avisos normais.

## Avisos por e-mail

- Entrada em Aguardando: aviso "Aguardando" com texto neutro, porque a espera pode ser
  de fornecedor, suporte externo, equipamento ou do próprio solicitante.
- Volta de Aguardando para Em andamento: sem novo aviso (o de início já foi enviado).
- Finalizada a partir de Aguardando: aviso normal de finalização.
- Mudanças apenas de configuração (`reclassified`): sem aviso.

## Reverter

Para reverter, limpe o campo do bucket Aguardando em Integrações e salve. Na próxima
sincronização, os chamados voltam para Em andamento ou Em aberto, com registro no histórico
e sem e-mail.
