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
    for missing in ("subject", "service_location", "impact", names["Descrição"]):
        assert client.post(url, {**payload, missing: ""}).status_code == 200
    assert not Ticket.objects.exists()
    response = client.post(url, {**payload, names["Foto ou captura do erro"]: SimpleUploadedFile("erro.png", PNG, "image/png")})
    ticket = Ticket.objects.get()
    assert response.status_code == 302
    assert (ticket.title, ticket.description, ticket.impact) == ("Impressora do financeiro não aparece", "Sumiu da lista hoje cedo.", "SETOR")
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
        form = RequestForm({"version": 1, "fields": preset["fields"]}, actor=people["ana"])
        labels = [str(field.label) for field in form.fields.values() if field.required]
        described = [label for label in labels if label.startswith(("Descrição", "Justificativa"))]
        assert len(described) == 1, preset["title"]
        assert {"Empresa", "Assunto", "Local", "Quem está sendo afetado?"} <= set(labels)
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
    assert client.post(url, {"done": "0"}).status_code == 302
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
