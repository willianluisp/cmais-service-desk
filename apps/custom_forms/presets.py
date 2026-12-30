"""Versioned C+ draft templates; importing this module never writes to the database."""
import re
from uuid import UUID, uuid5

from .globals import PERSON, _plain, global_kind, is_priority_question, personnel_kinds

FIELD_NAMESPACE = UUID("904ea00b-a7f7-5679-9731-d18ca0168385")


def _field(key, name, kind, label, required=True, options=(), help_text=""):
    return {
        "id": str(uuid5(FIELD_NAMESPACE, f"cmais:{key}:{name}")),
        "type": kind, "label": label, "required": required,
        "help_text": help_text, "placeholder": "", "options": list(options),
        "default": [] if kind == "multiple" else "",
    }


def _original_presets():
    """Return fresh data on each call, with field identity independent of labels/order."""
    def form(key, title, description, icon, fields, *, sensitive=False, restricted=False):
        return {
            "provision_key": key, "title": title, "description": description,
            "icon": icon, "fields": [_field(key, *field) for field in fields],
            "is_sensitive": sensitive, "audience_restricted": sensitive or restricted,
        }

    return [
        form("support", "Suporte de TI",
            "Solicite suporte para problemas técnicos com computadores, notebooks, monitores e periféricos.",
            "support", [
                ("equipment", "short_text", "Equipamento afetado"),
                ("problem", "select", "Tipo de problema", True, [
                    "Computador lento ou travando", "Computador não liga", "Monitor ou tela",
                    "Teclado ou mouse", "Internet ou rede", "Erro no Windows", "Outro"]),
                ("description", "long_text", "Descrição do problema"),
                ("started", "date", "Quando começou?", False),
                ("attachment", "attachment", "Imagem ou captura do erro", False),
            ]),
        form("access", "Acessos e Permissões",
            "Solicite criação, alteração ou liberação de acessos aos sistemas e recursos corporativos.",
            "access", [
                ("resource", "select", "Sistema ou recurso", True, [
                    "Questor", "SharePoint", "OneDrive", "Outlook", "Pastas corporativas", "VPN", "Outro"]),
                ("request", "select", "Tipo de solicitação", True, [
                    "Novo acesso", "Alteração de permissão", "Problema com acesso", "Revogação de acesso"]),
                ("employee", "short_text", "Colaborador que precisa do acesso"),
                ("reason", "long_text", "Justificativa"),
                ("date", "date", "Prazo desejado", False),
            ]),
        form("printers", "Impressoras e Scanners",
            "Solicite suporte para impressão, digitalização, instalação e problemas com impressoras.",
            "equipment", [
                ("printer", "short_text", "Impressora ou equipamento"),
                ("problem", "select", "Tipo de problema", True, [
                    "Não imprime", "Impressão com falhas", "Não digitaliza", "Impressora desconectada", "Instalação", "Outro"]),
                ("description", "long_text", "Descrição"),
                ("attachment", "attachment", "Foto ou captura do erro", False),
            ]),
        form("microsoft365", "E-mail e Microsoft 365",
            "Solicite suporte para Outlook, Teams, OneDrive, SharePoint e serviços Microsoft 365.",
            "access", [
                ("service", "select", "Serviço afetado", True, [
                    "Outlook", "Teams", "OneDrive", "SharePoint", "Conta Microsoft", "Outro"]),
                ("problem", "select", "Tipo de problema", True, [
                    "Não consigo acessar", "Problema de sincronização", "Erro no envio ou recebimento", "Configuração", "Outro"]),
                ("description", "long_text", "Descrição"),
                ("attachment", "attachment", "Captura do erro", False),
            ]),
        form("equipment", "Solicitação de Equipamentos",
            "Solicite equipamentos e periféricos necessários às atividades profissionais.",
            "equipment", [
                ("equipment", "select", "Equipamento solicitado", True, [
                    "Computador", "Notebook", "Monitor", "Teclado", "Mouse", "Headset", "Outro"]),
                ("quantity", "integer", "Quantidade", True, (),
                    "Informe uma quantidade inteira positiva. A solicitação não aprova automaticamente a compra."),
                ("reason", "long_text", "Justificativa"),
                ("date", "date", "Data desejada", False),
                ("employee", "short_text", "Colaborador que utilizará o equipamento"),
            ]),
        form("software", "Instalação de Programas",
            "Solicite instalação, atualização ou configuração de programas utilizados na empresa.",
            "request", [
                ("program", "short_text", "Nome do programa"),
                ("request", "select", "Tipo de solicitação", True, [
                    "Instalação", "Atualização", "Reinstalação", "Configuração", "Remoção"]),
                ("equipment", "short_text", "Equipamento de destino"),
                ("reason", "long_text", "Justificativa", True, (),
                    "A execução depende das licenças e autorizações necessárias."),
                ("date", "date", "Data desejada", False),
            ]),
        form("offboarding", "Desligamento de Colaborador",
            "Solicite à equipe responsável os procedimentos de TI relacionados ao desligamento de um colaborador.",
            "people", [
                ("employee", "short_text", "Nome completo do colaborador"),
                ("sector", "sector", "Setor do colaborador desligado"),
                ("date", "date", "Data prevista do desligamento"),
                ("block_at", "datetime", "Horário previsto para bloqueio dos acessos"),
                ("type", "select", "Tipo de desligamento", True, [
                    "Desligamento programado", "Desligamento imediato", "Outro"]),
                ("systems", "multiple", "Sistemas e acessos a revisar", True, [
                    "Conta Windows/AD", "Microsoft 365", "Outlook", "SharePoint/OneDrive", "VPN", "Questor", "Outros"]),
                ("equipment", "multiple", "Equipamentos a recolher", False, [
                    "Computador", "Notebook", "Monitor", "Celular", "Periféricos", "Outros"]),
                ("notes", "long_text", "Observações para a equipe de TI", False, (),
                    "Informe apenas o necessário para os procedimentos de TI, sem motivos pessoais desnecessários."),
            ], restricted=True),
    ]


# Os IDs são estáveis. Só adaptamos perguntas ainda idênticas às originais.
_REVISIONS = {
    "support": {
        "equipment": ("Qual equipamento apresenta o problema?", "Ex.: notebook da recepção ou monitor da sala 2."),
        "description": ("Descrição do problema", "O que você tentou fazer e o que aconteceu? Se apareceu um erro, copie a mensagem sem senhas."),
        "started": ("Quando você percebeu o problema?", "Se não souber a data, deixe em branco."),
    },
    "access": {
        "employee": ("Para quem é o acesso?", "Deixe em branco se for para o solicitante.", False),
        "reason": ("Justificativa do acesso", "Indique a pasta ou função, o nível de acesso e a tarefa que depende dele. Se houver erro, descreva-o."),
        "date": ("Para quando você precisa que o acesso seja liberado?", "Se não houver prazo, deixe em branco. Para retirar um acesso, informe a data da retirada."),
    },
    "printers": {
        "printer": ("Impressora ou equipamento", "Informe o nome que aparece no computador ou identifique o aparelho pela localização."),
        "description": ("Descrição", "O que acontece ao imprimir ou digitalizar? Para instalação, indique em qual computador."),
    },
    "microsoft365": {
        "service": ("Em qual serviço você precisa de ajuda?", ""),
        "description": ("Descrição do problema ou configuração", "Informe se usa o aplicativo ou o navegador e o que acontece. Não envie senhas nem códigos de verificação."),
    },
    "equipment": {
        "employee": ("Quem vai usar o equipamento?", "Preencha apenas se for outra pessoa.", False),
        "reason": ("Justificativa do pedido", "Para qual atividade precisa do equipamento? Se for uma troca, explique o motivo."),
        "quantity": ("Quantas unidades são necessárias?", "Informe um número inteiro a partir de 1. A compra depende de aprovação."),
    },
    "software": {
        "program": ("Qual programa e versão?", "Se não souber a versão, informe apenas o nome."),
        "equipment": ("Em qual computador?", "Ex.: meu notebook ou computador da recepção."),
        "reason": ("Justificativa ou instruções de configuração", "Se necessário, indique a licença disponível ou a configuração desejada.", False),
    },
    "offboarding": {
        "date": ("Data do desligamento, se diferente do bloqueio", "", False),
        "block_at": ("Quando a TI deve bloquear os acessos?", "Informe a data e a hora de Brasília."),
        "systems": ("Quais acessos a TI deve revisar?", "Marque os que conhece. A TI verificará os demais.", False),
        "notes": ("Orientações adicionais para a TI", "Ex.: quem receberá os arquivos de trabalho. Não informe o motivo do desligamento."),
    },
}


def get_cmais_presets():
    presets = _original_presets()
    for preset in presets:
        key = preset["provision_key"]
        fields = {field["id"]: field for field in preset["fields"]}
        for name, (label, help_text, *required) in _REVISIONS[key].items():
            field = fields[str(uuid5(FIELD_NAMESPACE, f"cmais:{key}:{name}"))]
            field.update(label=label, help_text=help_text)
            if required:
                field["required"] = required[0]
    return presets


def field_id(key, name):
    return str(uuid5(FIELD_NAMESPACE, f"cmais:{key}:{name}"))


# Identidade do cadastro e perguntas estruturais. Não inferir pelo texto de uma pergunta.
_ANCHORS = {
    "support": ("problem", "attachment"),
    "access": ("resource", "request"),
    "printers": ("printer", "problem"),
    "microsoft365": ("service", "problem"),
    "equipment": ("equipment", "quantity"),
    "software": ("program", "request"),
    "offboarding": ("employee", "block_at", "type"),
}


def published_key(snapshot, provision_key):
    if provision_key not in _ANCHORS:
        return None
    model = next(p for p in _original_presets() if p["provision_key"] == provision_key)
    if snapshot["title"] != model["title"]:
        return None
    # Perguntas com rótulo de setor ou prioridade não viram campo próprio na abertura.
    types = {f["id"]: f["type"] for f in snapshot["fields"] if not global_kind(f) and not is_priority_question(f)}
    expected = {f["id"]: f["type"] for f in model["fields"]}
    if all(types.get(field_id(provision_key, name)) == expected[field_id(provision_key, name)]
           for name in _ANCHORS[provision_key]):
        return provision_key
    return None


_SECTOR = r"(?:o )?(?:setor|departamento)"
_LEAVER = rf"(?:(?:do|da|o|a) )?{PERSON}(?: (?:desligad[oa]|que sera desligad[oa]))?"


def _asks_leaver_sector(field):
    """A pergunta visível pede claramente o setor da pessoa desligada? Na dúvida, não: o setor é acrescentado."""
    if global_kind(field) or field["type"] not in {"short_text", "select", "sector"}:
        return False
    label = _plain(re.sub(r"\([aAoO]\)", "", field["label"]))
    return any(re.fullmatch(pattern, label) for pattern in (
        rf"(?:(?:informe|selecione|qual)(?: e)? )?{_SECTOR}(?: e(?: o)? nome(?: completo)?)? {_LEAVER}",
        rf"nome(?: completo)?(?: e)? {_SECTOR} {_LEAVER}",
        rf"(?:em|de) (?:qual|que) {_SECTOR}(?: e)? {_LEAVER}(?: (?:trabalha|atua|trabalhava))?",
    ))


def intake_snapshot(snapshot, *, provision_key=None):
    """Aplica a revisão somente a novas solicitações, sem editar definições ou históricos."""
    from apps.tickets.portal_mode import portal_board_enabled

    original = {f["id"]: f for p in _original_presets() for f in p["fields"]}
    revised = {f["id"]: f for p in get_cmais_presets() for f in p["fields"]}
    # Mudanças de obrigatoriedade são exclusivas dos novos modelos.
    fields = [
        revised[f["id"]] if f == original.get(f["id"]) and revised[f["id"]]["required"] == f["required"] else f
        for f in snapshot["fields"]
    ]
    if portal_board_enabled() and published_key(snapshot, provision_key) == "offboarding":
        sector = original[field_id("offboarding", "sector")]
        # Com um rótulo geral, como "Setor", a pergunta sumiria e receberia o setor do solicitante.
        fields = [{**f, "label": sector["label"]} if f["id"] == sector["id"] and global_kind(f) else f for f in fields]
        if len(fields) < 40 and not any(f["id"] == sector["id"] or _asks_leaver_sector(f) for f in fields):
            position = next(i for i, f in enumerate(fields) if f["id"] == field_id("offboarding", "employee"))
            fields.insert(position + 1, sector)
    if "admission" in personnel_kinds(snapshot):
        hints = {
            "nome completo": "Informe o nome completo de quem vai iniciar na empresa.",
            "nome completo do novo colaborador": "Informe o nome de quem vai iniciar na empresa.",
            "setor do novo colaborador": "Escolha o setor de destino, mesmo que seja diferente do seu.",
            "data de início": "Informe o primeiro dia de trabalho para a TI preparar os acessos.",
            "observações": "Indique acessos, equipamentos ou configurações especiais. Não inclua senhas ou documentos pessoais.",
            "data de admissão": "A TI usará essa data para organizar a preparação dos acessos.",
            "acessos": "Indique os sistemas e pastas necessários para a função. Não envie senhas.",
            "equipamentos": "Indique os equipamentos necessários ou os que já estão disponíveis.",
        }
        fields = [
            {**field, "help_text": hints[field["label"].strip().casefold()]}
            if not field.get("help_text") and field["label"].strip().casefold() in hints else field
            for field in fields
        ]
    return {**snapshot, "fields": fields}


def standard_key(snapshot):
    """Reconhece modelos intactos e as revisões de abertura, sem depender só do título."""
    for original, revised in zip(_original_presets(), get_cmais_presets(), strict=True):
        if snapshot.get("title") != original["title"]:
            continue
        fields = snapshot["fields"]
        if len(fields) == len(original["fields"]) and all(
            field in (old, new) for field, old, new in zip(fields, original["fields"], revised["fields"], strict=True)
        ):
            return original["provision_key"]
    return None


def standard_subject(snapshot, cleaned, *, provision_key=None):
    """Somente opções conhecidas podem compor o título. Nunca inclui nomes ou texto livre."""
    key = published_key(snapshot, provision_key)
    if key and key != "offboarding" and not standard_key(snapshot):
        # Formulário personalizado: só valem as opções que ainda são as do modelo.
        model = next(p for p in _original_presets() if p["provision_key"] == key)
        anchors = {field_id(key, name) for name in _ANCHORS[key]}
        known = [(cleaned.get("cf_" + f["id"]), f["options"]) for f in model["fields"]
                 if f["type"] == "select" and f["id"] in anchors]
        if all(value in options and value != "Outro" for value, options in known):
            return " — ".join([snapshot["title"], *(value for value, _ in known)])
        return snapshot["title"]
    key = standard_key(snapshot)
    if key and key != "offboarding":
        options = [cleaned.get("cf_" + f["id"]) for f in snapshot["fields"] if f["type"] == "select"]
        if options and all(options) and "Outro" not in options:
            return " — ".join([snapshot["title"], *options])
    return snapshot["title"]


def contextual_help(form, key):
    if not key:
        return
    hints = {
        "access": ("reason", "Indique a pasta, o perfil ou a permissão e por que precisa do acesso. Para falhas, informe o erro e quem foi afetado. Para revogações, indique o acesso a retirar."),
        "equipment": ("reason", "Informe a finalidade e se é um pedido novo, adicional ou uma troca. Em caso de troca, identifique o equipamento atual."),
        "software": ("program", "Informe o nome e, se souber, a versão. Para instalação, indique na justificativa se já possui autorização ou licença."),
        "printers": ("description", "Descreva a falha ou, para instalação, indique em qual computador configurar a impressora ou o scanner."),
        "microsoft365": ("description", "Informe o que ocorre ou o que deseja configurar e se usa aplicativo, navegador ou celular. Não envie senhas ou códigos."),
        "offboarding": ("block_at", "Informe data e hora de Brasília. Para bloqueio imediato, informe o horário atual. O envio não bloqueia contas automaticamente."),
    }
    if key in hints:
        name, hint = hints[key]
        form.fields["cf_" + str(uuid5(FIELD_NAMESPACE, f"cmais:{key}:{name}"))].help_text = hint
