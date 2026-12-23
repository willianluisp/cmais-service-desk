"""Copia para o portal os comentários do Planner dos chamados abertos e finalizados.

Só lê o Planner. Sem --aplicar, apenas conta. Pode ser repetido: o que já foi copiado não duplica.
"""

import hashlib

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from apps.planner_integration.client import PlannerError, configured_read_client
from apps.planner_integration.configuration import selected_plan_id
from apps.planner_integration.observations import fetch_messages
from apps.tickets.models import Ticket, TicketComment


def external_id(message):
    return "planner:" + hashlib.sha256(message["id"].encode()).hexdigest()


def copy_ticket(ticket, client, *, apply):
    """Devolve (comentários no Planner, comentários que faltam no portal)."""
    messages = fetch_messages(client, ticket.planner_task_id, ticket.planner_plan_id or selected_plan_id())
    known = set(ticket.comments.exclude(external_id=None).values_list("external_id", flat=True))
    missing = [message for message in messages if external_id(message) not in known]
    if apply:
        with transaction.atomic():
            for message in missing:
                TicketComment.objects.get_or_create(external_id=external_id(message), defaults={
                    "ticket": ticket, "author_name": message["author"], "body": message["content"] or "(sem texto)",
                    "created_at": parse_datetime(message["created_at"]), "updated_at": parse_datetime(message["created_at"])})
    return len(messages), len(missing)


class Command(BaseCommand):
    help = "Copia os comentários do Planner para os chamados do portal (sem --aplicar, só mostra a contagem)."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true", help="Grava os comentários no portal.")
        parser.add_argument("--chamado", help="Copia só o chamado com este número.")

    def handle(self, *args, **options):
        tickets = Ticket.objects.filter(is_sensitive=False, planner_deleted_at__isnull=True).exclude(
            planner_task_id__isnull=True).exclude(planner_task_id="").order_by("created_at")
        if options["chamado"]:
            tickets = tickets.filter(number=options["chamado"])
        try:
            client = configured_read_client()
        except PlannerError as exc:
            raise CommandError(f"Planner indisponível: {exc}") from None
        done = found = missing = 0
        failed = []
        for ticket in tickets:
            try:
                total, new = copy_ticket(ticket, client, apply=options["aplicar"])
            except PlannerError as exc:
                failed.append(f"{ticket.number} ({exc.code})")
                if exc.status == 429 or exc.code == "AUTH_REQUIRED":
                    self.stderr.write("O Planner pediu para esperar ou entrar de novo. Rode o comando outra vez para continuar.")
                    break
                continue
            done, found, missing = done + 1, found + total, missing + new
        self.stdout.write(f"Chamados com cartão: {tickets.count()} | lidos: {done} | comentários no Planner: {found} | "
                          f"{'copiados agora' if options['aplicar'] else 'faltam copiar'}: {missing}")
        if failed:
            raise CommandError("Não foi possível ler: " + ", ".join(failed))
