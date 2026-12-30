"""Dados mínimos da abertura com o quadro ligado: assunto, local, impacto e descrição.

Pedidos estruturados preservam as perguntas publicadas.
"""

import re
import unicodedata

from django import forms
from django.contrib.auth import get_user_model

from .models import Ticket
from .permissions import can_attend
from .portal_mode import portal_board_enabled


def description_field(fields):
    """Primeira pergunta de texto longo que já faz o papel da descrição ("Descrição..." ou "Justificativa")."""
    for field in fields:
        label = unicodedata.normalize("NFKD", field.get("label", "")).casefold()
        label = "".join(char for char in label if not unicodedata.combining(char))
        if field.get("type") == "long_text" and re.match(r"(descricao|justificativa|descreva)\b", label.strip()):
            return field
    return None


class RequesterField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        name = user.get_full_name()
        return f"{name} ({user.get_username()})" if name else user.get_username()


def add_portal_fields(form, *, actor=None, snapshot=None, provision_key=None):
    if not portal_board_enabled():
        return
    from apps.custom_forms.globals import personnel_kinds, subject_fields
    from apps.custom_forms.presets import contextual_help, field_id, published_key, standard_key

    fallback = snapshot is None
    snapshot = snapshot or {"title": "", "fields": []}
    schema = snapshot["fields"]
    normalized = unicodedata.normalize("NFKD", snapshot.get("title", "")).encode("ascii", "ignore").decode().casefold()
    personnel = personnel_kinds(snapshot)
    intact = standard_key(snapshot)
    key = intact or published_key(snapshot, provision_key)
    contextual_help(form, intact)
    if key == "access":
        for field in schema:
            if field["type"] == "attachment" and field["required"]:
                control = form.fields.get("cf_" + field["id"])
                if control:
                    control.help_text = "Anexo obrigatório para enviar este pedido. Oculte dados pessoais e senhas. " + control.help_text
    planned = personnel or normalized in {"solicitacao de equipamentos", "instalacao de programas", "acessos e permissoes"}
    extra = {}
    if actor is not None and can_attend(actor):
        extra["on_behalf_of"] = RequesterField(
            queryset=get_user_model().objects.filter(is_active=True).exclude(pk=actor.pk).order_by("first_name", "last_name", "username"),
            label="Abrir em nome de", required=False, empty_label="Para mim",
            help_text="Só para a TI. A pessoa escolhida será a solicitante, receberá os avisos e acompanhará o chamado.")
    subjects = [f"cf_{field['id']}" for field in subject_fields(schema)]
    subject = next((name for name in subjects if name in form.fields), None)
    if subject and not planned and not key:
        form.fields[subject].required = True
        form.fields[subject].widget.is_required = True
    elif not subject and not key and planned:
        extra["subject"] = forms.CharField(label="Assunto", max_length=160, required=False,
            help_text="Se quiser diferenciar este pedido, inclua uma referência curta, sem dados sensíveis.")
    elif not subject and not key:
        extra["subject"] = forms.CharField(label="Assunto", max_length=160,
            help_text="Resuma o problema em uma frase. Exemplo: impressora do financeiro não aparece.")
    extra["service_location"] = forms.CharField(label="Local", max_length=255,
        help_text="Onde a TI encontra você ou o equipamento: sala, andar ou unidade. Se trabalha de casa, escreva Remoto.")
    extra["impact"] = forms.ChoiceField(label="Quem está sendo afetado?",
        choices=[("", "Selecione uma opção"), *Ticket.Impact.choices])
    if planned:
        extra.pop("impact")
        extra["service_location"].required = False
        extra["service_location"].help_text = "Informe a sala ou unidade apenas se precisar de atendimento presencial."
    if personnel:
        extra["service_location"].label = "Local de trabalho do colaborador"
        extra["service_location"].help_text = "Se houver equipamento para preparar ou recolher, informe onde. Para trabalho remoto, escreva Remoto."
        if any(field.get("label", "").strip().casefold() in {
            "local de trabalho", "local de trabalho do colaborador", "local", "unidade de trabalho"
        } for field in schema):
            extra.pop("service_location")
    if key in {"access", "microsoft365"}:
        extra.pop("service_location")
    elif key == "equipment":
        extra["service_location"].label = "Onde entregar ou instalar o equipamento?"
        extra["service_location"].help_text = "Informe a unidade e a sala, se já souber."
    elif key == "software":
        extra["service_location"].label = "Local para atendimento presencial"
    elif key == "printers":
        extra["service_location"].label = "Onde fica a impressora ou o scanner?"
        extra["service_location"].help_text = "Informe a unidade e a sala para localizar o equipamento."
    elif key == "offboarding" and "service_location" in extra:
        extra["service_location"].label = "Onde estão os equipamentos a recolher?"
        extra["service_location"].help_text = "Preencha apenas se houver equipamentos para devolver."
    elif key == "support" or fallback:
        extra["service_location"].required = False
        extra["service_location"].help_text = "Para atendimento presencial, informe a unidade e a sala."
    if fallback:
        extra["impact"].required = False
        extra["impact"].help_text = "Responda apenas se houver uma falha ou interrupção."
    if key in {"printers", "microsoft365"}:
        # Sem JavaScript a mesma regra é aplicada na validação do POST.
        choice = "cf_" + field_id(key, "problem")
        planned_option = "Instalação" if key == "printers" else "Configuração"
        form.fields[choice].widget.attrs["data-no-impact"] = planned_option
        if form.is_bound and form.data.get(choice) == planned_option:
            extra["impact"].required = False
            extra["impact"].widget.is_required = False
    described = description_field(schema)
    name = f"cf_{described['id']}" if described else None
    first = {key: form.fields[key] for key in ("company", "sector") if key in form.fields}
    rest = {key: field for key, field in form.fields.items() if key not in first}
    if name in rest:
        if not planned and not key:
            rest[name].required = True
            rest[name].widget.is_required = True
    elif "admission" in personnel and not any(
        field.get("type") == "long_text" or field.get("label", "").strip().casefold() in {"observações", "observacoes"}
        for field in schema
    ):
        rest["description"] = forms.CharField(label="Orientações para a admissão", required=False,
            max_length=10000, widget=forms.Textarea(attrs={"rows": 3}),
            help_text="Inclua apenas o que ainda não informou, como acessos específicos ou equipamento necessário.")
    elif key in {"access", "software", "support", "printers", "microsoft365"}:
        prompts = {
            "support": ("Descrição do problema", "Informe o equipamento, o que aconteceu e o que já tentou."),
            "access": ("Detalhes do acesso", "Se necessário, indique a pasta, o perfil, a permissão ou a mensagem de erro."),
            "software": ("Detalhes do pedido", "Informe em qual computador e, se souber, a versão ou a configuração necessária."),
            "printers": ("Descrição da solicitação", "Descreva a falha ou informe em qual computador instalar o equipamento."),
            "microsoft365": ("Detalhes do atendimento", "Se necessário, informe se usa aplicativo, navegador ou celular e o que ocorre."),
        }
        label, hint = prompts[key]
        rest["description"] = forms.CharField(label=label, required=key in {"support", "printers"},
            max_length=10000, widget=forms.Textarea(attrs={"rows": 3}), help_text=hint + " Não envie senhas.")
    elif not personnel:
        rest["description"] = forms.CharField(label="Descrição", max_length=10000, widget=forms.Textarea(attrs={"rows": 4}),
            help_text="Explique o que precisa e, se houver erro, copie a mensagem. Não informe senhas.")
    if fallback:
        rest["description"].label = "O que você precisa ou qual problema encontrou?"
        rest["description"].help_text = "Descreva o pedido ou informe o que ocorreu e o que já tentou. Não envie senhas."
    if key in {"printers", "microsoft365"}:
        impact = extra.pop("impact")
        ordered = {}
        for field_name, field in rest.items():
            ordered[field_name] = field
            if field_name == choice:
                ordered["impact"] = impact
        rest = ordered
    form.fields = {**first, **extra, **rest}
