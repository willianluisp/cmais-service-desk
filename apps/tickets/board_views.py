from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, F, Q
from django.http import Http404, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import attendance
from .attendance_forms import ActionForm
from .models import Ticket
from .permissions import can_attend, visible_tickets
from .portal_mode import portal_board_enabled
from .views import _detail, _ticket

COLUMN_LIMIT = 50
CLOSED_LIMIT = 15
PRIORITY_RANK = {"CRITICA": 0, "ALTA": 1, "NORMAL": 2, "BAIXA": 3}

DONE = {
    "triage": "Triagem registrada.", "transfer": "Responsável alterado.", "plan": "Atendimento atualizado.",
    "wait": "Chamado em espera.", "resume": "Atendimento retomado.", "close": "Chamado fechado. O solicitante será avisado.",
    "dismiss": "Chamado fechado. O solicitante será avisado.", "request_reopen": "Pedido enviado. A TI vai avaliar e responder aqui.",
    "reopen": "Chamado reaberto.", "refuse_reopen": "Pedido recusado. O solicitante será avisado.", "message": "Registrado no chamado.",
}


@login_required
@never_cache
@require_GET
def board(request):
    if not portal_board_enabled():
        raise Http404
    if not can_attend(request.user):
        raise PermissionDenied
    query = request.GET.get("q", "").strip()[:160]
    mine = request.GET.get("mine") == "1"
    tickets = visible_tickets(request.user, Ticket.objects.all())
    # Os destaques contam tudo, mesmo com filtro: nenhum chamado novo fica escondido.
    alerts = tickets.aggregate(untriaged=Count("pk", filter=Q(status=Ticket.Status.ABERTO)),
                               reopen=Count("pk", filter=Q(reopen_requested_at__isnull=False)))
    if query:
        tickets = tickets.filter(Q(number__icontains=query) | Q(title__icontains=query))
    if mine:
        tickets = tickets.filter(assignee=request.user)
    tickets = tickets.select_related("requester", "assignee", "intake_context")
    columns = []
    for key, label in Ticket.portal_status_labels().items():
        rows = tickets.filter(status__in=Ticket.PORTAL_STATUS_GROUPS[key])
        total = rows.count()
        if key == "RESOLVIDO":
            # Pedido de reabertura primeiro; depois, os fechados mais recentes.
            cards = list(rows.order_by(F("reopen_requested_at").asc(nulls_last=True), "-updated_at")[:max(CLOSED_LIMIT, alerts["reopen"])])
        else:
            cards = sorted(rows.order_by("created_at")[:COLUMN_LIMIT], key=lambda t: PRIORITY_RANK.get(t.priority, 9))
        columns.append({"key": key, "label": label, "cards": cards, "total": total, "hidden": total - len(cards)})
    return render(request, "tickets/board.html", {"columns": columns, "alerts": alerts, "q": query, "mine": mine,
                                                  "active_page": "board"})


# O que cada arraste significa: (coluna de origem, coluna de destino) -> (ação, título).
MOVES = {
    ("ABERTO", "EM_ATENDIMENTO"): ("triage", "Fazer a triagem"),
    ("ABERTO", "RESOLVIDO"): ("dismiss", "Fechar sem atender"),
    ("EM_ATENDIMENTO", "AGUARDANDO"): ("wait", "Colocar em espera"),
    ("EM_ATENDIMENTO", "RESOLVIDO"): ("close", "Fechar chamado"),
    ("AGUARDANDO", "EM_ATENDIMENTO"): ("resume", "Retomar atendimento"),
    ("AGUARDANDO", "RESOLVIDO"): ("close", "Fechar chamado"),
    ("RESOLVIDO", "EM_ATENDIMENTO"): ("reopen", "Reabrir chamado"),
}


def _refusal(origin, column, action):
    if origin == column:
        return "O chamado já está nesta coluna. Atualize a página para ver a situação atual."
    if action == "reopen":
        return "Um chamado fechado só volta quando o solicitante pede a reabertura."
    if action:
        return "Só o responsável muda o estado deste chamado. Para assumir, abra o chamado e troque o responsável para você."
    if origin == "ABERTO":
        return "Faça a triagem primeiro: arraste para Em andamento."
    if origin == "RESOLVIDO":
        return "Um chamado reaberto volta para Em andamento."
    return "Um chamado já triado não volta para Em aberto."


@login_required
@never_cache
@require_GET
def move(request, pk, column):
    """Formulário do movimento, ou o motivo de não poder. Nada muda aqui: quem grava é act()."""
    if not portal_board_enabled() or column not in Ticket.PORTAL_STATUS_GROUPS:
        raise Http404
    if not can_attend(request.user):
        raise PermissionDenied
    ticket = _ticket(request, pk)
    origin = Ticket.portal_status_for(ticket.status)
    action, title = MOVES.get((origin, column), (None, ""))
    context = {"ticket": ticket, "action": action}
    if action in attendance.available_actions(request.user, ticket):
        context |= {"title": title, "form": ActionForm(action, ticket, request.user)}
    else:
        context |= {"title": "Não dá para mover", "reason": _refusal(origin, column, action)}
    return render(request, "tickets/_move.html", context)


def _after(request, pk):
    """Quem veio do quadro volta para ele, com os mesmos filtros."""
    if request.POST.get("from_board") != "1":
        return redirect("tickets:detail", pk=pk)
    sent = QueryDict(request.POST.get("board_filters", "")[:500])
    filters = {key: sent[key] for key in ("q", "mine") if sent.get(key)}
    return redirect(reverse("tickets:board") + (f"?{urlencode(filters)}" if filters else ""))


@login_required
@never_cache
@require_POST
def act(request, pk, action):
    if not portal_board_enabled() or action not in attendance.ACTIONS:
        raise Http404
    ticket = _ticket(request, pk)
    form = ActionForm(action, ticket, request.user, request.POST, request.FILES)
    if form.is_valid():
        try:
            attendance.ACTIONS[action](actor=request.user, ticket_id=pk, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
            # Com a tela já atualizada, o próximo envio vale para a situação que a pessoa está vendo.
            ticket = _ticket(request, pk)
            form.data = form.data.copy()
            form.data["version"] = ticket.version
        else:
            messages.success(request, DONE[action])
            return _after(request, pk)
    if action not in attendance.available_actions(request.user, ticket):
        # O estado mudou e a ação não existe mais: o motivo aparece como aviso, sem o formulário.
        errors = form.non_field_errors()
        if not errors:
            raise PermissionDenied
        messages.error(request, " ".join(errors))
        return redirect("tickets:detail", pk=pk)
    return _detail(request, ticket, bound={action: form}, response_status=400)


@login_required
@never_cache
@require_POST
def checklist(request, pk):
    if not portal_board_enabled():
        raise Http404
    _ticket(request, pk)
    attendance.update_checklist(actor=request.user, ticket_id=pk, done=set(request.POST.getlist("done")))
    messages.success(request, "Checklist salvo.")
    return redirect("tickets:detail", pk=pk)
