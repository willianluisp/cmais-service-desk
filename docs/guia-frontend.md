# Guia do front

O front é feito com templates Django, CSS e JavaScript puros, e HTMX em alguns pontos. **Não há etapa de build:** salve o arquivo e atualize a página.

## Rodar

Siga "Comece aqui" no [README](../README.md). Tudo é fictício e nada sai do computador.

| Entrar como | Vê | Link |
| --- | --- | --- |
| `diana`, `bruno`, `carla` | Quadro da TI e todos os chamados | http://localhost:8000/chamados/quadro/?como=diana |
| `ana`, `olga` | Só os próprios chamados | http://localhost:8000/?como=ana |
| `eva` | Administração: formulários, empresas, setores, usuários | http://localhost:8000/?como=eva |

`?como=` funciona em qualquer endereço. Para ver duas pessoas ao mesmo tempo, abra uma em janela anônima. Para voltar aos dados iniciais, pare o servidor e rode com `--recriar`.

## Onde fica cada tela

| Tela | Endereço | Template |
| --- | --- | --- |
| Início | `/` | `templates/portal/dashboard.html` |
| Quadro da TI | `/chamados/quadro/` | `templates/tickets/board.html` (janela ao soltar: `_move.html`) |
| Chamado | `/chamados/<id>/` | `templates/tickets/detail_portal.html` |
| Lista de chamados | `/chamados/` | `templates/tickets/list.html` |
| Abrir solicitação | `/chamados/novo/` | `templates/custom_forms/choose.html`, `request.html` e `templates/tickets/create.html` |
| Minha conta | `/conta/` | `templates/accounts/account.html` |
| Login | `/login/` | `templates/accounts/login.html` |
| Formulários | `/administracao/formularios/` | `templates/custom_forms/manage.html`, `editor.html` |
| Empresas e setores | `/administracao/empresas/`, `/administracao/setores/` | `templates/companies/`, `templates/sectors/` |
| Usuários e grupos | `/admin/` | `templates/admin/` |

- Estrutura comum: `templates/base.html`, com menu e barra em `templates/includes/`.
- `templates/tickets/detail.html` é a tela do chamado quando o quadro está desligado. Se mudar algo comum às duas, confira as duas.
- Arquivos que começam com `_` são pedaços incluídos em outras telas.
- Para ver os erros 403 e 404 do portal, abra o template: no ambiente local, o Django mostra a página técnica no lugar.

## Estilos

`base.html` carrega nesta ordem, e o último vence:

1. `portal.css`: base antiga.
2. CSS da tela, se houver: `board.css`, `forms.css`.
3. `redesign.css`: comportamento e acessibilidade.
4. `stitch.css`: cores e componentes de referência.
5. `stitch-portal.css`: ajustes do portal. **É aqui que a maior parte das mudanças deve entrar.**

Como o CSS da tela vem antes dos gerais, uma regra dele pode precisar de um seletor mais específico para valer.

Use as variáveis em vez de cores soltas:

| Uso | Variáveis |
| --- | --- |
| Marca e ações | `--navy`, `--blue`, `--blue2` |
| Texto, linhas e fundo | `--text`, `--muted`, `--line`, `--bg`, `--white` |
| Estado do chamado | `--status-open`, `--status-progress`, `--status-waiting`, `--status-done`, cada uma com `-ink` e `-bg` |

O estado chega por `data-status` no HTML e já escolhe a cor. O texto do estado sempre acompanha a cor.

Ícones ficam em `static/ui-icons.svg` e entram com `{% include 'includes/icon.html' with name='plus' %}`. A referência visual original é `design/prototipo.html`.

## O que não funciona aqui

A política de segurança (`apps/core/middleware.py`) bloqueia, sem aviso na tela, só no console do navegador:

- `style="..."` e `<style>` no HTML: use uma classe;
- `<script>` com código dentro, `onclick="..."`: use um arquivo em `static/js/`;
- fontes, bibliotecas e imagens de outros sites: o arquivo precisa estar em `static/`.

## Cuidado ao mexer

- Atributos `data-*`, `id`, `name` e `hx-*` são usados pelo JavaScript e pelo servidor. Pode mover o elemento e trocar as classes; não renomeie nem apague esses atributos sem procurar onde são usados.
- Todo formulário `POST` precisa de `{% csrf_token %}`.
- Não use `|safe` em texto digitado por pessoas.
- Esconder um botão não protege nada: quem pode fazer cada ação é decidido no servidor. Não troque as condições `{% if %}` de permissão por CSS.
- A logo muda conforme a empresa de quem entrou. Mantenha `portal_marca` nos templates.
- O e-mail tem layout próprio, em `apps/notifications/`, e não usa estes estilos.

## Antes de enviar

Confira cada tela alterada:

- em 1440, 768 e 375 px de largura, sem rolagem lateral da página;
- só com o teclado: Tab chega em tudo e o foco aparece;
- com nome comprido, lista vazia e mensagem de erro no formulário;
- como solicitante e como TI;
- com o console do navegador sem erros de `Content Security Policy`.

Depois rode os testes:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Leva cerca de um minuto. É esperado que falhem dois testes de AD (`test_ldap_backend_hook...` e `test_marca_solucoes_pelo_grupo...`), porque o pacote de AD não faz parte desta instalação. Outro teste pode falhar de vez em quando com `ResourceWarning`: rode só o arquivo dele de novo. Se continuar falhando, a causa provavelmente é a mudança.

## Enviar

Trabalhe em um branch a partir do `main` atualizado e abra um pull request. Não envie direto para o `main`.

```powershell
git switch main
git pull
git switch -c front/nome-da-mudanca
```

No pull request, diga quais telas mudaram e inclua imagens de antes e depois, sempre com os dados fictícios. **O repositório é público:** não inclua nomes, chamados ou telas do portal real. O merge não publica nada; a publicação no servidor é feita à parte pela TI.
