"""Leva ao Planner o que a TI mudou no quadro do portal, enquanto os dois funcionam juntos.

A ação grava a pendência na mesma transação; o Celery publica em segundos e repete em caso de falha.
Só coluna, conclusão e prioridade vão ao cartão: responsável, próxima ação, mensagens e solução ficam
no portal. Enquanto há pendência, a leitura do Planner não altera o chamado, para não desfazer a ação.
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.tickets.models import Ticket, TicketEvent
from apps.tickets.portal_mode import planner_coexists

from .client import PlannerError, configured_client
from .configuration import automation_enabled, bucket_id
from .jobs import defer_graph
from .models import PlannerPortalMove

logger = logging.getLogger(__name__)

# O Graph pode devolver o cartão antigo logo depois da gravação.
SETTLE = timedelta(seconds=60)
BUCKETS = {"ABERTO": "PLANNER_INTAKE_BUCKET_ID", "EM_ATENDIMENTO": "PLANNER_IN_PROGRESS_BUCKET_ID",
           "AGUARDANDO": "PLANNER_WAITING_BUCKET_ID", "RESOLVIDO": "PLANNER_COMPLETED_BUCKET_ID"}
PRIORITIES = {"BAIXA": 9, "NORMAL": 5, "ALTA": 3, "CRITICA": 1}


def request_move(ticket, *, status=False, priority=False):
    """Chamar dentro da transação da ação, com o chamado travado."""
    if not (status or priority) or not planner_coexists() or ticket.is_sensitive or ticket.planner_deleted_at:
        return
    move, _ = PlannerPortalMove.objects.get_or_create(ticket=ticket)
    move.status_pending = move.status_pending or status
    move.priority_pending = move.priority_pending or priority
    move.revision += 1
    move.attempts, move.available_at, move.last_error_code = 0, timezone.now(), ""
    move.save()


def blocking_moves(now=None):
    """Pendências (ou gravações recentes) que impedem a leitura do Planner de mexer no chamado."""
    if not planner_coexists():
        return PlannerPortalMove.objects.none()
    return PlannerPortalMove.objects.filter(
        Q(status_pending=True) | Q(priority_pending=True) | Q(settle_until__gt=now or timezone.now()))


def ensure_no_move(ticket_id):
    if blocking_moves().filter(ticket_id=ticket_id).exists():
        raise PlannerError("PORTAL_MOVE_PENDING",
                           "Uma mudança feita no portal está sendo enviada ao Planner. Aguarde um minuto.", status=409)


def _percent(status, current):
    if status == "RESOLVIDO":
        return 100
    if status == "ABERTO":
        return 0
    return current if 0 < current < 100 else 50


def _payload(ticket, move, task):
    payload = {}
    if move.status_pending:
        status = Ticket.portal_status_for(ticket.status)
        # Coluna sem configuração (Aguardando é opcional): o cartão fica onde está.
        bucket = bucket_id(BUCKETS[status]) or task["bucketId"]
        if bucket != task["bucketId"]:
            payload["bucketId"] = bucket
        percent = _percent(status, task["percentComplete"])
        if percent != task["percentComplete"]:
            payload["percentComplete"] = percent
    if move.priority_pending and task.get("priority") != PRIORITIES[ticket.priority]:
        payload["priority"] = PRIORITIES[ticket.priority]
    return payload


def _publish(move, client):
    from .services import validate_snapshot

    ticket = Ticket.objects.get(pk=move.ticket_id)
    task = validate_snapshot(client.get_task(ticket.planner_task_id), ticket)
    payload = _payload(ticket, move, task)
    result = client.update_task(ticket.planner_task_id, payload, etag=task.get("@odata.etag", "")) if payload else task
    with transaction.atomic():
        current = Ticket.objects.select_for_update().get(pk=ticket.pk)
        moved_in_planner = move.status_pending and (task["bucketId"], task["percentComplete"]) != (
            current.planner_bucket_id, current.planner_percent_complete)
        now = timezone.now()
        etag = result.get("@odata.etag", "")
        Ticket.objects.filter(pk=current.pk).update(
            planner_bucket_id=payload.get("bucketId", task["bucketId"]),
            planner_percent_complete=payload.get("percentComplete", task["percentComplete"]),
            planner_etag=etag if isinstance(etag, str) else "", next_planner_sync_at=now + SETTLE,
            sync_state=Ticket.SyncState.SYNCED, sync_error_code="")
        PlannerPortalMove.objects.filter(pk=move.pk).update(settle_until=now + SETTLE)
        # Se outra ação chegou durante o envio, a pendência continua para a próxima rodada.
        PlannerPortalMove.objects.filter(pk=move.pk, revision=move.revision).update(
            status_pending=False, priority_pending=False, last_error_code="")
        if moved_in_planner and ("bucketId" in payload or "percentComplete" in payload):
            TicketEvent.objects.get_or_create(
                idempotency_key=f"portal-move:{ticket.pk}:{move.revision}",
                defaults={"ticket": current, "event_type": "PORTAL_MOVE_PREVAILED", "origin": TicketEvent.Origin.SYSTEM,
                          "summary": "O cartão também tinha sido alterado no Planner. Ficou valendo a mudança feita no portal."})


def process_portal_moves(*, limit=25, graph_client=None):
    from .ticket_locks import TicketGraphBusy, ticket_graph_lock

    if not planner_coexists() or (graph_client is None and not automation_enabled()):
        return 0
    ready = PlannerPortalMove.objects.filter(
        Q(status_pending=True) | Q(priority_pending=True), available_at__lte=timezone.now(),
        ticket__planner_task_id__isnull=False, ticket__is_sensitive=False,
        ticket__archived_at__isnull=True, ticket__planner_deleted_at__isnull=True,
    ).exclude(ticket__planner_task_id="").order_by("available_at", "pk")
    processed = 0
    for pk, ticket_id in list(ready.values_list("pk", "ticket_id")[:max(1, min(int(limit), 100))]):
        try:
            with ticket_graph_lock(ticket_id, timeout=0):
                move = ready.filter(pk=pk).first()
                if move is None:
                    continue
                try:
                    _publish(move, graph_client or configured_client())
                except PlannerError as exc:
                    _failed(move, exc)
                    if exc.status == 429 or exc.code == "AUTH_REQUIRED":
                        break
                processed += 1
        except TicketGraphBusy:
            continue
    return processed


def _failed(move, exc):
    logger.warning("Portal move not published move=%s code=%s", move.pk, exc.code)
    rows = PlannerPortalMove.objects.filter(pk=move.pk)
    if exc.code == "TASK_NOT_FOUND":
        # A leitura normal confirma se o cartão foi excluído e decide o que fazer com o chamado.
        rows.filter(revision=move.revision).update(status_pending=False, priority_pending=False, last_error_code=exc.code)
        Ticket.objects.filter(pk=move.ticket_id).update(next_planner_sync_at=timezone.now())
        return
    # Conflito: o cartão mudou entre a leitura e a gravação. Basta reler.
    delay = 5 if exc.code == "CONFLICT" and move.attempts < 3 else exc.retry_after or min(30 * 2 ** min(move.attempts, 6), 1800)
    rows.update(attempts=F("attempts") + 1, last_error_code=exc.code)
    rows.filter(revision=move.revision).update(available_at=timezone.now() + timedelta(seconds=delay))
    Ticket.objects.filter(pk=move.ticket_id).update(sync_state=Ticket.SyncState.ERROR, sync_error_code=exc.code)
    defer_graph(exc)


def apply_planner_status(ticket, status):
    """O cartão foi movido no Planner: ajusta os dados do portal que só valem no estado anterior."""
    changes = {}
    if status != Ticket.Status.AGUARDANDO_SOLICITANTE:
        changes["waiting_for"] = ""
    if status == Ticket.Status.RESOLVIDO:
        changes |= {"next_action": "", "reopen_requested_at": None, "reopen_request": ""}
    else:
        changes |= {"closed_at": None, "closing_kind": "", "closing_note": "", "reopen_requested_at": None, "reopen_request": ""}
    for name, value in changes.items():
        setattr(ticket, name, value)
    return list(changes)
