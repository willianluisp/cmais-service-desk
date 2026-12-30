import re
import unicodedata


def is_priority_question(field):
    if field.get('type') == 'priority':
        return True
    label = unicodedata.normalize('NFKD', field.get('label', ''))
    label = ''.join(c for c in label if not unicodedata.combining(c))
    label = re.sub(r'[^a-z0-9 ]', '', label.casefold()).strip()
    return bool(re.fullmatch(r'(?:qual (?:e )?(?:a |o )?)?(?:nivel de |grau de )?(?:prioridade|urgencia)(?: do chamado| da solicitacao| deste chamado| deste pedido)?', label))


def is_subject(field):
    """Explicit subject type, plus the equivalent manually configured legacy text field."""
    return field.get('type') == 'subject' or (
        field.get('type') == 'short_text' and field.get('label', '').strip().casefold() == 'assunto')


def subject_fields(fields):
    """An explicit subject wins over a legacy text question without rewriting schemas."""
    return [field for field in fields if field.get('type') == 'subject'] or [field for field in fields if is_subject(field)]


def global_kind(field):
    label = field.get("label", "")
    if not isinstance(label, str) or field.get("type") == "attachment":
        return None
    label = unicodedata.normalize("NFKD", label)
    label = "".join(c for c in label if not unicodedata.combining(c))
    label = re.sub(r"[^a-z0-9 ]", "", label.casefold()).strip()
    if label in {"em qual setor voce trabalha", "setor do colaborador", "setor", "departamento", "setor do solicitante"}:
        return "sector"
    return None


PERSON = (
    r"(?:colaborador(?:a|es|as)?|(?:funcionari|empregad|estagiari|soci|terceirizad)[oa]s?|"
    r"(?:(?:jovem|jovens) )?aprendiz(?:es)?|pessoas?(?! juridicas?\b)|prestador(?:a|es|as)?(?: de servicos?)?)"
)
PERSON_OBJECT = rf"(?: d[aeo]s?| para)?(?: mais)?(?: uma?| uns| umas)?(?: nov[ao]s?)?(?: ex)? {PERSON}\b"
# Perguntas "Nome completo do colaborador" e "Horário previsto para bloqueio" do modelo de desligamento.
OFFBOARDING_IDS = {"829f0d47-3268-50cc-99ac-3725cd33d274", "b0138131-bda4-567d-9872-1ba28e2526ad"}


def _plain(text):
    text = unicodedata.normalize("NFKD", text if isinstance(text, str) else "")
    return re.sub(r"[^a-z0-9]+", " ", text.encode("ascii", "ignore").decode().casefold()).strip()


def personnel_kinds(snapshot):
    """Preserva o modelo publicado e exige que o objeto da ação seja uma pessoa."""
    fields = snapshot.get("fields", [])
    if OFFBOARDING_IDS <= {field.get("id") for field in fields}:
        return {"departure"}
    title = _plain(re.sub(r"\([aAoO]\)", "", snapshot.get("title") or ""))
    labels = {_plain(re.sub(r"\([aAoO]\)", "", field.get("label") or "")) for field in fields}
    kinds = set()
    for word, kind in (("admissao", "admission"), ("desligamento", "departure")):
        if re.search(rf"\b{word}(?: e (?:admissao|desligamento))?{PERSON_OBJECT}", title):
            kinds.add(kind)
        elif re.fullmatch(rf"(?:rh )?{word}(?: rh)?", title) and (
            any(re.fullmatch(rf"nome(?: completo)?{PERSON_OBJECT}", label) for label in labels)
            or (word == "admissao" and labels & {"nome completo", "data de admissao"})
        ):
            kinds.add(kind)
    # Formulários legados que combinam data de admissão e primeiro acesso.
    if re.fullmatch(r"admissao \w+", title) and {"data de admissao", "primeiro acesso"} <= labels:
        kinds.add("admission")
    return kinds


def ambiguous_personnel_title(snapshot):
    return bool(re.search(r"\b(?:admissao|desligamento)\b", _plain(snapshot.get("title")))) and not personnel_kinds(snapshot)
