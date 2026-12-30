"""Edição por versão, com confirmação do Planner antes de atualizar a projeção."""
from http.client import HTTPException

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.accounts.permissions import is_portal_admin
from apps.planner_integration.client import PlannerError, configured_client
from apps.planner_integration.jobs import defer_graph
from apps.planner_integration.models import PlannerRuntime
from apps.planner_integration.services import (
    checklist_changes,
    derive_status,
    planner_projection,
    validate_snapshot,
)
from apps.planner_integration.ticket_locks import (
    assert_ticket_lock,
    ensure_no_uncertain_writes,
    serialized_ticket,
)

from .models import Ticket, TicketEvent
from .permissions import is_ti, visible_tickets
from .portal_mode import planner_active

# Eventos internos que a TI e a administração veem no histórico. O solicitante nunca os recebe.
HISTORY_EVENTS = ("CHECKLIST_UPDATED", "CHECKLIST_CONFLICT", "CHECKLIST_UNCONFIRMED", "CHECKLIST_PLANNER")
CONFLICT = "O checklist ou o chamado mudou. Atualize os dados e confira os itens antes de tentar novamente."


class UnconfirmedWrite(Exception):
    """A edição saiu do portal, mas não há prova de que o Planner a aplicou."""


def _remote_items(details):
    entries = details.get("checklist") if isinstance(details, dict) else None
    if not isinstance(entries, dict) or any(
        not isinstance(item, dict) or not isinstance(item.get("isChecked"), bool)
        or not isinstance(item.get("title"), str) for item in entries.values()
    ):
        raise ValidationError(CONFLICT)
    return planner_projection({}, details)["planner_checklist"]


def _update_remote(ticket, items, actor, changes):
    if ticket.is_sensitive or ticket.planner_deleted_at or not ticket.planner_task_id:
        raise ValidationError("Sem vínculo ativo com o Planner. Confira a sincronização.")
    ensure_no_uncertain_writes(ticket)
    if PlannerRuntime.objects.filter(pk=1, throttle_until__gt=timezone.now()).exists():
        raise ValidationError("O Planner está limitando as consultas. Aguarde antes de tentar novamente.")
    graph = configured_client()
    task_id = ticket.planner_task_id
    task = validate_snapshot(graph.get_task(task_id), ticket)
    if derive_status(task["percentComplete"], task["bucketId"]) in Ticket.PORTAL_STATUS_GROUPS["RESOLVIDO"]:
        raise ValidationError(CONFLICT)
    details = graph.get_task_details(task_id)
    current = _remote_items(details)
    etag = details.get("@odata.etag")
    if not isinstance(etag, str) or not etag or current != ticket.planner_checklist:
        raise ValidationError(CONFLICT)
    patch = {
        item["id"]: {"@odata.type": "microsoft.graph.plannerChecklistItem", "isChecked": item["is_checked"]}
        for item, old in zip(items, current, strict=True) if item != old
    }
    if patch:
        assert_ticket_lock(ticket.pk)
        # Fora da transação de conclusão. Uma queda após o envio deixa a tentativa visível.
        attempt = TicketEvent.objects.create(
            ticket=ticket, actor=actor, event_type="CHECKLIST_UNCONFIRMED", is_internal=True, payload=changes,
            summary="Tentativa de alterar o checklist sem confirmação do Planner.")
        try:
            graph.patch_task_checklist(task_id, checklist=patch, etag=etag)
        except PlannerError as exc:
            if exc.code == "AUTH_REQUIRED" or (400 <= exc.status < 500 and exc.status != 408):
                attempt.delete()
                raise  # recusada: nada mudou no Planner
            raise UnconfirmedWrite from exc
        except (HTTPException, OSError) as exc:
            raise UnconfirmedWrite from exc
        try:
            confirmed = _remote_items(graph.get_task_details(task_id))
        except (PlannerError, ValidationError, HTTPException, OSError) as exc:
            raise UnconfirmedWrite from exc
        if confirmed != items:
            now = {item["id"]: item["is_checked"] for item in confirmed}
            if not all(item["id"] in now for item in current):
                raise UnconfirmedWrite
            if any(now.get(key) != value["isChecked"] for key, value in patch.items()):
                raise UnconfirmedWrite
        return attempt, confirmed != items
    return None, False


def _reconcile_read(ticket, attempt, before, after):
    """Retira da leitura concorrente só os mesmos IDs e sentidos confirmados pelo PATCH."""
    changes = checklist_changes(before, after, include_ids=True)
    remaining = {key: set(changes[key + "_ids"]) for key in ("checked", "unchecked")}
    for event in ticket.events.filter(pk__gt=attempt.pk, event_type="CHECKLIST_PLANNER").order_by("pk"):
        payload = event.payload
        edited = False
        for key, ids in remaining.items():
            for item_id in ids.intersection(payload.get(key + "_ids", [])):
                index = payload[key + "_ids"].index(item_id)
                payload[key + "_ids"].pop(index)
                payload[key].pop(index)
                ids.remove(item_id)
                edited = True
        if edited:
            if payload["checked"] or payload["unchecked"]:
                event.save(update_fields=["payload"])
            else:
                event.delete()
    return remaining["checked"] | remaining["unchecked"]


@serialized_ticket
def update_checklist(*, actor, ticket_id, done, version):
    if not (is_ti(actor) or is_portal_admin(actor)):
        raise PermissionDenied
    visible = visible_tickets(actor, Ticket.objects.all())
    ticket = get_object_or_404(visible, pk=ticket_id)
    if ticket.is_closed or not ticket.planner_checklist or str(ticket.version) != version:
        raise ValidationError(CONFLICT)
    ids = {item.get("id") for item in ticket.planner_checklist if isinstance(item, dict)}
    if not all(ids) or len(ids) != len(ticket.planner_checklist) or not done.issubset(ids):
        raise ValidationError(CONFLICT)
    items = [{**item, "is_checked": item["id"] in done} for item in ticket.planner_checklist]
    changes = checklist_changes(ticket.planner_checklist, items)
    attempt = None
    list_changed = False
    if planner_active():
        try:
            attempt, list_changed = _update_remote(ticket, items, actor, changes)
        except UnconfirmedWrite as exc:
            if isinstance(exc.__cause__, PlannerError):
                defer_graph(exc.__cause__)
                raise exc.__cause__ from None
            raise ValidationError("Gravação não confirmada. Confira o Planner e sincronize o chamado.") from None
        except PlannerError as exc:
            defer_graph(exc)
            raise
    remote_write = attempt is not None
    with transaction.atomic():
        current = get_object_or_404(visible.select_for_update(), pk=ticket_id)
        conflicted = (
            list_changed
            or current.planner_task_id != ticket.planner_task_id
            or current.planner_checklist not in (ticket.planner_checklist, items)
            or (not remote_write and (current.version != ticket.version or current.is_closed))
        )
        if conflicted and not remote_write:
            raise ValidationError(CONFLICT)
        # Projeta só as marcas confirmadas que a sincronização ainda não observou.
        # Preserva itens novos, edições de terceiros e reversões já observadas.
        projected = items
        if attempt is not None:
            projected = current.planner_checklist
            if current.planner_task_id == ticket.planner_task_id:
                pending = _reconcile_read(current, attempt, ticket.planner_checklist, items)
                projected = [
                    {**item, "is_checked": item["id"] in done} if item["id"] in pending else item
                    for item in current.planner_checklist
                ]
        if projected != current.planner_checklist:
            current.planner_checklist = projected
            current.planner_checklist_total = len(projected)
            current.planner_checklist_completed = sum(item["is_checked"] for item in projected)
            current.version += 1
            current.updated_at = timezone.now()
            current.save(update_fields=["planner_checklist", "planner_checklist_total",
                                        "planner_checklist_completed", "version", "updated_at"])
        if remote_write or items != ticket.planner_checklist:
            entry = {
                "actor": actor, "event_type": "CHECKLIST_CONFLICT" if conflicted else "CHECKLIST_UPDATED",
                "origin": TicketEvent.Origin.PORTAL,
                "summary": "Checklist alterado no Planner. Confira a sincronização." if conflicted
                else "Checklist da TI atualizado.",
            }
            if attempt is not None:
                if conflicted and current.planner_task_id == ticket.planner_task_id:
                    entry["payload"] = {
                        **checklist_changes(ticket.planner_checklist, items, include_ids=True),
                        "task_id": ticket.planner_task_id,
                    }
                TicketEvent.objects.filter(pk=attempt.pk).update(**entry, detected_at=timezone.now())
            else:
                TicketEvent.objects.create(ticket=current, is_internal=True, payload=changes, **entry)
    if conflicted:
        raise ValidationError("O Planner confirmou a edição, mas o chamado mudou. Sincronize e confira a lista atual.")
