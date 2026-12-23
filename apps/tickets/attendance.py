"""Atendimento dos chamados no portal: triagem, responsável, espera, fechamento e reabertura.

Cada ação trava o chamado, confere quem pede e o estado atual, grava a mudança com um evento no
histórico e enfileira os avisos, tudo na mesma transação.
"""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from .models import Ticket, TicketComment, TicketEvent
from .permissions import TI_GROUPS, can_attend, is_ti, visible_tickets
from .portal_mode import planner_coexists, portal_board_enabled
from .uploads import private_storage, save_attachment

Status = Ticket.Status
Kind = Ticket.ClosingKind


def display_name(user):
    return user.get_full_name() or user.get_username()


def follows(user, ticket):
    """Solicitante e quem abriu em nome dele acompanham o chamado."""
    return user.pk in {ticket.requester_id, ticket.opened_by_id}


def can_write(user, ticket):
    """Escrever e anexar: quem acompanha, a TI e, no chamado restrito, os grupos com acesso."""
    return portal_board_enabled() and not ticket.is_closed and (
        follows(user, ticket) or is_ti(user) or ticket.is_sensitive)


def assignable_users(ticket):
    """Pessoas ativas da TI; no chamado restrito, só as que já têm acesso a ele."""
    users = get_user_model().objects.filter(is_active=True, groups__name__in=TI_GROUPS)
    if ticket.is_sensitive:
        users = users.filter(Q(groups__in=ticket.restricted_groups.all()) | Q(groups__in=ticket.approver_groups.all()))
    return get_user_model().objects.filter(pk__in=users.values("pk")).order_by("first_name", "last_name", "username")


def available_actions(user, ticket):
    """Ações que a pessoa pode fazer agora. É a mesma regra aplicada no envio."""
    actions = set()
    if not portal_board_enabled():
        return actions
    if can_write(user, ticket):
        actions.add("message")
    if ticket.is_closed and follows(user, ticket) and not ticket.reopen_requested_at:
        actions.add("request_reopen")
    if not can_attend(user):
        return actions
    if ticket.is_closed:
        if ticket.reopen_requested_at:
            actions |= {"reopen", "refuse_reopen"}
        return actions
    if ticket.status == Status.ABERTO:
        return actions | {"triage", "dismiss"}
    actions.add("transfer")
    # Com o Planner em uso, o cartão pode ter andado por lá, sem responsável no portal.
    if ticket.assignee_id == user.pk or (planner_coexists() and not ticket.assignee_id):
        actions |= {"plan", "close"}
        actions.add("resume" if ticket.status == Status.AGUARDANDO_SOLICITANTE else "wait")
    return actions


def _locked(actor, ticket_id, action, version=None):
    if not portal_board_enabled():
        raise Http404
    ticket = Ticket.objects.select_for_update().filter(pk=ticket_id).first()
    if ticket is None or not visible_tickets(actor, Ticket.objects.filter(pk=ticket_id)).exists():
        raise Http404
    # A versão vem antes: explica por que a ação sumiu quando outra pessoa agiu primeiro.
    if version is not None and version != ticket.version:
        raise ValidationError("Outra pessoa alterou este chamado enquanto você preenchia. Confira a situação atual e tente de novo.")
    if action not in available_actions(actor, ticket):
        raise PermissionDenied
    return ticket


def _text(value, label, limit):
    value = (value or "").strip()
    if not value:
        raise ValidationError(f"Informe {label}.")
    if len(value) > limit:
        raise ValidationError(f"Use até {limit} caracteres em {label}.")
    return value


def _assignee(ticket, user):
    chosen = assignable_users(ticket).filter(pk=getattr(user, "pk", None)).first()
    if chosen is None:
        raise ValidationError("Escolha um responsável ativo da TI com acesso a este chamado.")
    return chosen


def _save(ticket, **changes):
    from apps.planner_integration.portal_moves import request_move

    moved = {name: name in changes and changes[name] != getattr(ticket, name) for name in ("status", "priority")}
    for name, value in changes.items():
        setattr(ticket, name, value)
    ticket.updated_at = timezone.now()
    ticket.version += 1
    ticket.save(update_fields=[*changes, "updated_at", "version"])
    request_move(ticket, **moved)


def _record(ticket, actor, event_type, summary, **payload):
    from apps.notifications.attendance import notify

    event = TicketEvent.objects.create(ticket=ticket, actor=actor, event_type=event_type, summary=summary,
                                       payload={"status": ticket.status, **payload})
    notify(event)
    return event


@transaction.atomic
def triage(*, actor, ticket_id, priority, assignee, next_action, version=None):
    ticket = _locked(actor, ticket_id, "triage", version)
    next_action = _text(next_action, "a próxima ação", 255)
    assignee = _assignee(ticket, assignee)
    if priority not in Ticket.Priority.values:
        raise ValidationError("Selecione a prioridade.")
    previous = ticket.priority
    _save(ticket, status=Status.EM_ATENDIMENTO, priority=priority, assignee=assignee, next_action=next_action,
          triaged_by=actor, triaged_at=timezone.now())
    label = ticket.get_priority_display()
    changed = "" if previous == priority else f" (era {Ticket.Priority(previous).label})"
    _record(ticket, actor, "TRIAGED",
            f"Triagem feita. Prioridade: {label}{changed}. Responsável: {display_name(assignee)}. Próxima ação: {next_action}",
            previous_priority=previous, priority=priority, assignee_id=assignee.pk, next_action=next_action)
    return ticket


@transaction.atomic
def transfer(*, actor, ticket_id, assignee, reason, next_action, version=None):
    ticket = _locked(actor, ticket_id, "transfer", version)
    reason = _text(reason, "o motivo da troca", 500)
    next_action = _text(next_action, "a próxima ação", 255)
    assignee = _assignee(ticket, assignee)
    previous = ticket.assignee
    if previous and previous.pk == assignee.pk:
        raise ValidationError("Esta pessoa já é a responsável. Escolha outra.")
    _save(ticket, assignee=assignee, next_action=next_action)
    origin = display_name(previous) if previous else "sem responsável"
    absent = " (troca feita na ausência do responsável)" if previous and previous.pk != actor.pk else ""
    _record(ticket, actor, "TRANSFERRED",
            f"Responsável: {origin} → {display_name(assignee)}{absent}. Motivo: {reason} Próxima ação: {next_action}",
            previous_assignee_id=previous.pk if previous else None, assignee_id=assignee.pk,
            reason=reason, next_action=next_action)
    return ticket


@transaction.atomic
def plan(*, actor, ticket_id, priority, next_action, version=None):
    ticket = _locked(actor, ticket_id, "plan", version)
    next_action = _text(next_action, "a próxima ação", 255)
    if priority not in Ticket.Priority.values:
        raise ValidationError("Selecione a prioridade.")
    previous = ticket.priority
    if previous == priority and ticket.next_action == next_action:
        raise ValidationError("Nada mudou. Altere a próxima ação ou a prioridade.")
    _save(ticket, priority=priority, next_action=next_action)
    changed = "" if previous == priority else f"Prioridade: {Ticket.Priority(previous).label} → {ticket.get_priority_display()}. "
    _record(ticket, actor, "PLANNED", f"{changed}Próxima ação: {next_action}",
            previous_priority=previous, priority=priority, next_action=next_action)
    return ticket


@transaction.atomic
def wait(*, actor, ticket_id, waiting_for, version=None):
    ticket = _locked(actor, ticket_id, "wait", version)
    waiting_for = _text(waiting_for, "de quem ou do que se espera", 255)
    _save(ticket, status=Status.AGUARDANDO_SOLICITANTE, waiting_for=waiting_for)
    _record(ticket, actor, "WAITING", f"Aguardando: {waiting_for}", waiting_for=waiting_for)
    return ticket


@transaction.atomic
def resume(*, actor, ticket_id, next_action, version=None):
    ticket = _locked(actor, ticket_id, "resume", version)
    next_action = _text(next_action, "a próxima ação", 255)
    _save(ticket, status=Status.EM_ATENDIMENTO, waiting_for="", next_action=next_action)
    _record(ticket, actor, "RESUMED", f"Atendimento retomado. Próxima ação: {next_action}", next_action=next_action)
    return ticket


def _close(ticket, actor, kind, note):
    now = timezone.now()
    _save(ticket, status=Status.FECHADO, closing_kind=kind, closing_note=note, closed_at=now,
          resolved_at=now if kind == Kind.SOLUCAO else None, next_action="", waiting_for="",
          reopen_requested_at=None, reopen_request="")
    title = "Fechado com solução" if kind == Kind.SOLUCAO else f"Fechado sem solução ({Kind(kind).label.lower()})"
    _record(ticket, actor, "CLOSED", f"{title}: {note}", closing_kind=kind)
    return ticket


@transaction.atomic
def close(*, actor, ticket_id, kind, note, version=None):
    ticket = _locked(actor, ticket_id, "close", version)
    if kind not in Kind.values:
        raise ValidationError("Selecione como o chamado termina.")
    return _close(ticket, actor, kind, _text(note, "a solução" if kind == Kind.SOLUCAO else "o motivo", 5000))


@transaction.atomic
def dismiss(*, actor, ticket_id, kind, note, version=None):
    """Fecha antes da triagem: só duplicado, cancelado ou engano."""
    ticket = _locked(actor, ticket_id, "dismiss", version)
    if kind not in Kind.values or kind == Kind.SOLUCAO:
        raise ValidationError("Antes da triagem, só é possível fechar chamado duplicado, cancelado ou aberto por engano.")
    return _close(ticket, actor, kind, _text(note, "o motivo", 5000))


@transaction.atomic
def request_reopen(*, actor, ticket_id, reason, version=None):
    ticket = _locked(actor, ticket_id, "request_reopen", version)
    reason = _text(reason, "o que voltou a acontecer", 2000)
    _save(ticket, reopen_requested_at=timezone.now(), reopen_request=reason)
    _record(ticket, actor, "REOPEN_REQUESTED", f"Pedido de reabertura: {reason}")
    return ticket


@transaction.atomic
def reopen(*, actor, ticket_id, assignee, next_action, version=None):
    ticket = _locked(actor, ticket_id, "reopen", version)
    next_action = _text(next_action, "a próxima ação", 255)
    assignee = _assignee(ticket, assignee)
    # A solução anterior continua no histórico (evento CLOSED).
    _save(ticket, status=Status.EM_ATENDIMENTO, assignee=assignee, next_action=next_action, closed_at=None,
          resolved_at=None, closing_kind="", closing_note="", reopen_requested_at=None, reopen_request="")
    _record(ticket, actor, "REOPENED",
            f"Chamado reaberto. Responsável: {display_name(assignee)}. Próxima ação: {next_action}",
            assignee_id=assignee.pk, next_action=next_action)
    return ticket


@transaction.atomic
def refuse_reopen(*, actor, ticket_id, reason, version=None):
    ticket = _locked(actor, ticket_id, "refuse_reopen", version)
    reason = _text(reason, "o motivo da recusa", 2000)
    _save(ticket, reopen_requested_at=None, reopen_request="")
    _record(ticket, actor, "REOPEN_REFUSED", f"Reabertura recusada: {reason}")
    return ticket


def message(*, actor, ticket_id, body="", upload=None):
    """Anotação da TI ou resposta do solicitante, com um anexo opcional. Todos que veem o chamado leem."""
    saved_key = None
    try:
        with transaction.atomic():
            ticket = _locked(actor, ticket_id, "message")
            body = (body or "").strip()
            if not body and not upload:
                raise ValidationError("Escreva uma mensagem ou escolha um arquivo.")
            if len(body) > 5000:
                raise ValidationError("Use até 5000 caracteres na mensagem.")
            comment = None
            if body:
                from apps.notifications.attendance import notify_message

                comment = TicketComment.objects.create(ticket=ticket, author=actor, body=body)
                notify_message(comment)
            if upload:
                attachment = save_attachment(ticket=ticket, actor=actor, upload=upload)
                saved_key = attachment.storage_key
                _record(ticket, actor, "ATTACHMENT_ADDED", f"Anexo incluído: {attachment.original_name}",
                        attachment_id=str(attachment.pk))
            # Sem mudar a versão: uma mensagem não invalida o formulário que a TI está preenchendo.
            Ticket.objects.filter(pk=ticket.pk).update(updated_at=timezone.now())
            return comment
    except Exception:
        if saved_key:
            private_storage().delete(saved_key)
        raise


@transaction.atomic
def update_checklist(*, actor, ticket_id, done):
    """Checklist interno do formulário, visível só para a TI."""
    if not can_attend(actor):
        raise PermissionDenied
    if planner_coexists():  # enquanto o Planner está em uso, o checklist é marcado no cartão
        raise PermissionDenied
    ticket = _locked(actor, ticket_id, "message")
    items = [{**item, "is_checked": str(index) in done} for index, item in enumerate(ticket.planner_checklist)]
    Ticket.objects.filter(pk=ticket.pk).update(planner_checklist=items, planner_checklist_total=len(items),
        planner_checklist_completed=sum(item["is_checked"] for item in items))


ACTIONS = {"triage": triage, "transfer": transfer, "plan": plan, "wait": wait, "resume": resume, "close": close,
           "dismiss": dismiss, "request_reopen": request_reopen, "reopen": reopen, "refuse_reopen": refuse_reopen,
           "message": message}
