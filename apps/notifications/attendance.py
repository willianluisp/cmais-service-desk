"""Avisos por e-mail das ações feitas no portal (PORTAL_BOARD_ENABLED).

O solicitante recebe as mudanças que importam para ele; a TI recebe chamado novo, pedido de
reabertura, atribuição e resposta do solicitante. O texto das mensagens, da solução e dos motivos
não vai no e-mail: fica só no portal.
"""

import hashlib
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import NotificationOutbox

TI_TEMPLATE = "ticket-ti-v1"
MESSAGE_TEMPLATE = "ticket-message-v1"
ESPERA_MENSAGENS = timedelta(minutes=5)

SOLICITANTE = {
    "TRIAGED": ("Em andamento", "Seu chamado está em andamento",
                "A equipe de TI analisou o pedido e começou o atendimento. Você pode acompanhar tudo pelo portal."),
    "WAITING": ("Aguardando", "Seu chamado está aguardando uma atualização",
                "Veja no portal de quem ou do que o atendimento depende para continuar."),
    "CLOSED": ("Fechado", "Seu chamado foi fechado",
               "A solução ou o motivo está no portal. Se o problema voltar, peça a reabertura no próprio chamado."),
    "REOPENED": ("Reaberto", "Seu chamado foi reaberto",
                 "A equipe de TI aceitou o pedido e voltou ao atendimento, com o mesmo número e histórico."),
    "REOPEN_REFUSED": ("Reabertura recusada", "Seu chamado continua fechado",
                       "A equipe de TI respondeu ao seu pedido de reabertura. O motivo está no portal."),
}
MENSAGEM_DA_TI = ("Nova mensagem", "Há uma nova mensagem no seu chamado",
                  "A equipe de TI escreveu no seu chamado. Abra o portal para ler e responder.")
TODA_A_TI = {
    "CREATED": ("Chamado novo", "Chamado novo aguardando triagem",
                "Quem vir primeiro faz a triagem no portal: confirma a prioridade e indica o responsável."),
    "REOPEN_REQUESTED": ("Pedido de reabertura", "Há um pedido de reabertura",
                         "O solicitante informou que o problema voltou. Aceite ou recuse o pedido no portal."),
}
ATRIBUIDO = ("Você é o responsável", "Um chamado foi atribuído a você",
             "Veja no portal a próxima ação e o histórico do atendimento.")
RESPOSTA = ("Resposta do solicitante", "O solicitante escreveu no chamado",
            "Abra o portal para ler a mensagem e responder.")


def _equipe():
    """Lista configurada para a TI mais o e-mail de cadastro de cada pessoa ativa da equipe."""
    from apps.tickets.permissions import TI_GROUPS

    from .recipients import _valido, destinatarios_ti

    emails = get_user_model().objects.filter(is_active=True, groups__name__in=TI_GROUPS).values_list("email", flat=True)
    return set(destinatarios_ti()) | {email for email in map(_valido, emails) if email}


def _email_do_portal(usuario):
    from .recipients import _valido

    return _valido(usuario.email or "")


def _montar(ticket, textos, quando, usuario):
    from apps.tickets.models import Ticket

    from .email_layout import montar
    from .recipients import marca

    return montar(ticket, Ticket.portal_status_for(ticket.status) or "ABERTO", quando, textos=textos, marca=marca(usuario))


def _avisar_ti(ticket, textos, destinatarios, chave, quando, *, event=None, disponivel=None):
    if not destinatarios:
        return
    from apps.tickets.models import Ticket

    from .email_layout import montar

    etapa = Ticket.portal_status_for(ticket.status) or "ABERTO"
    assunto, texto, html = montar(ticket, etapa, quando, textos=textos)
    for email in sorted(destinatarios):
        NotificationOutbox.objects.get_or_create(
            idempotency_key=hashlib.sha256(f"{chave}:{email}:{TI_TEMPLATE}".encode()).hexdigest(),
            defaults={"event": event, "ticket": ticket, "recipient": email, "template_key": TI_TEMPLATE, "subject": assunto,
                      "body_text": texto, "body_html": html, "available_at": disponivel or timezone.now()})


def notify(event):
    """Chamar dentro da transação da ação. Chamado restrito não gera e-mail."""
    ticket, tipo = event.ticket, event.event_type
    if ticket.is_sensitive:
        return
    from .services import _enqueue_for_requester

    autor = {_email_do_portal(event.actor)} if event.actor_id else set()
    if tipo in SOLICITANTE:
        assunto, texto, html = _montar(ticket, SOLICITANTE[tipo], event.detected_at, ticket.requester)
        _enqueue_for_requester(ticket, f"{event.pk}:{{recipient}}:email:ticket-event-v2", assunto, texto, html, event=event)
    if tipo in TODA_A_TI:
        _avisar_ti(ticket, TODA_A_TI[tipo], _equipe() - autor, str(event.pk), event.detected_at, event=event)
    if tipo in {"TRIAGED", "TRANSFERRED", "REOPENED"} and ticket.assignee_id and ticket.assignee_id != event.actor_id:
        _avisar_ti(ticket, ATRIBUIDO, {_email_do_portal(ticket.assignee)} - {""}, str(event.pk), event.detected_at, event=event)


def notify_message(comment):
    """Mensagens em sequência viram um aviso só, enviado minutos depois da primeira."""
    ticket = comment.ticket
    if ticket.is_sensitive:
        return
    from .services import _enqueue_for_requester

    chave, disponivel = f"mensagem:{comment.pk}", timezone.now() + ESPERA_MENSAGENS
    pendentes = NotificationOutbox.objects.filter(ticket=ticket, state=NotificationOutbox.State.PENDING,
                                                  available_at__gt=timezone.now())
    from apps.tickets.permissions import is_ti

    if comment.author_id != ticket.requester_id and is_ti(comment.author):
        if pendentes.filter(template_key=MESSAGE_TEMPLATE).exists():
            return
        assunto, texto, html = _montar(ticket, MENSAGEM_DA_TI, comment.created_at, ticket.requester)
        linhas = _enqueue_for_requester(ticket, chave + ":{recipient}", assunto, texto, html, template_key=MESSAGE_TEMPLATE)
        NotificationOutbox.objects.filter(pk__in=[linha.pk for linha in linhas]).update(available_at=disponivel)
        return
    if pendentes.filter(template_key=TI_TEMPLATE, subject__contains=RESPOSTA[0]).exists():
        return
    destino = {_email_do_portal(ticket.assignee)} - {""} if ticket.assignee_id else set()
    _avisar_ti(ticket, RESPOSTA, (destino or _equipe()) - {_email_do_portal(comment.author)}, chave, comment.created_at,
               disponivel=disponivel)
