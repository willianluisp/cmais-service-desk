from datetime import date, datetime, time, timedelta

from django import forms
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from .models import Ticket, TicketEvent
from .permissions import sees_all_tickets


def _users(rows, field, *, grouped=False):
    users = get_user_model().objects.filter(pk__in=rows.order_by().values(field)).order_by(
        "first_name", "last_name", "username"
    )
    if grouped:
        users = users.prefetch_related("groups")
    groups = {"Supervisores": [], "Colaboradores": []}
    for user in users:
        supervisor = grouped and any(
            group.name.upper().startswith("SUPERVIS") for group in user.groups.all()
        )
        groups["Supervisores" if supervisor else "Colaboradores"].append(
            (str(user.pk), user.get_full_name() or user.get_username())
        )
    return [(key, values) for key, values in groups.items() if values] if grouped else groups["Colaboradores"]


def _date(label):
    return forms.DateField(label=label, required=False, input_formats=["%Y-%m-%d"],
                           widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))


class TicketFilters(forms.Form):
    start = _date("Abertura a partir de")
    end = _date("Abertura até")
    requester = forms.ChoiceField(label="Solicitante", required=False)
    opener = forms.ChoiceField(label="Aberto por", required=False)
    assignee = forms.ChoiceField(label="Responsável atual", required=False)
    reopen = forms.BooleanField(label="Com pedido de reabertura", required=False)
    closer = forms.ChoiceField(label="Fechado por (portal)", required=False)
    company = forms.ChoiceField(label="Empresa", required=False)
    sector = forms.ChoiceField(label="Setor", required=False)

    def __init__(self, data, *, visible, user):
        super().__init__(data, label_suffix="")
        self.pairs = {}
        rows = visible.order_by()
        companies = {}
        for company, name, sector, label in rows.exclude(company=None).values_list(
            "company_id", "company__name", "intake_context__sector_id", "intake_context__sector__name"
        ).distinct().order_by("company__name", "intake_context__sector__name"):
            companies[str(company)] = name
            if sector:
                self.pairs.setdefault(str(company), []).append((str(sector), label))
        self.fields["company"].choices = [("", "Todas"), *companies.items()]
        selected = data.get("company")
        self.fields["sector"].choices = [("", "Todos"), *self.pairs.get(selected, [])]
        if not selected:
            self.fields["sector"].widget.attrs["disabled"] = True
        self.fields["sector"].error_messages["invalid_choice"] = "Selecione um setor da empresa escolhida."
        if not sees_all_tickets(user) or data.get("view") == "mine":
            for name in ("requester", "opener", "assignee", "closer", "reopen"):
                del self.fields[name]
            return
        self.fields["requester"].choices = [("", "Todos"), *_users(rows, "requester", grouped=True)]
        openers = _users(rows, "opened_by", grouped=True)
        if openers:
            self.fields["opener"].choices = [("", "Todos"), *openers]
        else:
            self.fields["opener"].choices = [("", "Sem registro de abertura")]
        local = _users(rows, "assignee")
        remote = rows.filter(assignee=None).values_list("planner_assignee_names", flat=True).distinct()
        names = sorted({name for group in remote for name in group if name}, key=str.casefold)
        self.fields["assignee"].choices = [("", "Todos"), *local, *[("planner:" + n, n + " (Planner)") for n in names]]
        last_close = TicketEvent.objects.filter(ticket_id=OuterRef("pk"), event_type="CLOSED",
                                                 is_internal=False).order_by("-detected_at", "-pk")
        self.closed = rows.filter(status=Ticket.Status.FECHADO).annotate(
            last_closer=Subquery(last_close.values("actor_id")[:1])
        )
        closers = _users(self.closed, "last_closer")
        if closers:
            self.fields["closer"].choices = [("", "Todos"), *closers]
        else:
            self.fields["closer"].choices = [("", "Sem fechamento registrado no portal")]

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["start"] > data["end"]:
            self.add_error("end", "A data final deve ser igual ou posterior à data inicial.")
        return data

    def apply(self, tickets):
        if not self.is_valid():
            return tickets.none()
        data = self.cleaned_data
        if data["start"]:
            tickets = tickets.filter(created_at__gte=timezone.make_aware(datetime.combine(data["start"], time.min)))
        if data["end"] and data["end"] < date.max:
            tomorrow = data["end"] + timedelta(days=1)
            tickets = tickets.filter(created_at__lt=timezone.make_aware(datetime.combine(tomorrow, time.min)))
        for key, field in (("requester", "requester"), ("opener", "opened_by"), ("company", "company"),
                           ("sector", "intake_context__sector")):
            if value := data.get(key):
                tickets = tickets.filter(**{field: value})
        if data.get("reopen"):
            tickets = tickets.filter(reopen_requested_at__isnull=False)
        if closer := data.get("closer"):
            tickets = tickets.filter(pk__in=self.closed.filter(last_closer=closer).values("pk"))
        if assignee := data.get("assignee"):
            if not assignee.startswith("planner:"):
                return tickets.filter(assignee=assignee)
            name = assignee.removeprefix("planner:")
            tickets = tickets.filter(assignee=None)
            if connection.features.supports_json_field_contains:
                return tickets.filter(planner_assignee_names__contains=[name])
            # SQLite de desenvolvimento não oferece contains para JSON.
            matches = [pk for pk, names in tickets.values_list("pk", "planner_assignee_names") if name in names]
            tickets = tickets.filter(pk__in=matches)
        return tickets
