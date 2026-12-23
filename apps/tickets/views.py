from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache

from .forms import TicketForm
from .models import Attachment, Ticket
from .permissions import visible_tickets
from .portal_mode import portal_board_enabled
from .services import create_ticket


def _ticket(request, pk):
    return get_object_or_404(
        visible_tickets(request.user, Ticket.objects.select_related("requester", "category", "assignee", "company", "intake_context")),
        pk=pk,
    )


@login_required
@never_cache
def ticket_list(request):
    tickets = visible_tickets(request.user, Ticket.objects.all())
    if request.GET.get("view") == "mine":
        tickets = tickets.filter(Q(requester=request.user) | Q(opened_by=request.user))
    query = request.GET.get("q", "").strip()[:160]
    status = request.GET.get("status", "")
    priority = request.GET.get("priority", "")
    if query:
        tickets = tickets.filter(Q(number__icontains=query) | Q(title__icontains=query))
    if status in Ticket.Status.values or status in Ticket.PORTAL_STATUS_GROUPS:
        normalized = status if status in Ticket.PORTAL_STATUS_GROUPS else Ticket.portal_status_for(status)
        tickets = tickets.filter(status__in=Ticket.PORTAL_STATUS_GROUPS[normalized])
        status = normalized
    if priority in Ticket.Priority.values:
        tickets = tickets.filter(priority=priority)
    raw_counts = dict(tickets.order_by().values("status").annotate(total=Count("pk")).values_list("status", "total"))
    counts = {key: sum(raw_counts.get(value, 0) for value in values)
              for key, values in Ticket.PORTAL_STATUS_GROUPS.items()}
    page = Paginator(tickets.select_related("category", "requester", "assignee"), 20).get_page(
        request.GET.get("page")
    )
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "tickets/list.html", {
        "page_obj": page, "counts": counts, "q": query, "status": status,
        "priority": priority, "statuses": Ticket.portal_status_labels().items(),
        "priorities": Ticket.Priority.choices, "filters_query": params.urlencode(),
        "active_page": "tickets",
    })


@login_required
@never_cache
def ticket_create(request, standard=False):
    if request.method == "GET" and not standard:
        from apps.custom_forms.views import choose

        return choose(request)
    from apps.custom_forms.services import standard_support

    state, support = standard_support(request.user)
    if state == "unavailable":
        raise Http404
    if support:
        from apps.custom_forms.views import request_form

        return request_form(request, support.pk)
    files = request.FILES.copy()
    if request.FILES:
        files.setlist("attachments", request.FILES.getlist("attachments"))
    initial = {}
    if request.method == "GET":
        from apps.sectors.intake import intake_selection

        initial, response = intake_selection(request)
        if response is not None:
            return response
    form = TicketForm(request.POST if request.method == "POST" else None, files or None, initial=initial, actor=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            ticket = create_ticket(actor=request.user, **{
                "description": "Solicitação de suporte técnico pelo portal.", **form.cleaned_data})
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, f"Chamado {ticket.number} registrado com sucesso. Você pode acompanhar as atualizações nesta página.")
            return redirect("tickets:detail", pk=ticket.pk)
    return render(request, "tickets/create.html", {"form": form, "active_page": "new_ticket"})


def _progress_percent(ticket):
    if ticket.planner_checklist_total:
        percent = round(100 * ticket.planner_checklist_completed / ticket.planner_checklist_total)
    else:
        percent = ticket.planner_percent_complete or 0
    return max(0, min(100, percent))


def _detail(request, ticket, *, bound=None, response_status=200):
    from apps.accounts.permissions import is_portal_admin
    from apps.custom_forms.models import FormSubmission
    from apps.custom_forms.services import answer_rows
    from apps.planner_integration.assignees import ticket_assignee_names
    from apps.tickets.permissions import is_ti

    can_view_checklist = is_ti(request.user) or is_portal_admin(request.user)
    # Only the percentage reaches requesters; checklist item names stay private.
    progress_percent = _progress_percent(ticket)
    if not can_view_checklist:
        # Strip the private projection before handing the ticket to any template.
        ticket.planner_checklist = []
        ticket.planner_checklist_completed = ticket.planner_checklist_total = 0

    events = ticket.events.select_related("actor")
    events = events.filter(is_internal=False)
    attachments = list(ticket.attachments.all())
    submission = FormSubmission.objects.filter(ticket=ticket).first()
    comments = ticket.comments.filter(is_internal=False).select_related("author")
    answers = answer_rows(submission, attachments) if submission else []
    board = {}
    if portal_board_enabled():
        from .attendance import available_actions
        from .attendance_forms import ActionForm

        board = {"actions": {name: (bound or {}).get(name) or ActionForm(name, ticket, request.user)
                             for name in available_actions(request.user, ticket)},
                 "open_action": next(iter(bound), None) if bound else None}
        from .portal_intake import description_field

        described = description_field(submission.schema_snapshot["fields"]) if submission else None
        if described and submission.answers.get(described["id"]) == ticket.description:
            # A descrição já aparece em bloco próprio.
            answers = answer_rows(submission, attachments, skip={described["id"]})
    else:
        # Antes da virada, os comentários copiados do Planner continuam no painel de observações.
        comments = comments.filter(external_id__isnull=True)
    return render(request, "tickets/detail_portal.html" if board else "tickets/detail.html", {
        **board, "ticket": ticket, "events": events, "attachments": attachments,
        "can_view_planner_checklist": can_view_checklist,
        "progress_percent": progress_percent,
        "planner_assignee_names": ticket_assignee_names(ticket) if not ticket.is_sensitive else [],
        "comments": comments,
        "custom_submission": submission, "custom_answers": answers,
        "is_owner": ticket.requester_id == request.user.pk,
        "can_delete_ticket": request.user.is_active and request.user.groups.filter(name="ADMIN_PORTAL").exists(),
        "active_page": "tickets",
    }, status=response_status)


@login_required
@never_cache
def ticket_detail(request, pk):
    return _detail(request, _ticket(request, pk))


@login_required
@never_cache
def attachment_download(request, pk, attachment_id):
    ticket = _ticket(request, pk)
    attachment = get_object_or_404(Attachment, pk=attachment_id, ticket=ticket)
    from .uploads import private_storage

    try:
        file = private_storage().open(attachment.storage_key, "rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    response = FileResponse(file, as_attachment=True, filename=attachment.original_name,
                            content_type=attachment.mime_type)
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@never_cache
def attachment_preview(request, pk, attachment_id):
    ticket = _ticket(request, pk)
    attachment = get_object_or_404(Attachment, pk=attachment_id, ticket=ticket)
    if attachment.mime_type not in {"application/pdf", "image/png", "image/jpeg"}:
        raise Http404
    from .uploads import private_storage

    try:
        file = private_storage().open(attachment.storage_key, "rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    response = FileResponse(
        file,
        as_attachment=False,
        filename=attachment.original_name,
        content_type=attachment.mime_type,
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'none'; style-src 'none'; object-src 'none'; "
        "frame-ancestors 'self'; sandbox"
    )
    return response
