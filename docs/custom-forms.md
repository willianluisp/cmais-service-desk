# Formulários personalizados

Checklist interno opcional: [configuração, integração nativa, permissões e validação](planner-checklists.md).

Evolução atual: [campos globais, setores, ordenação, presets e solicitações sensíveis](forms-evolution.md).
As instruções de implantação e migrations adicionais desse documento têm precedência
para a versão atual do código; os comportamentos básicos abaixo continuam aplicáveis.

## Administração e uso

Administradores do papel `ADMIN_PORTAL` e superusuários acessam **Administração →
Gerenciar formulários**, abaixo da administração de usuários quando esta estiver disponível.
O módulo não concede acesso à administração de usuários ou a outros modelos Django.

Em **Criar formulário**, configure nome, descrição, ícone, ordem e disponibilidade.
Grupos em branco permitem todos os colaboradores autenticados e ativos. Os grupos
selecionados limitam tanto os cards quanto o acesso direto e o envio do formulário.
Alterações de disponibilidade entram em vigor ao publicar.
A intenção de acesso restrito fica persistida separadamente dos vínculos de grupos:
excluir o último grupo não torna o formulário público.

A paleta permite adicionar texto curto, texto longo, número, data, seleção única,
múltipla escolha, checkbox e anexo. Cada pergunta tem nome, obrigatoriedade,
ajuda e, quando aplicável, placeholder e padrão. Opções são editadas uma por linha.
Arraste a alça ou use as setas para reordenar; **Remover** altera somente o rascunho.
O editor avisa sobre alterações não salvas ao sair da página.

**Visualizar prévia** abre o rascunho atual em outra aba, sem salvá-lo e sem criar
chamados. A prévia usa o mesmo gerador Django Forms do formulário publicado. Ela aplica a mesma revisão de textos e os mesmos campos condicionais da abertura. A prévia usa o rascunho e a abertura usa a versão publicada.
**Salvar rascunho** preserva a publicação existente. **Publicar formulário** cria
uma nova versão e atualiza o card. **Despublicar** retorna ao estado de rascunho;
**Arquivar** impede novos envios; **Duplicar** cria um rascunho independente.
A ação **Mover para a lixeira** retira o formulário das listagens sem apagar dados.
Na [Lixeira de formulários](form-trash.md), restaure como rascunho ou revise a exclusão
definitiva, disponível somente sem chamados/respostas e outras dependências, com
confirmação explícita. O arquivamento permanece independente.

**Novo chamado** apresenta cards publicados e o suporte técnico padrão, sempre
disponível durante a transição. O caminho explícito do formulário padrão é
`/chamados/novo/suporte/`; POSTs legados em `/chamados/novo/` continuam compatíveis.

## Validação e histórico

- Esquemas limitados a 40 perguntas, 50 opções por seleção, IDs UUID exclusivos
  e tipos permitidos. Rótulos, ajuda, opções e padrões são texto, sem HTML executável.
- O navegador valida os atributos nativos e os grupos de múltipla escolha obrigatórios;
  Django repete a validação no servidor, incluindo datas, decimais, opções e arquivos.
- Número: até 14 inteiros e quatro casas decimais; data: formato ISO no armazenamento.
  Checkbox obrigatório exige marcar a confirmação. Múltipla escolha admite várias opções.
- Até cinco campos de anexo; um arquivo por campo, PDF, PNG ou JPEG válido, até 2 MB.
  Reutiliza assinatura, MIME, nome seguro, armazenamento privado e autorização do chamado.
- Respostas recebem nomes `cf_<UUID>` e jamais são atribuídas a status, solicitante,
  responsável, permissões ou outros atributos internos.
- Cada chamado conserva uma cópia do esquema publicado, metadados, versão e respostas.
  Edição, despublicação e arquivamento posteriores não reescrevem essa cópia.
- Edições concorrentes usam revisão; envios de versão obsoleta exigem recarga. A chave
  de envio existente evita duplicar chamado, respostas e filas no reenvio do navegador.
- A criação usa o serviço existente de chamados e mantém evento e filas duráveis na
  mesma transação. Não faz rede. Respostas detalhadas permanecem no portal; a descrição
  genérica do chamado direciona o atendente ao portal, sem copiar respostas para Graph.
- Solicitantes e administradores consultam respostas pelas mesmas regras dos detalhes.
  Chamados antigos permanecem compatíveis. Exclusão permanente autorizada do chamado
  remove suas respostas via CASCADE e mantém o tratamento seguro dos arquivos existente.
- Auditoria registra criação, edição, publicação, duplicação, despublicação,
  arquivamento e exclusão com IDs e versões, sem registrar respostas ou arquivos.

## Migrations pendentes — não aplicadas ao banco existente

`custom_forms.0001_initial` cria somente:

1. `custom_forms_formdefinition`: rascunho, publicação, versão e revisão.
2. `custom_forms_formdefinition_allowed_groups`: disponibilidade por grupos existentes.
3. `custom_forms_formsubmission`: respostas/snapshot, FK protegida para o formulário
   e relação única com o chamado, removida apenas junto da exclusão permanente deste.

Não adiciona campos ao Ticket, não atualiza registros existentes e não move anexos.
Depende de `tickets.0005_ticketdeletionaudit_privatefiledeletion` e `auth.0012`.
Há também `planner_integration.0006_microsoftoauthconfiguration`, da entrega Microsoft,
que cria apenas a tabela de segredo inicial cifrado, sem alterar aprovações ou conexões.
`custom_forms.0002_form_trash` acrescenta os metadados da lixeira sem mover registros
existentes. O procedimento de atualização restrito a 8010 está em [Lixeira](form-trash.md).

Antes da implantação, revisar essas migrations e o backup normal do ambiente 8010.
Aplicar somente no banco isolado, depois de disponibilizar a imagem atualizada. O módulo
exige as novas tabelas antes de servir suas páginas. Não executar rollback com respostas
reais: remover essas tabelas destruiria seus dados. Nenhum rollback foi executado.

## Verificação

Testes de backend: `python -m pytest tests/test_custom_forms.py`.
A suíte completa também cobre chamados antigos, notificações, anexos, Planner e exclusão.
Ruff, Django check e makemigrations --check conferem código e coerência dos modelos.

O teste opt-in `tests/test_custom_forms_browser.py` usa `RUN_FORMS_BROWSER=1`, Node 22+
e Edge headless local. Ele abre um servidor pytest temporário e banco descartável,
bloqueia qualquer origem diferente desse localhost e valida editor, ordenação, remoção,
publicação, cards, telas móveis, múltipla escolha obrigatória e abertura real de chamado.
Capturas fictícias ficam em `.tmp/custom-forms-ui/`. Nunca aponta ao portal existente.

Validação inicial do construtor: **403 testes aprovados**, sem skips, em PostgreSQL 17
descartável, incluindo navegador Edge e bloqueios concorrentes. Ruff, Django check,
makemigrations --check e verificação de sintaxe JavaScript aprovados. O container
descartável foi encerrado ao fim; bancos, volumes e aplicações existentes permaneceram intactos.

## Textos revisados e formulários de pessoal

`intake_snapshot` mostra os textos revisados nas perguntas publicadas que ainda são idênticas às do modelo original e têm a mesma obrigatoriedade. A definição no banco não muda. Perguntas personalizadas ficam como estão.

Limitação conhecida: se a administração quiser manter exatamente o texto original de uma pergunta, o portal mostra o texto revisado mesmo assim. Não há perda de dados: a definição e as respostas são preservadas, e cada solicitação guarda o texto que a pessoa viu. Para contornar, basta qualquer diferença na pergunta, como um texto de ajuda. A escolha explícita fica para uma etapa posterior.

### Formulários de pessoal

O modelo de desligamento é reconhecido pelos dois identificadores estáveis das perguntas de nome e horário de bloqueio, mesmo com outro título. Em formulários personalizados, indique a pessoa diretamente no título, por exemplo “Admissão de jovem aprendiz” ou “Desligamento de colaborador”. Uma pergunta sobre o responsável pelo equipamento não identifica a pessoa desligada.

Para títulos curtos como “Admissão” ou “Desligamento RH”, o portal procura o nome do colaborador. Em admissão também aceita “Nome completo” ou “Data de admissão” nesses títulos e preserva o formato legado com data de admissão e primeiro acesso. Se o título mencionar admissão ou desligamento sem evidência suficiente, a tela avisa e mantém os campos comuns. Títulos inteiramente diferentes usam o fluxo comum, salvo o modelo identificado acima. A classificação não altera o cadastro nem as respostas.


### Campos na abertura com o quadro ativo

As orientações revisadas das perguntas exigem o modelo intacto. Os campos gerais abaixo valem também para modelos publicados com personalizações, reconhecidos como descrito no fim desta página. Nos modelos reconhecidos o portal gera o assunto pelo nome do formulário e, quando disponíveis, pelas opções de seleção conhecidas. O desligamento usa apenas o nome do formulário. O cartão do Planner continua seguindo as regras de título próprias da integração.

| Modelo | Local | Impacto |
|---|---|---|
| Suporte de TI | Opcional para visita | Obrigatório |
| Impressoras e Scanners | Local do equipamento | Dispensado na instalação |
| E-mail e Microsoft 365 | Omitido | Dispensado na configuração |
| Acessos e Permissões | Omitido | Informar na justificativa em caso de falha |
| Solicitação de Equipamentos | Entrega ou instalação opcional | Omitido |
| Instalação de Programas | Opcional para visita | Omitido |
| Desligamento | Recolhimento opcional | Omitido |

A admissão reconhecida mantém o assunto opcional e usa Observações mesmo quando for texto curto. O suporte alternativo exige assunto e descrição e aceita local e impacto opcionais. A TI mantém a abertura em nome de outra pessoa.

O setor inicial identifica o solicitante. Use “Setor do novo colaborador” ou “Setor do colaborador desligado” para a resposta independente. Evite “Setor”, “Departamento” ou “Setor do colaborador”, que identificam o campo geral legado. O setor oficial começa em “Selecione o setor”. Listas personalizadas respeitam o padrão publicado. Para remover uma seleção automática como Fiscal, confira o tipo de campo e limpe o padrão na administração se for uma lista personalizada.

A administração precisa revisar e republicar mudanças de obrigatoriedade, opções, padrões e perguntas personalizadas. Um desligamento imediato ainda exige a data e hora de bloqueio quando o campo publicado é obrigatório. A nova abertura não edita cadastros, respostas anteriores ou o checklist interno.

### Modelos publicados com personalizações

`published_key` reconhece um modelo personalizado pela chave de cadastro (`provision_key`), pelo título original e pelas perguntas estruturais, com o mesmo identificador e tipo. O texto das perguntas não é usado para adivinhar. Sem essa combinação, o formulário segue como personalizado, com os campos gerais.

- Perguntas, ordem, opções, obrigatoriedade e anexos publicados são mantidos. Só mudam os campos gerais: o Assunto sai, e Local, Impacto e Descrição seguem o tipo do pedido.
- O título do chamado usa apenas opções que ainda são as do modelo. Uma opção criada pela administração, "Outro" ou texto livre deixa só o nome do formulário.
- Em "Desligamento de Colaborador", se nenhuma pergunta visível pedir claramente o setor da pessoa desligada, a abertura com o quadro ativo acrescenta "Setor do colaborador desligado", obrigatório e sem escolha prévia. Um formulário que já tem 40 perguntas, o limite do construtor, não recebe a pergunta. A pergunta acrescentada não aparece no editor. A resposta é gravada na cópia do esquema do novo chamado. O cadastro publicado e as respostas antigas não mudam.
- Um anexo obrigatório continua obrigatório, e a tela avisa isso. Para torná-lo opcional, a administração precisa editar e publicar o formulário.
