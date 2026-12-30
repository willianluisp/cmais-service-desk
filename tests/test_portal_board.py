"""Atendimento no portal (PORTAL_BOARD_ENABLED): caso fictício da impressora e regras do fluxo validado."""

import re
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.http import Http404
from django.urls import reverse

from apps.custom_forms.models import FormDefinition
from apps.custom_forms.presets import get_cmais_presets
from apps.notifications.models import NotificationOutbox
from apps.notifications.services import process_pending
from apps.planner_integration.configuration import automation_enabled
from apps.planner_integration.models import PlannerTaskProvisioning
from apps.tickets import attendance
from apps.tickets.models import Attachment, Ticket, TicketComment
from apps.tickets.permissions import visible_tickets
from apps.tickets.services import create_ticket

pytestmark = pytest.mark.django_db
PNG = b"\x89PNG\r\n\x1a\nficticio"


@pytest.fixture(autouse=True)
def private_files(settings, tmp_path):
    settings.PRIVATE_ATTACHMENT_ROOT = tmp_path


@pytest.fixture
def board(settings):
    settings.PORTAL_BOARD_ENABLED = True
    settings.PORTAL_BOARD_WITH_PLANNER = False


def person(login, name, group=None, **extra):
    user = get_user_model().objects.create_user(login, f"{login}@example.test", "x", first_name=name, last_name="Teste", **extra)
    if group:
        user.groups.add(Group.objects.get_or_create(name=group)[0])
    return user


@pytest.fixture
def people(db):
    return {"ana": person("ana", "Ana"), "outra": person("outra", "Olga"),
            "bruno": person("bruno", "Bruno", "TECNICO_TI"), "carla": person("carla", "Carla", "TECNICO_TI"),
            "diana": person("diana", "Diana", "SUPERVISOR_TI")}


@pytest.fixture
def ticket(board, people):
    return create_ticket(actor=people["ana"], title="Impressora não aparece", description="Sumiu da lista.", priority="NORMAL")


def triaged(ticket, people, owner="bruno"):
    return attendance.triage(actor=people["bruno"], ticket_id=ticket.pk, priority="ALTA", assignee=people[owner],
                             next_action="Conferir o cabo de rede.")


def printer_form(**kwargs):
    preset = next(item for item in get_cmais_presets() if item["provision_key"] == "printers")
    snapshot = {"title": preset["title"], "description": "", "icon": "equipment", "display_order": 0, "version": 1,
                "fields": preset["fields"], "is_sensitive": False, "default_priority": "NORMAL"}
    definition = FormDefinition.objects.create(title=preset["title"], fields=preset["fields"], status="PUBLISHED",
                                               published_version=1, published_snapshot=snapshot, **kwargs)
    return definition, {field["label"]: f"cf_{field['id']}" for field in preset["fields"]}


def post(client, user, ticket, action, **data):
    client.force_login(user)
    ticket.refresh_from_db()
    return client.post(reverse("tickets:act", args=[ticket.pk, action]), {"version": ticket.version, **data})


def test_fictional_printer_case_from_opening_to_reopening(client, board, people, intake_data):
    """Critério de aceite: quem não atendeu acha número, anexo, histórico e próxima ação no portal."""
    definition, names = printer_form()
    base = {key: intake_data[key] for key in ("company", "sector")}
    payload = {**base, "form_version": 1, "subject": "Impressora do financeiro não aparece", "service_location": "Sala 12",
               "impact": "SETOR", names["Impressora ou equipamento"]: "Sumiu da lista hoje cedo.", names["Tipo de problema"]: "Impressora desconectada",
               names["Descrição"]: "Sumiu da lista hoje cedo."}
    client.force_login(people["ana"])
    url = reverse("custom_forms:request", args=[definition.pk])
    for missing in ("service_location", "impact", names["Descrição"]):
        assert client.post(url, {**payload, missing: ""}).status_code == 200
    assert not Ticket.objects.exists()
    response = client.post(url, {**payload, names["Foto ou captura do erro"]: SimpleUploadedFile("erro.png", PNG, "image/png")})
    ticket = Ticket.objects.get()
    assert response.status_code == 302
    assert (ticket.title, ticket.description, ticket.impact) == (
        "Impressoras e Scanners — Impressora desconectada", "Sumiu da lista hoje cedo.", "SETOR")
    assert ticket.intake_context.service_location == "Sala 12"
    assert ticket.opened_by == ticket.requester == people["ana"]
    assert not PlannerTaskProvisioning.objects.exists()

    assert post(client, people["bruno"], ticket, "triage", priority="ALTA", assignee=people["bruno"].pk,
                next_action="Reinstalar a fila.").status_code == 302
    assert post(client, people["bruno"], ticket, "transfer", assignee=people["carla"].pk, reason="Fim do turno.",
                next_action="Trocar o cabo de rede.").status_code == 302

    # Diana não participou do atendimento.
    client.force_login(people["diana"])
    cards = client.get(reverse("tickets:board")).content.decode()
    assert ticket.number in cards
    assert f"Empresa: </span>{ticket.company_name_snapshot}<" in cards
    assert f"Setor: </span>{ticket.intake_context.sector_name_snapshot}<" in cards
    assert ticket.number in client.get(reverse("tickets:list"), {"q": ticket.number}).content.decode()
    page = client.get(reverse("tickets:detail", args=[ticket.pk])).content.decode()
    for text in (ticket.number, "erro.png", "Trocar o cabo de rede.", "Bruno Teste → Carla Teste", "Fim do turno."):
        assert text in page
    # Só a pergunta que virou descrição some da lista; outra resposta igual continua visível.
    assert page.count("<dt>Impressora ou equipamento</dt>") == 1 and "<dt>Descrição</dt>" not in page
    attachment = Attachment.objects.get()
    download = client.get(reverse("tickets:attachment", args=[ticket.pk, attachment.pk]))
    assert download.status_code == 200 and b"".join(download.streaming_content) == PNG

    assert post(client, people["carla"], ticket, "close", kind="SOLUCAO", note="").status_code == 400
    assert post(client, people["carla"], ticket, "close", kind="SOLUCAO", note="Cabo trocado.").status_code == 302
    ticket.refresh_from_db()
    assert (ticket.status, ticket.portal_status_label, ticket.closing_note) == ("FECHADO", "Fechado", "Cabo trocado.")

    number = ticket.number
    assert post(client, people["ana"], ticket, "request_reopen", reason="Sumiu de novo.").status_code == 302
    assert "Pediu reabertura" in client_get(client, people["diana"], "tickets:board")
    assert post(client, people["diana"], ticket, "reopen", assignee=people["carla"].pk, next_action="Trocar a porta.").status_code == 302
    ticket.refresh_from_db()
    assert (ticket.number, ticket.status, ticket.reopen_requested_at) == (number, "EM_ATENDIMENTO", None)
    history = [event.event_type for event in ticket.events.all()]
    assert history == ["CREATED", "TRIAGED", "TRANSFERRED", "CLOSED", "REOPEN_REQUESTED", "REOPENED"]
    assert "Cabo trocado." in client_get(client, people["ana"], "tickets:detail", ticket.pk)


def client_get(client, user, name, *args):
    client.force_login(user)
    return client.get(reverse(name, args=args)).content.decode()


def test_board_off_keeps_current_behaviour(client, people):
    ticket = create_ticket(actor=people["ana"], title="Atual", description="Dados", priority="NORMAL")
    assert PlannerTaskProvisioning.objects.filter(ticket=ticket).exists()
    assert ticket.opened_by is None
    assert not visible_tickets(people["bruno"], Ticket.objects.all()).exists()
    client.force_login(people["bruno"])
    assert client.get(reverse("tickets:board")).status_code == 404
    assert client.post(reverse("tickets:act", args=[ticket.pk, "message"]), {"body": "x"}).status_code == 404
    client.force_login(people["ana"])
    page = client.get(reverse("tickets:detail", args=[ticket.pk])).content.decode()
    assert "Atualizar status" in page and "Conversa" not in page
    assert "Quadro da TI" not in page
    with pytest.raises(Http404):
        attendance.triage(actor=people["bruno"], ticket_id=ticket.pk, priority="ALTA", assignee=people["bruno"], next_action="x")


def test_board_on_stops_planner(client, settings, ticket, people):
    settings.MICROSOFT_GRAPH_APPROVED = settings.PLANNER_ENABLED = settings.PLANNER_SYNC_ENABLED = True
    assert not automation_enabled() and not automation_enabled(synchronize=True)
    assert ticket.sync_state == "DISABLED"
    client.force_login(people["ana"])
    assert client.post(reverse("planner:sync", args=[ticket.pk])).status_code == 404
    assert "Atualizar status" not in client.get(reverse("tickets:detail", args=[ticket.pk])).content.decode()


def test_visibility_follows_role_and_restriction(client, ticket, people):
    assert client_status(client, people["outra"], ticket) == 404
    for name in ("ana", "bruno", "carla", "diana"):
        assert client_status(client, people[name], ticket) == 200
    client.force_login(people["ana"])
    assert client.get(reverse("tickets:board")).status_code == 403
    Ticket.objects.filter(pk=ticket.pk).update(is_sensitive=True)
    group = Group.objects.create(name="RESTRITO_FICTICIO")
    ticket.restricted_groups.add(group)
    assert client_status(client, people["bruno"], ticket) == 404
    people["carla"].groups.add(group)
    ticket.refresh_from_db()
    assert client_status(client, people["carla"], ticket) == 200
    assert list(attendance.assignable_users(ticket)) == [people["carla"]]


def client_status(client, user, ticket):
    client.force_login(user)
    return client.get(reverse("tickets:detail", args=[ticket.pk])).status_code


def test_superuser_outside_ti_reads_but_does_not_attend(client, ticket):
    root = person("root", "Raiz", is_superuser=True)
    assert client_status(client, root, ticket) == 200
    assert attendance.available_actions(root, ticket) == set()


def test_requester_cannot_run_ti_actions(client, ticket, people):
    for action, data in {"triage": {"priority": "ALTA", "assignee": people["bruno"].pk, "next_action": "x"},
                         "dismiss": {"kind": "CANCELADO", "note": "x"}}.items():
        assert post(client, people["ana"], ticket, action, **data).status_code == 403
    assert post(client, people["outra"], ticket, "message", body="oi").status_code == 404
    ticket.refresh_from_db()
    assert ticket.status == "ABERTO"


def test_only_responsible_changes_state_and_anyone_in_ti_transfers(ticket, people):
    triaged(ticket, people)
    with pytest.raises(PermissionDenied):
        attendance.close(actor=people["carla"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")
    with pytest.raises(PermissionDenied):
        attendance.wait(actor=people["carla"], ticket_id=ticket.pk, waiting_for="Fornecedor")
    for data in ({"reason": "", "next_action": "x"}, {"reason": "x", "next_action": " "}):
        with pytest.raises(ValidationError):
            attendance.transfer(actor=people["carla"], ticket_id=ticket.pk, assignee=people["carla"], **data)
    with pytest.raises(ValidationError):
        attendance.transfer(actor=people["carla"], ticket_id=ticket.pk, assignee=people["ana"], reason="x", next_action="x")
    attendance.transfer(actor=people["carla"], ticket_id=ticket.pk, assignee=people["carla"], reason="Férias.", next_action="Testar.")
    event = ticket.events.last()
    assert event.actor == people["carla"] and "na ausência do responsável" in event.summary
    attendance.close(actor=people["carla"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")


def test_waiting_says_what_is_expected_and_resumes(ticket, people):
    triaged(ticket, people)
    with pytest.raises(ValidationError):
        attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="  ")
    attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="Retorno do fornecedor")
    ticket.refresh_from_db()
    assert (ticket.portal_status_label, ticket.waiting_for) == ("Aguardando", "Retorno do fornecedor")
    attendance.resume(actor=people["bruno"], ticket_id=ticket.pk, next_action="Instalar a peça.")
    ticket.refresh_from_db()
    assert (ticket.status, ticket.waiting_for, ticket.next_action) == ("EM_ATENDIMENTO", "", "Instalar a peça.")


def test_untriaged_ticket_closes_only_with_reason(ticket, people):
    with pytest.raises(ValidationError):
        attendance.dismiss(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")
    with pytest.raises(ValidationError):
        attendance.dismiss(actor=people["bruno"], ticket_id=ticket.pk, kind="DUPLICADO", note="")
    attendance.dismiss(actor=people["bruno"], ticket_id=ticket.pk, kind="DUPLICADO", note="Mesmo caso do outro chamado.")
    ticket.refresh_from_db()
    assert ticket.is_closed and ticket.resolved_at is None and "duplicado" in ticket.events.last().summary


def test_second_triage_is_refused_with_explanation(client, ticket, people):
    version = ticket.version
    triaged(ticket, people)
    client.force_login(people["carla"])
    response = client.post(reverse("tickets:act", args=[ticket.pk, "triage"]), {"version": version, "priority": "BAIXA",
                           "assignee": people["carla"].pk, "next_action": "Outra"}, follow=True)
    assert "Outra pessoa alterou este chamado" in response.content.decode()
    ticket.refresh_from_db()
    assert (ticket.assignee, ticket.priority, ticket.triaged_by) == (people["bruno"], "ALTA", people["bruno"])


def test_stale_form_can_be_resent_after_reviewing(client, ticket, people):
    triaged(ticket, people)
    ticket.refresh_from_db()
    client.force_login(people["bruno"])
    url = reverse("tickets:act", args=[ticket.pk, "plan"])
    data = {"priority": "ALTA", "next_action": "Nova ação"}
    response = client.post(url, {**data, "version": ticket.version - 1})
    assert response.status_code == 400
    version = re.search(r'name="version" value="(\d+)" id="plan-version"', response.content.decode()).group(1)
    assert client.post(url, {**data, "version": version}).status_code == 302


def test_messages_and_attachments_until_closing(client, ticket, people):
    triaged(ticket, people)
    assert post(client, people["bruno"], ticket, "message", body="Pode reiniciar?").status_code == 302
    upload = SimpleUploadedFile("tela.png", PNG, "image/png")
    assert post(client, people["ana"], ticket, "message", body="Reiniciei.", upload=upload).status_code == 302
    page = client_get(client, people["ana"], "tickets:detail", ticket.pk)
    assert "Pode reiniciar?" in page and "Reiniciei." in page and "Anexo incluído: tela.png" in page
    assert post(client, people["ana"], ticket, "message").status_code == 400
    bad = SimpleUploadedFile("virus.exe", b"MZ", "application/octet-stream")
    assert post(client, people["ana"], ticket, "message", body="Não grava", upload=bad).status_code == 400
    assert TicketComment.objects.count() == 2 and Attachment.objects.count() == 1
    attendance.close(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")
    assert post(client, people["ana"], ticket, "message", body="Depois", upload=SimpleUploadedFile("b.png", PNG, "image/png")).status_code == 403


def test_refused_reopening_keeps_ticket_closed(ticket, people):
    triaged(ticket, people)
    attendance.close(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")
    with pytest.raises(PermissionDenied):
        attendance.reopen(actor=people["bruno"], ticket_id=ticket.pk, assignee=people["bruno"], next_action="x")
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou.")
    with pytest.raises(PermissionDenied):
        attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="De novo.")
    with pytest.raises(ValidationError):
        attendance.refuse_reopen(actor=people["carla"], ticket_id=ticket.pk, reason="")
    attendance.refuse_reopen(actor=people["carla"], ticket_id=ticket.pk, reason="É outro problema.")
    ticket.refresh_from_db()
    assert ticket.is_closed and ticket.closing_note == "Pronto." and ticket.reopen_requested_at is None


def test_only_ti_opens_for_someone_else(client, board, people, intake_data):
    definition, names = printer_form()
    payload = {"company": intake_data["company"], "sector": intake_data["sector"], "form_version": 1, "subject": "Impressora",
               "service_location": "Remoto", "impact": "SO_EU", names["Impressora ou equipamento"]: "HP",
               names["Tipo de problema"]: "Não imprime", names["Descrição"]: "Parou.", "on_behalf_of": people["ana"].pk}
    url = reverse("custom_forms:request", args=[definition.pk])
    client.force_login(people["outra"])
    client.post(url, payload)
    assert Ticket.objects.get().requester == people["outra"]  # o campo não existe para quem não é da TI
    with pytest.raises(PermissionDenied):
        create_ticket(actor=people["outra"], requester=people["ana"], title="x", description="x", priority="NORMAL")
    client.force_login(people["bruno"])
    client.post(url, payload)
    ticket = Ticket.objects.get(opened_by=people["bruno"])
    assert ticket.requester == people["ana"] and "em nome de Ana Teste" in ticket.events.first().summary
    assert NotificationOutbox.objects.filter(event__ticket=ticket, recipient="ana@example.test").exists()
    assert "Aberto por" in client_get(client, people["ana"], "tickets:detail", ticket.pk)
    people["bruno"].groups.clear()  # saiu da TI: continua acompanhando o que abriu
    assert client_status(client, people["bruno"], ticket) == 200


def test_all_seven_presets_ask_the_minimum_once(board, people):
    from apps.custom_forms.forms import RequestForm

    for preset in get_cmais_presets():
        form = RequestForm({**preset, "version": 1}, actor=people["ana"])
        labels = [str(field.label) for field in form.fields.values() if field.required]
        described = [label for label in labels if label.startswith(("Descrição", "Justificativa"))]
        assert len(described) <= 1, preset["title"]
        assert "Empresa" in labels
        key = preset["provision_key"]
        assert "subject" not in form.fields
        assert ("impact" in form.fields) == (key in {"support", "printers", "microsoft365"})
        assert ("service_location" in form.fields) == (key not in {"access", "microsoft365"})
        if "service_location" in form.fields:
            assert form.fields["service_location"].required == (key == "printers")
        for field in preset["fields"]:
            if field["type"] in ("sector", "select"):
                control = form["cf_" + field["id"]]
                assert not control.value() and next(iter(control.field.choices))[0] == ""
        assert "on_behalf_of" not in form.fields


def recipients(template=None):
    rows = NotificationOutbox.objects.all()
    return sorted(rows.filter(template_key=template).values_list("recipient", flat=True) if template else rows.values_list("recipient", flat=True))


def test_notifications_reach_team_responsible_and_requester(settings, ticket, people):
    settings.NOTIFICATIONS_TI_RECIPIENTS = ["ti@example.test"]
    assert recipients("ticket-ti-v1") == ["bruno@example.test", "carla@example.test", "diana@example.test"]
    assert recipients("ticket-event-v1") == ["ana@example.test"]
    NotificationOutbox.objects.all().delete()
    triaged(ticket, people, owner="carla")
    assert recipients() == ["ana@example.test", "carla@example.test"]
    NotificationOutbox.objects.all().delete()
    for text in ("Segredo da conversa", "Outra"):
        attendance.message(actor=people["carla"], ticket_id=ticket.pk, body=text)
        attendance.message(actor=people["ana"], ticket_id=ticket.pk, body=text)
    assert recipients() == ["ana@example.test", "carla@example.test"]
    NotificationOutbox.objects.all().delete()
    attendance.close(actor=people["carla"], ticket_id=ticket.pk, kind="SOLUCAO", note="Solução detalhada")
    notice = NotificationOutbox.objects.get()
    assert "Solução detalhada" not in notice.body_html + notice.body_text
    assert "peça a reabertura" in notice.body_text and "Finalizada" not in notice.body_html
    NotificationOutbox.objects.all().delete()
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou.")
    assert recipients() == ["bruno@example.test", "carla@example.test", "diana@example.test", "ti@example.test"]


def test_team_notices_are_delivered(ticket):
    sent = []
    process_pending(provider=lambda notice: sent.append(notice.recipient))
    assert sorted(sent) == ["ana@example.test", "bruno@example.test", "carla@example.test", "diana@example.test"]
    assert not NotificationOutbox.objects.exclude(state="SENT").exists()


def test_sensitive_ticket_sends_no_email(ticket, people):
    NotificationOutbox.objects.all().delete()
    Ticket.objects.filter(pk=ticket.pk).update(is_sensitive=True)
    group = Group.objects.get(name="TECNICO_TI")
    ticket.restricted_groups.add(group)
    triaged(ticket, people)
    attendance.message(actor=people["bruno"], ticket_id=ticket.pk, body="Restrito")
    assert not NotificationOutbox.objects.exists()


def test_checklist_is_private_and_editable_by_ti(client, board, people, intake_data):
    definition, names = printer_form(checklist_enabled=True, published_checklist=["Conferir fila", "Testar página"])
    client.force_login(people["ana"])
    client.post(reverse("custom_forms:request", args=[definition.pk]), {
        "company": intake_data["company"], "sector": intake_data["sector"], "form_version": 1, "subject": "Impressora",
        "service_location": "Sala 1", "impact": "SO_EU", names["Impressora ou equipamento"]: "HP",
        names["Tipo de problema"]: "Não imprime", names["Descrição"]: "Parou."})
    ticket = Ticket.objects.get()
    url = reverse("tickets:checklist", args=[ticket.pk])
    assert "Conferir fila" not in client_get(client, people["ana"], "tickets:detail", ticket.pk)
    assert client.post(url, {"done": "0"}).status_code == 403
    client.force_login(people["bruno"])
    assert client.post(url, {"done": ticket.planner_checklist[0]["id"], "version": ticket.version}).status_code == 302
    ticket.refresh_from_db()
    assert [item["is_checked"] for item in ticket.planner_checklist] == [True, False]


def test_planner_comments_are_copied_once(settings, people):
    ticket = create_ticket(actor=people["ana"], title="Antigo", description="Dados", priority="NORMAL")
    Ticket.objects.filter(pk=ticket.pk).update(planner_task_id="cartao-ficticio", planner_plan_id="plano", status="RESOLVIDO")
    found = [{"id": "m1", "author": "Bruno", "content": "Troquei o toner.", "created_at": "2026-01-10T12:00:00+00:00"},
             {"id": "m2", "author": "Equipe de suporte", "content": "", "created_at": "2026-01-11T12:00:00+00:00"}]
    module = "apps.planner_integration.management.commands.copiar_comentarios_planner"
    with patch(f"{module}.configured_read_client"), patch(f"{module}.fetch_messages", return_value=found):
        out = StringIO()
        call_command("copiar_comentarios_planner", stdout=out)
        assert "faltam copiar: 2" in out.getvalue() and not TicketComment.objects.exists()
        for _ in range(2):
            call_command("copiar_comentarios_planner", "--aplicar", stdout=out)
    assert "copiados agora: 0" in out.getvalue()
    assert [(c.author_label, c.body, c.created_at.day) for c in ticket.comments.all()] == [
        ("Bruno", "Troquei o toner.", 10), ("Equipe de suporte", "(sem texto)", 11)]
    assert not NotificationOutbox.objects.filter(template_key="ticket-message-v1").exists()


def test_copied_comments_show_only_after_the_switch(client, settings, people):
    ticket = create_ticket(actor=people["ana"], title="Antigo", description="Dados", priority="NORMAL")
    TicketComment.objects.create(ticket=ticket, author_name="Bruno", body="Troquei o toner.", external_id="planner:1")
    assert "Troquei o toner." not in client_get(client, people["ana"], "tickets:detail", ticket.pk)
    settings.PORTAL_BOARD_ENABLED = True
    assert "Troquei o toner." in client_get(client, people["ana"], "tickets:detail", ticket.pk)


def test_migrated_tickets_can_be_taken_over_and_reopened(board, people):
    ticket = create_ticket(actor=people["ana"], title="Antigo", description="Dados", priority="NORMAL")
    Ticket.objects.filter(pk=ticket.pk).update(status="EM_ATENDIMENTO", planner_assignee_names=["Nome do Planner"])
    ticket.refresh_from_db()
    assert ticket.responsible_names == ["Nome do Planner"]
    attendance.transfer(actor=people["bruno"], ticket_id=ticket.pk, assignee=people["bruno"], reason="Veio do Planner.", next_action="Seguir.")
    Ticket.objects.filter(pk=ticket.pk).update(status="RESOLVIDO")
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou.")
    attendance.reopen(actor=people["carla"], ticket_id=ticket.pk, assignee=people["carla"], next_action="Ver.")
    ticket.refresh_from_db()
    assert (ticket.status, ticket.responsible_names) == ("EM_ATENDIMENTO", ["Carla Teste"])


@pytest.mark.django_db(transaction=True)
def test_two_people_triaging_at_once_leave_one_winner(ticket, people):
    from threading import Barrier, Thread

    from django.db import connection, connections

    if connection.vendor != "postgresql":
        pytest.skip("Row-lock concurrency requires disposable PostgreSQL")
    barrier, results = Barrier(2), []

    def attempt(name):
        try:
            barrier.wait(5)
            attendance.triage(actor=people[name], ticket_id=ticket.pk, version=ticket.version, priority="ALTA",
                              assignee=people[name], next_action="Ver.")
            results.append(name)
        except ValidationError:
            results.append("recusado")
        finally:
            connections.close_all()

    threads = [Thread(target=attempt, args=(name,)) for name in ("bruno", "carla")]
    [thread.start() for thread in threads]
    [thread.join(15) for thread in threads]
    assert len(results) == 2 and results.count("recusado") == 1
    assert ticket.events.filter(event_type="TRIAGED").count() == 1


def move(client, user, ticket, column):
    client.force_login(user)
    return client.get(reverse("tickets:move-to", args=[ticket.pk, column]))


def test_dragging_offers_the_matching_action_or_explains(client, ticket, people):
    def page(user, column):
        response = move(client, people[user], ticket, column)
        assert response.status_code == 200
        return response.content.decode()

    assert "/atendimento/triage/" in page("bruno", "EM_ATENDIMENTO")
    assert "/atendimento/dismiss/" in page("bruno", "RESOLVIDO")
    assert "Faça a triagem primeiro" in page("bruno", "AGUARDANDO")
    triaged(ticket, people)
    assert "/atendimento/wait/" in page("bruno", "AGUARDANDO")
    assert "/atendimento/close/" in page("bruno", "RESOLVIDO")
    assert "não volta para Em aberto" in page("bruno", "ABERTO")
    refused = page("carla", "RESOLVIDO")
    assert "Só o responsável" in refused and "<form" not in refused
    attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="Peça")
    assert "/atendimento/resume/" in page("bruno", "EM_ATENDIMENTO")
    attendance.close(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")
    assert "solicitante pede a reabertura" in page("carla", "EM_ATENDIMENTO")
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou.")
    assert "/atendimento/reopen/" in page("carla", "EM_ATENDIMENTO")
    ticket.refresh_from_db()
    assert ticket.is_closed  # consultar o movimento não muda nada


def test_dragging_is_only_for_ti_with_the_board_on(client, settings, ticket, people):
    assert move(client, people["ana"], ticket, "EM_ATENDIMENTO").status_code == 403
    assert move(client, people["bruno"], ticket, "INEXISTENTE").status_code == 404
    settings.PORTAL_BOARD_ENABLED = False
    assert move(client, people["bruno"], ticket, "EM_ATENDIMENTO").status_code == 404


def test_confirming_a_drag_returns_to_the_filtered_board(client, ticket, people):
    response = post(client, people["bruno"], ticket, "triage", priority="ALTA", assignee=people["bruno"].pk, next_action="Ver.",
                    from_board="1", board_filters="q=Impressora&mine=1&next=//fora.example")
    assert response.url == reverse("tickets:board") + "?q=Impressora&mine=1"


def test_progress_privacy_and_reopening(client, ticket, people):
    path = reverse("tickets:detail", args=[ticket.pk])
    url = reverse("tickets:checklist", args=[ticket.pk])
    client.force_login(people["ana"])
    assert "<progress " not in client.get(path).content.decode()
    people["ana"].groups.add(Group.objects.create(name="SUPERVISOR"))
    ticket.planner_checklist = [{"id": "a", "title": "Privado", "is_checked": False}]
    ticket.planner_checklist_total = 1
    ticket.save()
    assert client.post(url, {"version": ticket.version, "done": "a"}).status_code == 403
    client.force_login(people["bruno"])
    client.post(url, {"version": ticket.version, "done": "a"}, follow=True)
    stale = client.post(url, {"version": ticket.version}, follow=True)
    assert "Checklist salvo" not in stale.content.decode()
    triaged(ticket, people)
    client.force_login(people["ana"])
    body = client.get(path).content.decode()
    assert "99% concluído" in body and "Privado" not in body and "Conferir o cabo" not in body
    attendance.close(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto")
    assert "100% concluído" in client.get(path).content.decode()
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou")
    attendance.reopen(actor=people["bruno"], ticket_id=ticket.pk, assignee=people["bruno"], next_action="Rever")
    assert "99% concluído" in client.get(path).content.decode()
    ticket.refresh_from_db()
    client.force_login(person("admin2", "Admin", "ADMIN_PORTAL"))
    client.post(url, {"version": ticket.version})
    client.force_login(people["ana"])
    assert "0% concluído" in client.get(path).content.decode()


def test_combined_filters_and_scope(client, board, people):
    from datetime import datetime

    from django.utils import timezone

    from apps.sectors.models import Company, Sector

    company = Company.objects.create(name="Teste A")
    sector = Sector.objects.create(name="RH")
    other = Company.objects.create(name="Teste B")
    ana, bruno = people["ana"], people["bruno"]
    ana.groups.add(Group.objects.create(name="SUPERVISOR"), Group.objects.create(name="COLABORADOR"))
    ticket = create_ticket(actor=bruno, requester=ana, title="Ajuda", description="Teste", priority="NORMAL",
                           company=company, sector=sector)
    Ticket.objects.filter(pk=ticket.pk).update(created_at=timezone.make_aware(datetime(2026, 5, 1, 23, 59)))
    create_ticket(actor=people["outra"], title="Outro", description="Teste", priority="NORMAL",
                  company=other, sector=Sector.objects.create(name="Outro setor"))
    triaged(ticket, people)
    attendance.close(actor=bruno, ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto")
    client.force_login(bruno)
    url = reverse("tickets:list")
    args = dict(q="Ajuda", status="RESOLVIDO", priority="ALTA", start="2026-05-01", end="2026-05-01",
                company=company.pk, sector=sector.pk, requester=ana.pk, opener=bruno.pk,
                assignee=bruno.pk, closer=bruno.pk)
    result = client.get(url, args)
    assert list(result.context["page_obj"]) == [ticket]
    choices = result.context["advanced"].fields["requester"].choices
    assert sum(str(group).count("Ana Teste") for group in choices) == 1
    assert "sector" in client.get(url, {**args, "company": other.pk}).context["advanced"].errors
    assert "end" in client.get(url, {**args, "start": "2026-05-02"}).context["advanced"].errors
    assert not client.get(url, {"start": "2026-05-02", "q": "Ajuda"}).context["page_obj"]
    client.force_login(ana)
    body = client.get(url).content.decode()
    assert "Teste B" not in body and "Outro setor" not in body and "id_requester" not in body


def test_board_keyset_and_scope(client, ticket, people):
    from datetime import timedelta

    url = reverse("tickets:board")
    Ticket.objects.bulk_create([
        Ticket(number=f"EX-{i}", requester=people["ana"], category=ticket.category, title="Lote",
               created_at=ticket.created_at + timedelta(days=i // 3)) for i in range(21)
    ])
    expected = list(Ticket.objects.filter(title="Lote").order_by("-created_at", "-pk"))
    client.force_login(people["bruno"])
    response = client.get(url, {"q": "Lote"})
    col = response.context["columns"][0]
    assert col["total"] == 21 and col["cards"] == expected[:10]
    assert 'aria-expanded="true"' in response.content.decode()
    for start in (10, 20):
        response = client.get(url, {"q": "Lote", "column": "ABERTO", "cursor": col["cursor"]})
        col = response.context["column"]
        assert col["cards"] == expected[start:start + 10]
    assert "Ver mais" not in response.content.decode()
    assert client.get(url, {"column": "ABERTO", "cursor": "x"}).status_code == 404
    client.force_login(people["ana"])
    assert client.get(url, {"column": "ABERTO", "cursor": "x"}).status_code == 403


def test_personnel_forms_keep_fields_and_legacy_answers(board, people, client, intake_data):
    from apps.custom_forms.forms import RequestForm
    from apps.custom_forms.presets import _original_presets, intake_snapshot

    legacy = _original_presets()[-1]
    revised = intake_snapshot(legacy)
    assert legacy["fields"][2]["required"] and revised["fields"][2]["required"]
    form = RequestForm(revised)
    assert not {"description", "impact", "subject"}.intersection(form.fields)
    assert not form.fields["service_location"].required
    snapshot = {**legacy, "title": "ADMISSÃO DE COLABORADOR", "version": 1,
                "fields": [{**legacy["fields"][0], "label": "Nome completo"},
                           {**legacy["fields"][-1], "label": "Acessos"}]}
    definition = FormDefinition.objects.create(title=snapshot["title"], fields=snapshot["fields"],
                                               status="PUBLISHED", published_version=1, published_snapshot=snapshot)
    client.force_login(people["ana"])
    url = reverse("custom_forms:request", args=[definition.pk])
    data = {key: intake_data[key] for key in ("company", "sector")}
    form = client.get(url, data).context["form"]
    assert not {"description", "impact"}.intersection(form.fields) and not form.fields["subject"].required
    name, access = ["cf_" + field["id"] for field in snapshot["fields"]]
    assert "quem vai iniciar" in form.fields[name].help_text
    response = client.post(url, {**data, "form_version": 1, name: "Teste", access: "Pasta X"})
    assert response.status_code == 302
    ticket = Ticket.objects.get()
    for actor in ("ana", "bruno"):
        assert "Pasta X" in client_get(client, people[actor], "tickets:detail", ticket.pk)
    definition.refresh_from_db()
    assert definition.published_snapshot == snapshot


def test_requester_sees_public_wait_and_history_only(client, ticket, people):
    triaged(ticket, people)
    attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="Confirme o horário da visita")
    body = client_get(client, people["ana"], "tickets:detail", ticket.pk)
    assert "Confirme o horário da visita" in body and "Conferir o cabo" not in body
    attendance.resume(actor=people["bruno"], ticket_id=ticket.pk, next_action="Ação privada")
    body = client_get(client, people["ana"], "tickets:detail", ticket.pk)
    assert "Atendimento retomado" in body and "Ação privada" not in body


def test_reopen_alert_filter_and_pagination(client, ticket, people):
    client.force_login(people["bruno"])
    Ticket.objects.bulk_create([
        Ticket(number=f"P-{i}", requester=people["ana"], category=ticket.category, title="Filtro")
        for i in range(22)
    ])
    url = reverse("tickets:list")
    args = {"requester": people["ana"].pk, "q": "Filtro", "priority": "NORMAL"}
    response = client.get(url, {**args, "page": 2})
    assert len(response.context["page_obj"]) == 2
    assert f"requester={people['ana'].pk}" in response.context["filters_query"]
    triaged(ticket, people)
    attendance.close(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Resolvido")
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou")
    assert list(client.get(url, {"reopen": "1"}).context["page_obj"]) == [ticket]


def test_planner_assignment_filter_respects_portal_override(client, ticket, people):
    client.force_login(people["bruno"])
    url = reverse("tickets:list")
    ticket.planner_assignee_names = ["Nome A", "Nome B"]
    ticket.save()
    assert list(client.get(url, {"assignee": "planner:Nome B"}).context["page_obj"]) == [ticket]
    triaged(ticket, people)
    result = client.get(url, {"assignee": "planner:Nome B"})
    assert not result.context["page_obj"] and "assignee" in result.context["advanced"].errors


def test_preset_keeps_admin_customization_and_historical_labels():
    from types import SimpleNamespace

    from apps.custom_forms.presets import _original_presets, intake_snapshot
    from apps.custom_forms.services import answer_rows

    original = _original_presets()[0]
    original["fields"][2]["help_text"] = "Texto da empresa"
    revised = intake_snapshot(original)
    assert revised["fields"][2] == original["fields"][2]
    old = original["fields"][0]
    assert revised["fields"][0]["id"] == old["id"] and revised["fields"][0]["label"] != old["label"]
    submission = SimpleNamespace(schema_snapshot=original, answers={old["id"]: "Computador 1"})
    assert answer_rows(submission, [])[0] == {"label": old["label"], "value": "Computador 1", "attachment": None}


@pytest.mark.parametrize("kind,stored,shown", [
    ("date", "2027-01-11", "11/01/2027"),
    ("datetime", "2027-01-11 08:30:00-03:00", "11/01/2027 08:30"),
    ("datetime", "2027-01-11T11:30:00+00:00", "11/01/2027 08:30"),
    ("datetime", "2027-01-11T08:30", "11/01/2027 08:30"),
    ("datetime", "2027-01-11", "11/01/2027"),
    ("date", "11/01/2027", "11/01/2027"),
    ("date", "a combinar", "a combinar"),
    ("date", "", "Não informado"),
    ("date", None, "Não informado"),
    ("short_text", "2027-01-11", "2027-01-11"),
])
def test_answers_show_brazilian_dates_without_changing_what_is_stored(kind, stored, shown):
    from types import SimpleNamespace

    from apps.custom_forms.services import answer_rows

    submission = SimpleNamespace(schema_snapshot={"fields": [{"id": "x", "type": kind, "label": "Quando"}]},
                                 answers={"x": stored})
    assert answer_rows(submission, [])[0]["value"] == shown
    assert submission.answers == {"x": stored}


def test_submitted_dates_are_brazilian_on_the_ticket_and_iso_in_the_database(client, people):
    from apps.custom_forms.models import FormSubmission
    from apps.sectors.models import Company, Sector

    company = Company.objects.create(name="Empresa das datas")
    sector = Sector.objects.create(name="Setor das datas")
    fields = [{"id": f"0000000{i}-0000-4000-8000-000000000000", "type": kind, "label": label, "required": True,
               "options": [], "help_text": "", "placeholder": "", "default": ""}
              for i, (kind, label) in enumerate([("date", "Data de admissão"), ("datetime", "Primeiro acesso")], 1)]
    form = FormDefinition.objects.create(
        title="Admissão fictícia", status="PUBLISHED",
        published_version=1, fields=fields,
        published_snapshot={"title": "Admissão fictícia", "description": "", "fields": fields, "version": 1})
    client.force_login(people["ana"])
    response = client.post(reverse("custom_forms:request", args=[form.pk]), {
        "form_version": 1, "submission_key": "11111111-1111-4111-8111-111111111111",
        "company": company.pk, "sector": sector.pk,
        f"cf_{fields[0]['id']}": "2027-01-11", f"cf_{fields[1]['id']}": "2027-01-11T08:30"})
    submission = FormSubmission.objects.get(definition=form)
    assert response.status_code == 302
    assert submission.answers[fields[0]["id"]] == "2027-01-11"
    assert submission.answers[fields[1]["id"]].startswith("2027-01-11 08:30")
    page = client.get(response.url).content.decode()
    assert "<dd>11/01/2027</dd>" in page and "<dd>11/01/2027 08:30</dd>" in page and "2027-01-11" not in page


def test_status_cards_keep_the_other_filters(client, ticket, people):
    client.force_login(people["bruno"])
    response = client.get(reverse("tickets:list"), {
        "q": "a & b", "status": "ABERTO", "requester": people["ana"].pk, "start": "2026-01-01", "end": "", "page": 3})
    assert response.context["other_filters"] == f"q=a+%26+b&requester={people['ana'].pk}&start=2026-01-01"
    html = response.content.decode()
    assert f"?status=EM_ATENDIMENTO&amp;q=a+%26+b&amp;requester={people['ana'].pk}&amp;start=2026-01-01\"" in html
    assert "com os filtros escolhidos" in html and "Limpar filtros" in html


def _departure_form(*, required):
    from apps.custom_forms.models import FormDefinition

    snapshot = {**next(p for p in get_cmais_presets() if p["provision_key"] == "offboarding"), "version": 1}
    fields = [{**f, "required": required} if f["type"] == "sector" else f for f in snapshot["fields"]]
    return FormDefinition.objects.create(title=snapshot["title"], status="PUBLISHED", published_version=1,
                                         fields=fields, published_snapshot={**snapshot, "fields": fields})


@pytest.mark.parametrize("required", [True, False])
def test_departure_sector_starts_empty_and_follows_the_published_rule(client, people, required):
    from apps.custom_forms.models import FormSubmission
    from apps.sectors.models import Company, Sector

    company = Company.objects.create(name="Empresa do desligamento")
    own, other = (Sector.objects.create(name=name) for name in ("Administrativo fictício", "Vendas fictício"))
    form = _departure_form(required=required)
    published = form.published_snapshot
    ids = {f["label"]: f"cf_{f['id']}" for f in published["fields"]}
    sector = next(f"cf_{f['id']}" for f in published["fields"] if f["type"] == "sector")
    client.force_login(people["ana"])
    url = reverse("custom_forms:request", args=[form.pk])
    field = client.get(url, {"company": company.pk, "sector": own.pk}).context["form"][sector]
    options = [(str(value), label) for value, label in field.field.choices]
    assert options[0] == ("", "Selecione o setor") and len(options) == Sector.objects.filter(is_active=True).count() + 1
    assert field.value() is None and "selected" not in str(field).replace('value="" selected', "")
    assert field.field.required is required

    data = {"form_version": 1, "submission_key": "22222222-2222-4222-8222-222222222222", "company": company.pk,
            "sector": own.pk, sector: "", ids["Nome completo do colaborador"]: "Pessoa Fictícia",
            ids["Quando a TI deve bloquear os acessos?"]: "2027-01-11T18:00",
            ids["Tipo de desligamento"]: "Desligamento imediato"}
    response = client.post(url, data)
    if required:
        assert response.status_code != 302 and sector in response.context["form"].errors
        assert not FormSubmission.objects.exists()
        response = client.post(url, {**data, sector: other.pk})
    assert response.status_code == 302
    answer = FormSubmission.objects.get(definition=form).answers[sector.removeprefix("cf_")]
    assert answer == ({"id": other.pk, "name": "Vendas fictício"} if required else None)
    form.refresh_from_db()
    assert form.published_snapshot == published


MANAGEMENT = ["Formulários", "Empresas", "Departamentos", "Usuários", "Grupos e permissões", "Microsoft Planner", "Recuperação"]


@pytest.mark.parametrize("board_on", [True, False])
@pytest.mark.parametrize("group,superuser,management", [
    (None, False, []), ("COLABORADOR", False, []), ("TECNICO_TI", False, []), ("SUPERVISOR_TI", False, []),
    ("ADMIN_PORTAL", False, [item for item in MANAGEMENT if item not in {"Usuários", "Grupos e permissões"}]),
    ("ADMIN_PORTAL", True, MANAGEMENT), (None, True, MANAGEMENT[:-1]),
])
def test_menu_shows_all_tickets_directly_and_management_to_administrators(client, settings, board_on, group, superuser, management):
    settings.PORTAL_BOARD_ENABLED, settings.PORTAL_BOARD_WITH_PLANNER = board_on, False
    client.force_login(person("menu", "Menu", group, is_superuser=superuser))
    menu = client.get(reverse("home")).content.decode().split('id="portal-navigation"', 1)[1].split("</aside>", 1)[0]
    direct, _, panel = menu.partition('id="nav-gestao"')

    def links(html):
        return [re.sub(r"<[^>]+>", "", link).strip() for link in re.findall(r"<a [^>]*nav-link.*?</a>", html, re.S)]

    staff = group in {"TECNICO_TI", "SUPERVISOR_TI", "ADMIN_PORTAL"}
    administrator = bool(management)
    assert ("Todos os chamados" in links(direct)) == (administrator or staff and board_on)
    assert ("Quadro da TI" in links(direct)) == (staff and board_on)
    assert bool(panel) == ("nav-group-toggle" in menu) == administrator
    assert [link for link in links(panel) if link != "Minha conta"] == management


def _history(client, user, ticket):
    client.force_login(user)
    body = client.get(reverse("tickets:detail", args=[ticket.pk])).content.decode()
    return body, body[body.index("<h2>Histórico</h2>"):]


def _with_checklist(ticket):
    ticket.planner_checklist = [{"id": "a", "title": "Criar <usuário>", "is_checked": False},
                                {"id": "b", "title": "Testar rede", "is_checked": True}]
    ticket.planner_checklist_total, ticket.planner_checklist_completed = 2, 1
    ticket.save()


def test_checklist_history_shows_who_when_and_which_items_only_to_the_team(client, ticket, people):
    _with_checklist(ticket)
    NotificationOutbox.objects.all().delete()
    url = reverse("tickets:checklist", args=[ticket.pk])
    client.force_login(people["bruno"])
    before = ticket.updated_at
    client.post(url, {"version": ticket.version, "done": "a"})
    ticket.refresh_from_db()
    assert ticket.updated_at > before
    client.post(url, {"version": ticket.version, "done": "a"})  # nada mudou: não vira histórico
    event = ticket.events.get(event_type="CHECKLIST_UPDATED")
    assert event.payload == {"checked": ["Criar <usuário>"], "unchecked": ["Testar rede"]}
    assert event.actor == people["bruno"] and event.is_internal
    assert not NotificationOutbox.objects.exists()
    # O título fica como era na hora, mesmo que o item mude depois.
    ticket.planner_checklist[1]["title"] = "Outro nome"
    ticket.save()
    for user in (people["carla"], people["diana"], person("adm", "Adm", "ADMIN_PORTAL"),
                 person("root", "Root", is_superuser=True)):
        history = _history(client, user, ticket)[1]
        entry = history[history.index("Checklist da TI atualizado."):].split("</li>")[0]
        assert "<b>Marcado:</b> Criar &lt;usuário&gt;" in entry and "<b>Desmarcado:</b> Testar rede" in entry
        assert "Bruno Teste" in entry and "<time datetime=" in entry
    people["ana"].groups.add(Group.objects.create(name="SUPERVISOR"))
    body, _ = _history(client, people["ana"], ticket)
    for private in ("Checklist", "Marcado", "Desmarcado", "Criar ", "Testar rede", "Outro nome", "Bruno"):
        assert private not in body
    client.force_login(people["outra"])
    assert client.get(reverse("tickets:detail", args=[ticket.pk])).status_code == 404


def test_checklist_history_without_item_details_and_other_internal_events(client, ticket, people):
    from apps.tickets.models import TicketEvent

    for kind, summary in (("CHECKLIST_UPDATED", "Registro antigo."), ("CHECKLIST_RECONCILED", "Só auditoria.")):
        TicketEvent.objects.create(ticket=ticket, actor=people["bruno"], event_type=kind, is_internal=True, summary=summary)
    _, history = _history(client, people["carla"], ticket)
    assert "Registro antigo." in history and "timeline-mark" not in history and "Só auditoria." not in history


def test_checklist_history_with_the_board_off(client, ticket, people, settings):
    from apps.tickets.models import TicketEvent

    settings.PORTAL_BOARD_ENABLED = False
    TicketEvent.objects.create(ticket=ticket, actor=people["bruno"], event_type="CHECKLIST_UPDATED", is_internal=True,
                               summary="Checklist da TI atualizado.", payload={"checked": ["Item A"], "unchecked": []})
    assert "<b>Marcado:</b> Item A" in _history(client, person("adm", "Adm", "ADMIN_PORTAL"), ticket)[1]
    body, _ = _history(client, people["ana"], ticket)
    assert "Item A" not in body and "Checklist da TI" not in body


def _question(label, kind="short_text", key="1"):
    return {"id": f"5d0c1b52-0000-4000-8000-{key:0>12}", "type": kind, "label": label, "required": True,
            "placeholder": "", "options": [], "default": "", "help_text": ""}


@pytest.mark.parametrize("title,labels,kinds", [
    ("Desligamento programado do servidor", ["Colaborador responsável", "Nome completo"], set()),
    ("Desligamento de ramal", ["Colaborador responsável"], set()),
    ("Desligamento", ["Colaborador responsável"], set()),
    ("Admissão de um novo colaborador", [], {"admission"}),
    ("Desligamento de um colaborador", [], {"departure"}),
    ("Admissão de jovem aprendiz", [], {"admission"}),
    ("Admissão de mais um estagiário", [], {"admission"}),
    ("Desligamento de sócio", [], {"departure"}),
    ("Desligamento de ex-colaborador", [], {"departure"}),
    ("Desligamento do(a) colaborador(a)", [], {"departure"}),
    ("Desligamento de pessoa jurídica", ["Colaborador responsável"], set()),
    ("Desligamento de prestador", [], {"departure"}),
    ("Desligamento RH", ["Nome completo do funcionário"], {"departure"}),
    ("Admissão", ["Nome da colaboradora"], {"admission"}),
    ("Desligamento de prestador de serviço", [], {"departure"}),
    ("Admissão de terceirizado", [], {"admission"}),
    ("Desligamento de ramal", ["Ramal"], set()),
    ("Desligamento de ramal", ["Colaborador que usa o ramal"], set()),
    ("Desligamento do ramal do colaborador", ["Ramal"], set()),
    ("Desligamento programado do servidor", ["Servidor", "Data do desligamento"], set()),
    ("Admissão de novo fornecedor", ["Nome do fornecedor"], set()),
    ("Desligamento", ["Equipamento"], set()),
    ("Suporte", ["Colaborador"], set()),
    ("Admissão de colaborador", ["Acessos"], {"admission"}),
    ("ADMISSÃO DE NOVOS COLABORADORES - Matriz", [], {"admission"}),
    ("Admissão", ["Nome completo"], {"admission"}),
    ("Admissão RH", ["Data de admissão"], {"admission"}),
    ("Desligamento de funcionário", [], {"departure"}),
    ("Admissão e desligamento de colaboradores", [], {"admission", "departure"}),
])
def test_personnel_forms_are_not_recognized_by_a_single_word(title, labels, kinds):
    from apps.custom_forms.globals import personnel_kinds

    assert personnel_kinds({"title": title, "fields": [_question(label) for label in labels]}) == kinds


def test_offboarding_preset_is_recognized_even_when_renamed():
    from apps.custom_forms.globals import personnel_kinds

    fields = next(p for p in get_cmais_presets() if p["provision_key"] == "offboarding")["fields"]
    assert personnel_kinds({"title": "Saída da equipe", "fields": fields}) == {"departure"}


def test_extension_shutdown_form_keeps_the_common_questions(client, people, board, intake_data):
    snapshot = {"title": "Desligamento de ramal", "description": "", "version": 1, "fields": [_question("Ramal")]}
    definition = FormDefinition.objects.create(title=snapshot["title"], status="PUBLISHED", published_version=1,
                                               fields=snapshot["fields"], published_snapshot=snapshot)
    client.force_login(people["ana"])
    response = client.get(reverse("custom_forms:request", args=[definition.pk]),
                          {key: intake_data[key] for key in ("company", "sector")})
    form = response.context["form"]
    assert all(form.fields[name].required for name in ("subject", "service_location", "impact", "description"))
    assert form.fields["service_location"].label == "Local"
    assert "Nenhuma conta será bloqueada" not in response.content.decode()
    assert "Este formulário usa os campos comuns" in response.content.decode()


def test_access_deadline_asks_for_the_release_date():
    from apps.custom_forms.presets import _original_presets, intake_snapshot

    for preset in (get_cmais_presets()[1], intake_snapshot(_original_presets()[1])):
        assert preset["fields"][-1]["label"] == "Para quando você precisa que o acesso seja liberado?"


def test_requester_does_not_see_internal_service_details(client, ticket, people):
    triaged(ticket, people)
    attendance.transfer(actor=people["bruno"], ticket_id=ticket.pk, assignee=people["carla"], reason="Motivo reservado",
                        next_action="Passo inicial")
    attendance.plan(actor=people["carla"], ticket_id=ticket.pk, next_action="Passo reservado", priority="CRITICA")
    private = ("Próxima ação", "Triagem feita", "<dt>Triagem</dt>", "Motivo reservado", "Passo reservado", "Prioridade: ")
    body = client_get(client, people["ana"], "tickets:detail", ticket.pk)
    assert not [text for text in private if text in body]
    for user in (people["diana"], person("adm", "Adm", "ADMIN_PORTAL")):
        body = client_get(client, user, "tickets:detail", ticket.pk)
        assert "Próxima ação" in body and "Motivo reservado" in body and "Passo reservado" in body


@pytest.mark.parametrize("kind,default", [("sector", ""), ("select", ""), ("select", "Fiscal")])
def test_admission_sectors_are_independent(client, board, people, intake_data, kind, default):
    from apps.custom_forms.models import FormSubmission
    from apps.sectors.models import Sector

    Sector.objects.create(name="Fiscal")
    target = Sector.objects.create(name="TI")
    fields = [_question("Nome completo do novo colaborador"),
              {**_question("Setor do novo colaborador", kind, "2"), "default": default,
               "options": ["Fiscal", "TI"] if kind == "select" else []},
              _question("Data de início", "date", "3"),
              {**_question("Observações", "short_text", "4"), "required": False}]
    snap = {"title": "Admissão", "description": "", "version": 1, "fields": fields}
    definition = FormDefinition.objects.create(title=snap["title"], status="PUBLISHED", fields=fields,
                                               published_version=1, published_snapshot=snap,
                                               published_checklist=["Uso exclusivo da equipe interna"])
    client.force_login(people["ana"])
    url = reverse("custom_forms:request", args=[definition.pk])
    page = client.get(url, intake_data)
    form = page.context["form"]
    assert "Uso exclusivo da equipe interna" not in page.content.decode()
    assert not {"description", "impact"}.intersection(form.fields)
    name, sector, date, notes = ["cf_" + f["id"] for f in fields]
    assert (form[sector].value() or "") == default
    assert next(iter(form[sector].field.choices))[0] == ""
    data = {**intake_data, "form_version": 1, name: "Teste", date: "2027-02-01", notes: "Preparar notebook"}
    assert sector in client.post(url, data).context["form"].errors
    assert client.post(url, {**data, sector: target.pk if kind == "sector" else "TI"}).status_code == 302
    sub = FormSubmission.objects.get()
    assert sub.ticket.intake_context.sector_id == intake_data["sector"]
    assert sub.answers[fields[1]["id"]] == ({"id": target.pk, "name": "TI"} if kind == "sector" else "TI")
    assert set(sub.answers) == {f["id"] for f in fields}
    definition.refresh_from_db()
    assert definition.published_snapshot == snap


@pytest.mark.parametrize("key,planned", [("printers", "Instalação"), ("microsoft365", "Configuração")])
def test_impact_only_for_incidents(board, intake_data, key, planned):
    from apps.custom_forms.forms import RequestForm
    from apps.custom_forms.presets import _original_presets, intake_snapshot

    snapshot = intake_snapshot(next(p for p in _original_presets() if p["provision_key"] == key))
    field = "cf_" + snapshot["fields"][1]["id"]
    data = {**intake_data, field: planned, "impact": "SETOR"}
    form = RequestForm(snapshot, data)
    assert "impact" not in form.errors and form.cleaned_data["impact"] == ""
    assert "impact" in RequestForm(snapshot, {field: snapshot["fields"][1]["options"][0]}).errors
    snapshot["fields"][1]["help_text"] = "Instrução própria"
    custom = RequestForm(snapshot, {field: planned})
    assert "impact" in custom.errors and "subject" in custom.fields


def test_alternative_support_preserves_description_without_location_or_impact(board, intake_data, client, people):
    client.force_login(people["ana"])
    url = reverse("tickets:standard-create")
    data = {**intake_data, "service_location": "", "subject": "Dúvida"}
    assert "description" in client.post(url, data).context["form"].errors
    assert client.post(url, {**data, "description": "Preciso de orientação."}).status_code == 302
    ticket = Ticket.objects.get()
    assert (ticket.title, ticket.description, ticket.impact) == ("Dúvida", "Preciso de orientação.", "")


def test_legacy_offboarding_adds_sector_only_to_new_submissions(board, people, client, intake_data):
    from apps.custom_forms.models import FormSubmission
    from apps.custom_forms.presets import _original_presets, field_id, intake_snapshot
    from apps.sectors.models import Sector

    model = _original_presets()[-1]
    fields = [f for f in model["fields"] if f["type"] != "sector"]
    snapshot = {"title": model["title"], "description": "", "fields": fields, "version": 1}
    assert intake_snapshot(snapshot)["fields"] == intake_snapshot(snapshot, provision_key="support")["fields"]
    assert len(intake_snapshot(snapshot)["fields"]) == len(fields)
    definition = FormDefinition.objects.create(title=model["title"], provision_key="offboarding",
        status="PUBLISHED", published_version=1, fields=fields, published_snapshot=snapshot)
    old_ticket = create_ticket(actor=people["ana"], title="Antigo", description="Teste", priority="NORMAL")
    old = FormSubmission.objects.create(ticket=old_ticket, definition=definition, schema_snapshot=snapshot,
                                        answers={fields[0]["id"]: "Teste"})
    client.force_login(people["ana"])
    url = reverse("custom_forms:request", args=[definition.pk])
    form = client.get(url, intake_data).context["form"]
    sector = field_id("offboarding", "sector")
    control = form["cf_" + sector]
    assert control.field.required and control.value() is None
    assert next(iter(control.field.choices)) == ("", "Selecione o setor")
    data = {**intake_data, "form_version": 1}
    for field in fields:
        if field["required"]:
            data["cf_" + field["id"]] = {
                "short_text": "Teste", "date": "2027-01-11", "datetime": "2027-01-11T11:00",
                "select": field["options"][:1], "multiple": field["options"][:1],
            }[field["type"]]
    assert "cf_" + sector in client.post(url, data).context["form"].errors
    target = Sector.objects.create(name="Destino fictício")
    assert client.post(url, {**data, "cf_" + sector: target.pk}).status_code == 302
    new = FormSubmission.objects.exclude(pk=old.pk).get()
    assert new.answers[sector] == {"id": target.pk, "name": target.name}
    assert new.ticket.intake_context.sector_id == intake_data["sector"]
    assert new.schema_snapshot["fields"][1]["id"] == sector
    old.refresh_from_db()
    definition.refresh_from_db()
    assert old.schema_snapshot == definition.published_snapshot == snapshot
    assert old.answers == {fields[0]["id"]: "Teste"}


def test_published_variant_keeps_required_upload_and_private_choices(board, client, people, intake_data):
    from apps.custom_forms.models import FormSubmission
    from apps.custom_forms.presets import _original_presets

    model = _original_presets()[1]
    resource, request = model["fields"][:2]
    resource["options"] = ["Opção de teste"]
    upload = _question("Comprovante", "attachment")
    fields = [request, upload, resource]
    snapshot = {"title": model["title"], "description": "", "fields": fields, "version": 1}
    definition = FormDefinition.objects.create(title=model["title"], provision_key="access",
        status="PUBLISHED", published_version=1, fields=fields, published_snapshot=snapshot)
    client.force_login(people["ana"])
    url = reverse("custom_forms:request", args=[definition.pk])
    form = client.get(url, intake_data).context["form"]
    assert not {"subject", "service_location", "impact"}.intersection(form.fields)
    name = "cf_" + upload["id"]
    assert form.fields[name].help_text.startswith("Anexo obrigatório")
    data = {**intake_data, "form_version": 1, "cf_" + request["id"]: request["options"][0],
            "cf_" + resource["id"]: resource["options"][0]}
    assert name in client.post(url, data).context["form"].errors
    assert client.post(url, {**data, name: SimpleUploadedFile("teste.png", PNG, "image/png")}).status_code == 302
    sub = FormSubmission.objects.get()
    assert sub.answers[upload["id"]] and sub.ticket.title == model["title"]
    assert sub.answers[resource["id"]] == resource["options"][0]
    definition.refresh_from_db()
    assert definition.published_snapshot == snapshot


def _published(key, change=lambda fields: None):
    from apps.custom_forms.presets import _original_presets

    model = next(p for p in _original_presets() if p["provision_key"] == key)
    fields = [f for f in model["fields"] if f["type"] not in {"long_text", "sector"}]
    change(fields)
    snapshot = {"title": model["title"], "description": "", "fields": fields, "version": 1}
    return FormDefinition.objects.create(title=model["title"], provision_key=key, status="PUBLISHED",
        published_version=1, fields=fields, published_snapshot=snapshot)


@pytest.mark.parametrize("key", ["printers", "microsoft365"])
@pytest.mark.parametrize("label", ["Prioridade", "Setor"])
def test_published_form_opens_when_the_problem_question_becomes_a_global_field(board, client, people, intake_data, key, label):
    definition = _published(key, lambda fields: fields[1].update(label=label))
    client.force_login(people["ana"])
    page = client.get(reverse("custom_forms:request", args=[definition.pk]), intake_data)
    assert page.status_code == 200
    assert {"subject", "service_location", "impact"} <= set(page.context["form"].fields)


@pytest.mark.parametrize("kind,label,added", [
    ("short_text", "Departamento Pessoal já foi avisado?", True),
    ("select", "Setor fiscal já foi avisado?", True),
    ("sector", "Setor que vai receber os arquivos", True),
    ("sector", "Setor do colaborador", True),
    ("sector", "Departamento", True),
    ("short_text", "Sistemas do setor", True),
    ("sector", "Setor do funcionário desligado", False),
    ("short_text", "Informe o setor do colaborador", False),
    ("short_text", "Nome/Setor do colaborador", False),
    ("short_text", "Nome completo e setor do colaborador", False),
    ("short_text", "De qual setor é o colaborador?", False),
    ("select", "Em que setor o colaborador trabalha?", False),
])
def test_offboarding_sector_is_added_unless_clearly_asked(board, kind, label, added):
    from apps.custom_forms.presets import field_id, intake_snapshot

    question = {**_question(label, kind), "options": ["Sim", "Não"] if kind == "select" else []}
    definition = _published("offboarding", lambda fields: fields.append(question))
    fields = intake_snapshot(definition.published_snapshot, provision_key="offboarding")["fields"]
    assert (field_id("offboarding", "sector") in [f["id"] for f in fields]) is added


def test_offboarding_original_sector_stays_visible_with_a_general_label(board, settings):
    from apps.custom_forms.forms import RequestForm
    from apps.custom_forms.presets import _original_presets, field_id, intake_snapshot

    model = _original_presets()[-1]
    model["fields"][1]["label"] = "Setor do colaborador"
    snapshot = {**model, "version": 1}
    form = RequestForm(intake_snapshot(snapshot, provision_key="offboarding"), provision_key="offboarding")
    assert form.fields["cf_" + field_id("offboarding", "sector")].label == "Setor do colaborador desligado"
    settings.PORTAL_BOARD_ENABLED = False
    assert intake_snapshot(snapshot, provision_key="offboarding")["fields"][1]["label"] == "Setor do colaborador"


def test_offboarding_sector_is_not_added_without_the_board(board, settings):
    from apps.custom_forms.presets import intake_snapshot

    definition = _published("offboarding")
    settings.PORTAL_BOARD_ENABLED = False
    fields = intake_snapshot(definition.published_snapshot, provision_key="offboarding")["fields"]
    assert len(fields) == len(definition.fields)


def test_software_never_repeats_the_computer_question(board):
    from apps.custom_forms.forms import RequestForm
    from apps.custom_forms.presets import intake_snapshot

    snapshot = intake_snapshot(_published("software").published_snapshot, provision_key="software")
    labels = [field.label for field in RequestForm(snapshot, provision_key="software").fields.values() if field.label]
    assert len(labels) == len(set(labels)) and "Detalhes do pedido" in labels


def test_attachment_with_a_general_label_can_be_sent(board, client, people, intake_data):
    fields = [_question("Pedido", "short_text"),
              {**_question("Setor", "attachment"), "id": "22222222-2222-4222-8222-222222222222"}]
    definition = FormDefinition.objects.create(title="Fictício", status="PUBLISHED", published_version=1, fields=fields,
        published_snapshot={"title": "Fictício", "description": "", "fields": fields, "version": 1})
    client.force_login(people["ana"])
    data = {**intake_data, "form_version": 1, "subject": "Teste", "service_location": "Sala", "impact": "SO_EU",
            "description": "Teste", "cf_" + fields[0]["id"]: "Teste",
            "cf_" + fields[1]["id"]: SimpleUploadedFile("teste.png", PNG, "image/png")}
    assert client.post(reverse("custom_forms:request", args=[definition.pk]), data).status_code == 302


def test_admin_preview_matches_the_published_offboarding(board, client, django_user_model):
    import json

    from apps.custom_forms.presets import field_id

    definition = _published("offboarding")
    client.force_login(django_user_model.objects.create_superuser("previa", password="test"))
    data = {"title": definition.title, "description": "", "icon": "people", "display_order": 1, "revision": 1,
            "default_priority": "NORMAL", "fields": json.dumps(definition.fields)}
    name = "cf_" + field_id("offboarding", "sector")
    url = reverse("custom_forms:preview")
    assert name in client.post(url, {**data, "preview_source": definition.pk}).context["form"].fields
    assert name not in client.post(url, data).context["form"].fields


def test_offboarding_sector_survives_a_new_administrative_question(board):
    from apps.custom_forms.presets import field_id, intake_snapshot

    definition = _published("offboarding", lambda fields: fields.append(_question("Ramal", "short_text")))
    fields = intake_snapshot(definition.published_snapshot, provision_key="offboarding")["fields"]
    assert fields[1]["id"] == field_id("offboarding", "sector")


def test_required_sector_is_checked_when_saving(board, people, intake_data):
    from django.core.exceptions import ValidationError

    from apps.custom_forms.services import submit_request
    from apps.sectors.models import Company, Sector

    definition = _published("offboarding")
    before = Ticket.objects.count()
    with pytest.raises(ValidationError, match="setor"):
        submit_request(actor=people["ana"], form_id=definition.pk, cleaned={
            "form_version": 1, "company": Company.objects.get(pk=intake_data["company"]),
            "sector": Sector.objects.get(pk=intake_data["sector"])})
    assert Ticket.objects.count() == before


@pytest.mark.parametrize("problem,title", [
    ("Internet ou rede", "Suporte de TI — Internet ou rede"),
    ("Outro", "Suporte de TI"),
    ("Opção interna", "Suporte de TI"),
])
def test_published_support_uses_only_known_options_in_the_title(board, client, people, intake_data, problem, title):
    definition = _published("support", lambda fields: fields[1]["options"].append("Opção interna"))
    problem_id = definition.fields[1]["id"]
    client.force_login(people["ana"])
    data = {**intake_data, "form_version": 1, "impact": "SO_EU", "description": "Texto livre fictício",
            "cf_" + definition.fields[0]["id"]: "Notebook fictício", "cf_" + problem_id: problem}
    response = client.post(reverse("custom_forms:request", args=[definition.pk]), data)
    assert response.status_code == 302, response.context["form"].errors
    assert Ticket.objects.get().title == title
