from django import forms

from .attendance import assignable_users, display_name
from .models import Ticket


class AssigneeField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        return display_name(user)


def _next_action(initial=""):
    return forms.CharField(label="Próxima ação", max_length=255, initial=initial,
                           widget=forms.TextInput(attrs={"placeholder": "O que será feito agora e por quem"}))


def _long(label, limit, help_text=""):
    return forms.CharField(label=label, max_length=limit, help_text=help_text, widget=forms.Textarea(attrs={"rows": 3}))


def _fields(action, ticket, user):
    priority = forms.ChoiceField(label="Prioridade", choices=Ticket.Priority.choices, initial=ticket.priority)
    people = assignable_users(ticket)
    kinds = Ticket.ClosingKind
    if action == "triage":
        mine = user.pk if people.filter(pk=user.pk).exists() else None
        return {"priority": priority, "assignee": AssigneeField(queryset=people, label="Responsável", initial=mine),
                "next_action": _next_action()}
    if action == "transfer":
        return {"assignee": AssigneeField(queryset=people.exclude(pk=ticket.assignee_id), label="Novo responsável"),
                "reason": forms.CharField(label="Motivo da troca", max_length=500), "next_action": _next_action(ticket.next_action)}
    if action == "plan":
        return {"next_action": _next_action(ticket.next_action), "priority": priority}
    if action == "wait":
        return {"waiting_for": forms.CharField(label="De quem ou do que se espera?", max_length=255,
            help_text="O solicitante verá este motivo. Se precisar de uma resposta, explique o que falta.",
            widget=forms.TextInput(attrs={"placeholder": "Exemplo: retorno do fornecedor"}))}
    if action == "resume":
        return {"next_action": _next_action(ticket.next_action)}
    if action == "close":
        return {"kind": forms.ChoiceField(label="Como o chamado termina?", choices=kinds.choices, initial=kinds.SOLUCAO),
                "note": _long("Solução ou motivo", 5000, "O solicitante lê este texto. Diga o que resolveu ou por que o chamado foi encerrado.")}
    if action == "dismiss":
        return {"kind": forms.ChoiceField(label="Motivo", choices=[c for c in kinds.choices if c[0] != kinds.SOLUCAO]),
                "note": _long("Explique para o solicitante", 5000)}
    if action == "request_reopen":
        return {"reason": _long("O que voltou a acontecer?", 2000, "A TI recebe o pedido e decide se reabre este chamado.")}
    if action == "reopen":
        current = ticket.assignee_id if people.filter(pk=ticket.assignee_id).exists() else None
        return {"assignee": AssigneeField(queryset=people, label="Responsável", initial=current), "next_action": _next_action()}
    if action == "refuse_reopen":
        return {"reason": _long("Motivo da recusa", 2000, "O solicitante lê este texto.")}
    return {"body": forms.CharField(label="Mensagem", max_length=5000, required=False, widget=forms.Textarea(attrs={"rows": 3})),
            "upload": forms.FileField(label="Anexo (opcional)", required=False, help_text="PDF, PNG ou JPEG, até 2 MB.",
                                      widget=forms.FileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}))}


class ActionForm(forms.Form):
    """Campos de uma ação do atendimento. As regras são conferidas de novo em attendance.py."""

    def __init__(self, action, ticket, user, *args, **kwargs):
        super().__init__(*args, auto_id=f"{action}-%s", **kwargs)
        self.fields.update(_fields(action, ticket, user))
        if action != "message":
            self.fields["version"] = forms.IntegerField(widget=forms.HiddenInput, initial=ticket.version)
