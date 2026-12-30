"""Responsive detail layout on a disposable server; external requests blocked."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(os.environ.get("RUN_TICKET_STATUS_BROWSER") != "1", reason="Opt-in isolated Edge UI test")
@pytest.mark.django_db(transaction=True)
def test_ticket_status_browser(live_server, client, django_user_model):
    from apps.tickets.models import Category, Ticket

    owner = django_user_model.objects.create_user("ticket-status-browser")
    ticket = Ticket.objects.create(
        number="SD-STATUS-UI", title="Solicitação fictícia", description="Banco descartável pytest.",
        requester=owner, category=Category.objects.create(name="Teste"),
        planner_task_id="task", planner_plan_id="plan",
        planner_assignee_ids=["11111111-1111-4111-8111-111111111111"],
        planner_assignee_names=["Ana Contadora"],
        status=Ticket.Status.AGUARDANDO_SOLICITANTE, planner_percent_complete=40,
    )
    # Um chamado em cada status para conferir cores e contadores na listagem e no início.
    for number, status in (("SD-UI-ABERTO", "ABERTO"), ("SD-UI-ANDAMENTO", "EM_ATENDIMENTO"),
                           ("SD-UI-FINALIZADA", "RESOLVIDO")):
        Ticket.objects.create(number=number, title=f"Solicitação fictícia {status.lower()}",
                              description="Banco descartável pytest.", requester=owner,
                              category=ticket.category, status=status)
    _run_browser(live_server, client, owner, ticket)


@pytest.mark.skipif(os.environ.get("RUN_TICKET_STATUS_BROWSER") != "1", reason="Opt-in isolated Edge UI test")
@pytest.mark.django_db(transaction=True)
def test_board_browser(live_server, client, django_user_model, settings):
    from django.contrib.auth.models import Group

    from apps.sectors.models import Company, Sector
    from apps.tickets.services import create_ticket

    settings.PORTAL_BOARD_ENABLED = True
    settings.PORTAL_BOARD_WITH_PLANNER = False
    owner = django_user_model.objects.create_user("board-browser")
    owner.groups.add(Group.objects.get_or_create(name="TECNICO_TI")[0])
    companies = [Company.objects.create(name=name) for name in ("Empresa A", "Empresa B")]
    sectors = [Sector.objects.create(name=name) for name in ("Financeiro", "Comercial")]
    for index in range(12):
        ticket = create_ticket(actor=owner, company=companies[index % 2], sector=sectors[index % 2],
                               title=f"Suporte {index}", description="Fictício", priority="NORMAL")
    ticket.planner_checklist = [{"id": "abc", "title": "Tarefa de teste", "is_checked": False}]
    ticket.planner_checklist_total = 1
    ticket.save()
    _run_browser(live_server, client, owner, ticket, board=True)
    ticket.refresh_from_db()
    assert ticket.planner_checklist_completed == 1


def _run_browser(live_server, client, owner, ticket, *, board=False):
    client.force_login(owner)
    root = Path(__file__).resolve().parents[1]
    environment = {
        **os.environ, "STATUS_UI_BOARD": "1" if board else "", "STATUS_UI_URL": live_server.url,
        "STATUS_UI_COOKIE_NAME": "sessionid", "STATUS_UI_TICKET": str(ticket.pk),
        "STATUS_UI_SESSION": client.cookies["sessionid"].value,
    }
    result = subprocess.run(
        [shutil.which("node"), str(root / "scripts/validate-ticket-status-ui.mjs")],
        cwd=root, env=environment, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
