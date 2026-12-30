import uuid

from django import forms

from .models import Ticket


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    widget = MultipleFileInput

    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else ([data] if data else [])
        return [super(MultipleFileField, self).clean(item, initial) for item in files]


class TicketForm(forms.Form):
    """Os campos dinâmicos alimentam create_ticket, sem salvar uma instância parcial."""

    submission_key = forms.UUIDField(required=False, widget=forms.HiddenInput, initial=uuid.uuid4)

    def __init__(self, *args, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        from apps.sectors.intake import add_global_fields

        add_global_fields(self)
        from .portal_intake import add_portal_fields

        add_portal_fields(self, actor=actor)

    def clean(self):
        cleaned = super().clean()
        cleaned['title'] = cleaned.pop('subject', None) or 'Suporte técnico'
        if 'on_behalf_of' in cleaned:
            cleaned['requester'] = cleaned.pop('on_behalf_of')
        cleaned['priority'] = Ticket.Priority.NORMAL
        return cleaned
