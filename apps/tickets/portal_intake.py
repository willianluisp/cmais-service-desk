"""Dados mínimos da abertura com o quadro ligado: assunto, local, impacto e descrição.

Assunto e descrição já perguntados pelo formulário pré-pronto não se repetem: passam a obrigatórios.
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


def add_portal_fields(form, *, actor=None, schema=()):
    if not portal_board_enabled():
        return
    from apps.custom_forms.globals import subject_fields

    extra = {}
    if actor is not None and can_attend(actor):
        extra["on_behalf_of"] = RequesterField(
            queryset=get_user_model().objects.filter(is_active=True).exclude(pk=actor.pk).order_by("first_name", "last_name", "username"),
            label="Abrir em nome de", required=False, empty_label="Para mim",
            help_text="Só para a TI. A pessoa escolhida será a solicitante, receberá os avisos e acompanhará o chamado.")
    subjects = [f"cf_{field['id']}" for field in subject_fields(schema)]
    subject = next((name for name in subjects if name in form.fields), None)
    if subject:
        form.fields[subject].required = True
        form.fields[subject].widget.is_required = True
    else:
        extra["subject"] = forms.CharField(label="Assunto", max_length=160,
            help_text="Resuma o problema em uma frase. Exemplo: impressora do financeiro não aparece.")
    extra["service_location"] = forms.CharField(label="Local", max_length=255,
        help_text="Onde a TI encontra você ou o equipamento: sala, andar ou unidade. Se trabalha de casa, escreva Remoto.")
    extra["impact"] = forms.ChoiceField(label="Quem está sendo afetado?",
        choices=[("", "Selecione uma opção"), *Ticket.Impact.choices])
    described = description_field(schema)
    name = f"cf_{described['id']}" if described else None
    first = {key: form.fields[key] for key in ("company", "sector") if key in form.fields}
    rest = {key: field for key, field in form.fields.items() if key not in first}
    if name in rest:
        rest[name].required = True
        rest[name].widget.is_required = True
    else:
        rest["description"] = forms.CharField(label="Descrição", max_length=10000, widget=forms.Textarea(attrs={"rows": 4}),
            help_text="Conte o que aconteceu, desde quando e o que você já tentou. Não informe senhas.")
    form.fields = {**first, **extra, **rest}
