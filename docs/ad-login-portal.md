# Login pelo AD com papéis no portal (`LDAP_ROLE_SOURCE=portal`)

O usuário entra no chamados com o **mesmo login e a mesma senha do Windows** (domínio CMAIS).
O AD só confere a senha. Papéis (`COLABORADOR`, `TECNICO_TI`, `SUPERVISOR_TI`, `ADMIN_PORTAL`),
ativação, `is_staff` e `is_superuser` continuam sendo dados no próprio portal.

O modo original (`LDAP_ROLE_SOURCE=ad`, padrão) não mudou: nele os papéis vêm dos grupos do AD.

## Como funciona

| Situação | Resultado |
|---|---|
| Conta do portal com `username` igual ao `sAMAccountName` (sem diferenciar maiúsculas) | Primeiro login vincula pelo `objectGUID`; depois o vínculo segue o GUID, mesmo se o login mudar no AD |
| Login digitado como `CMAIS\nome.sobrenome` ou `nome.sobrenome@cmais.local` | Aceito |
| Conta existe no AD mas não no portal | Negado, exceto se a conta do AD estiver dentro de `LDAP_AUTO_CREATE_BASE`: aí o primeiro login cria uma conta comum (sem grupos nem papel de administrador, sem senha local), registrada na auditoria como `AD_ACCOUNT_AUTO_CREATED` |
| Conta desativada no AD ou no portal | Negado |
| Conta do AD recriada (GUID novo) com o mesmo login de uma conta já vinculada | Negado (não herda a conta antiga) |
| Senha local antiga de quem já entrou pelo AD | Deixa de valer (fica inutilizável) |
| Superusuário | Também entra pelo AD; mantém a senha local como **acesso de emergência** (`LDAP_LOCAL_SUPERUSER_FALLBACK=true`) |
| Sessão aberta | Revalidada no AD pelo GUID a cada `LDAP_REVALIDATE_SECONDS` (padrão 300 s). Se a conta for desativada ou o AD não responder, a sessão cai, mas o cadastro do portal não é alterado |
| "Alterar senha" e "Esqueci minha senha" | Para contas vinculadas ao AD, o portal orienta a trocar a senha pelo Windows |
| Primeiro vínculo com o AD de uma conta sem nenhum grupo | Entra automaticamente em `COLABORADOR` (veja abaixo) |

A conexão exige LDAPS (ou StartTLS) com verificação do certificado pela CA corporativa e do nome do DC.

## Variáveis (`.env`)

```dotenv
LOCAL_AUTH_ENABLED=false
LDAP_APPROVED=true
LDAP_ENABLED=true
LDAP_ROLE_SOURCE=portal
LDAP_LOCAL_SUPERUSER_FALLBACK=true
AUTH_LDAP_SERVER_URI=ldaps://SERVIDOR.cmais.local:636
AUTH_LDAP_START_TLS=false
AUTH_LDAP_BIND_DN=CN=svc.ldap.chamados,OU=Servico,OU=CMAIS,DC=cmais,DC=local
AUTH_LDAP_BIND_PASSWORD='<senha da conta de serviço, entre aspas simples>'
AUTH_LDAP_USER_SEARCH_BASE=DC=cmais,DC=local
LDAP_CA_CERT_PATH=/run/secrets/cmais-ad-ca.pem
LDAP_REVALIDATE_SECONDS=300
# Opcional: só quem estiver neste grupo entra (exige AUTH_LDAP_GROUP_SEARCH_BASE)
# LDAP_ACCESS_GROUP_DN=CN=GRP_App_Chamados,OU=Grupos,OU=CMAIS,DC=cmais,DC=local
# AUTH_LDAP_GROUP_SEARCH_BASE=DC=cmais,DC=local
# Opcional: pessoas desta OU ganham conta no portal no primeiro login (vazio = só quem o admin cadastrou)
# LDAP_AUTO_CREATE_BASE=OU=Usuarios,OU=CMAIS,DC=cmais,DC=local
# Grupo COLABORADOR no primeiro vínculo com o AD (padrão true no modo portal; false desliga)
# LDAP_DEFAULT_GROUP_ENABLED=true
INSTALL_LDAP=true
COMPOSE_FILE=compose.yaml:compose.ldap.yaml
```

`compose.ldap.yaml` instala o python-ldap na imagem, monta `secrets/cmais-root-ca.pem` só leitura
em web, worker e beat, e fixa `SERVIDOR.cmais.local` no IP do DC (`LDAP_DC_IP`, padrão 192.168.1.100).

## Antes de ativar: prévia dos vínculos

Com as variáveis acima e `LOCAL_AUTH_ENABLED=true` ainda ligado, rode só a prévia (não altera nada):

```bash
docker compose run --rm -e LOCAL_AUTH_ENABLED=false web python manage.py ldap_link_report
```

`SEM_CONTA_AD` mostra quem não vai conseguir entrar: ajuste o `username` no portal para o login do
Windows dessa pessoa antes de ativar.

## Grupo padrão `COLABORADOR`

Quando o primeiro login pelo AD cria o vínculo da conta (o `UserProfile` com o `objectGUID`, seja
de conta criada agora por `LDAP_AUTO_CREATE_BASE` ou de conta cadastrada pelo administrador), a conta
entra no grupo `COLABORADOR` e passa a ver os formulários desse grupo. Fica registrado na auditoria
como `DEFAULT_GROUP_ASSIGNED`.

| Situação | Resultado |
|---|---|
| Conta já tem qualquer grupo (Colaborador, Supervisor, TI, Administrador, outro) | Nada muda |
| Superusuário, `is_staff` ou conta com permissões diretas | Nada muda |
| Conta desativada no portal ou no AD | Login negado; nada muda |
| Administrador já alterou os grupos da conta (auditoria `USER_CHANGED` ou `GROUP_MEMBERS_CHANGED`) | Nada muda |
| Conta já recebeu o grupo antes e um administrador o tirou | Não volta |
| Logins e revalidações seguintes | Não mexem em grupos (só o primeiro vínculo atribui) |
| Grupo `COLABORADOR` não existe, ou existe mais de um com esse nome | Login segue sem grupo; aviso no log. O grupo **não** é criado |
| `COLABORADOR` daria acesso elevado (nome de papel de TI/admin, permissões do Django, aprovador, público de formulário sensível ou chamados sensíveis visíveis ao grupo) | Recusado: login segue sem grupo; aviso no log |
| Modo `LDAP_ROLE_SOURCE=ad` | Não se aplica: os grupos continuam vindo só do AD |

O grupo é buscado pelo nome, nunca por id. Dois logins simultâneos no primeiro acesso resultam em um
único vínculo e uma única atribuição (o `objectGUID` e o login são únicos; o perdedor da corrida é
desfeito e só precisa entrar de novo).

A tela **Grupos** do admin passou a registrar cada pessoa que entra ou sai de um grupo
(`GROUP_MEMBERS_CHANGED`). Edições nessa tela feitas antes disso não dizem quem saiu.

### Regularizar quem entrou antes desta melhoria

Contas já vinculadas ao AD e sem nenhum grupo não recebem nada sozinhas. Rode a prévia (não altera nada):

```bash
docker compose run --rm web python manage.py assign_default_group
```

| Situação na prévia | Significado |
|---|---|
| `ELEGIVEL` | Sem grupos e sem sinal de alteração manual: recebe o grupo ao aplicar |
| `REVISAR` | Sem grupos, mas a tela de grupos foi editada depois da criação da conta, antes da auditoria por pessoa. Pode ter sido remoção intencional: só recebe se for nomeada em `--only` |
| `JA_TEM_GRUPOS`, `PRIVILEGIADA`, `INATIVA`, `PERMISSOES_DIRETAS`, `JA_ATRIBUIDO_ANTES`, `GRUPOS_ALTERADOS` | Nada é feito |

Para aplicar, depois de conferir a lista (pede que se digite `APLICAR`):

```bash
docker compose run --rm web python manage.py assign_default_group --apply
# contas REVISAR conferidas uma a uma pela TI:
docker compose run --rm web python manage.py assign_default_group --apply --only nome.sobrenome,outro.nome
```

Sem terminal interativo, use `--yes` no lugar da digitação.

## Voltar ao login local

`LOCAL_AUTH_ENABLED=true` e `docker compose up -d`. Os vínculos ficam guardados. Quem já entrou pelo AD
fica sem senha local; o administrador redefine pelo portal se for preciso.
