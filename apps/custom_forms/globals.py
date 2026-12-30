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
    if not isinstance(label, str):
        return None
    label = unicodedata.normalize("NFKD", label)
    label = "".join(c for c in label if not unicodedata.combining(c))
    label = re.sub(r"[^a-z0-9 ]", "", label.casefold()).strip()
    if label in {"em qual setor voce trabalha", "setor do colaborador", "setor", "departamento", "setor do solicitante"}:
        return "sector"
    return None


PERSON = r"(?:colaborador|funcionari|empregad|estagiari|aprendiz|pessoa)\w*"
# Perguntas "Nome completo do colaborador" e "Horário previsto para bloqueio" do modelo de desligamento.
OFFBOARDING_IDS = {"829f0d47-3268-50cc-99ac-3725cd33d274", "b0138131-bda4-567d-9872-1ba28e2526ad"}


def _plain(text):
    text = unicodedata.normalize("NFKD", text if isinstance(text, str) else "")
    return re.sub(r"[^a-z0-9]+", " ", text.encode("ascii", "ignore").decode().casefold()).strip()


def personnel_kinds(snapshot):
    """Admissão ou desligamento de pessoas: {"admission"}, {"departure"}, os dois ou nenhum.

    A palavra no título não basta: "Desligamento de ramal" não é de pessoal. O título precisa citar a pessoa.
    Se ele não disser do que se trata ("Admissão", "Admissão RH"), valem as perguntas do formulário.
    """
    title = _plain(snapshot.get("title", ""))
    fields = snapshot.get("fields", [])
    labels = [_plain(field.get("label", "")) for field in fields]
    about_person = any(re.search(rf"\b{PERSON}|\bcargo\b|^nome completo$|^data d[ea] admissao$", label) for label in labels)
    kinds = set()
    for word, kind in (("admissao", "admission"), ("desligamento", "departure")):
        if re.search(rf"\b{word}(?: e (?:admissao|desligamento))?(?: d[aeo]s?| para)?(?: nov[ao]s?)? {PERSON}", title):
            kinds.add(kind)
        elif re.search(rf"\b{word}\b(?! (?:d[aeo]s?|para)\b)", title) and about_person:
            kinds.add(kind)
    if OFFBOARDING_IDS <= {field.get("id") for field in fields}:
        kinds.add("departure")
    return kinds
