"""Quadro e Planner funcionando juntos, até a virada (PORTAL_BOARD_WITH_PLANNER)."""

import json
from datetime import timedelta
from http.client import IncompleteRead
from unittest.mock import MagicMock

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from apps.notifications.models import NotificationOutbox
from apps.planner_integration import tasks
from apps.planner_integration.client import GraphClient, PlannerError
from apps.planner_integration.configuration import automation_enabled
from apps.planner_integration.models import (
    PlannerConfiguration,
    PlannerPortalMove,
    PlannerRuntime,
    PlannerTaskProvisioning,
)
from apps.planner_integration.portal_moves import process_portal_moves
from apps.planner_integration.services import process_pending_provisioning, sync_ticket
from apps.tickets import attendance
from apps.tickets.models import Ticket
from apps.tickets.services import create_ticket

pytestmark = pytest.mark.django_db
BUCKETS = {"PLANNER_INTAKE_BUCKET_ID": "pendentes", "PLANNER_IN_PROGRESS_BUCKET_ID": "desenvolvendo",
           "PLANNER_COMPLETED_BUCKET_ID": "finalizada", "PLANNER_WAITING_BUCKET_ID": "aguardando"}


class FakePlanner:
    """Um cartão, com ETag que muda a cada gravação, como no Graph."""

    def __init__(self):
        self.task, self.patches, self.error, self.during_patch = None, [], None, None

    def list_plan_tasks(self, plan_id):
        return []

    def create_task(self, *, plan_id, bucket_id, title, priority=None):
        self.task = {"id": "cartao", "planId": plan_id, "bucketId": bucket_id, "title": title, "percentComplete": 0,
                     "priority": priority, "@odata.etag": "v1"}
        return dict(self.task)

    def update_task_details(self, task_id, *, description, etag):
        self.description = description

    def get_task(self, task_id):
        return dict(self.task)

    def get_task_details(self, task_id):
        return {"checklist": {}}

    def move(self, **changes):
        self.task.update(changes)
        self.task["@odata.etag"] = "v" + str(int(self.task["@odata.etag"][1:]) + 1)

    def update_task(self, task_id, payload, *, etag):
        if self.error:
            raise self.error
        assert etag == self.task["@odata.etag"]
        self.patches.append(payload)
        self.move(**payload)
        if self.during_patch:
            self.during_patch()
        return dict(self.task)


@pytest.fixture
def both(settings):
    settings.PORTAL_BOARD_ENABLED = True
    settings.PORTAL_BOARD_WITH_PLANNER = True
    settings.MICROSOFT_GRAPH_APPROVED = True
    settings.PLANNER_ENABLED = settings.PLANNER_SYNC_ENABLED = True
    settings.PLANNER_PLAN_ID = "plan"
    return PlannerConfiguration.objects.create(plan_id="plan", bucket_mapping=BUCKETS)


@pytest.fixture
def people(db):
    def person(login, group=None):
        user = get_user_model().objects.create_user(login, f"{login}@example.test", "x", first_name=login.title())
        if group:
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        return user
    return {"ana": person("ana"), "bruno": person("bruno", "TECNICO_TI"), "carla": person("carla", "TECNICO_TI")}


@pytest.fixture
def planner():
    return FakePlanner()


@pytest.fixture
def ticket(both, people, planner):
    ticket = create_ticket(actor=people["ana"], title="Impressora", description="Sumiu.", priority="NORMAL", impact="SETOR")
    process_pending_provisioning(graph_client=planner)
    ticket.refresh_from_db()
    return ticket


def triage(ticket, people, priority="NORMAL"):
    attendance.triage(actor=people["bruno"], ticket_id=ticket.pk, priority=priority, assignee=people["bruno"], next_action="Ver.")


def settle():
    PlannerPortalMove.objects.update(settle_until=timezone.now() - timedelta(seconds=1))


def read(ticket, planner):
    settle()
    result = sync_ticket(actor=ticket.requester, ticket_id=ticket.pk, graph_client=planner)
    ticket.refresh_from_db()
    return result


def test_new_ticket_goes_to_board_and_planner(client, ticket, people, planner):
    assert automation_enabled()
    assert ticket.planner_task_id == "cartao" and planner.task["bucketId"] == "pendentes"
    assert "Afeta: Meu setor" in planner.description
    client.force_login(people["bruno"])
    assert ticket.number in client.get(reverse("tickets:board")).content.decode()


def test_every_portal_move_reaches_the_card(ticket, people, planner):
    def card():
        process_portal_moves(graph_client=planner)
        settle()
        return planner.task["bucketId"], planner.task["percentComplete"]

    bruno = people["bruno"]
    triage(ticket, people, "ALTA")
    assert card() == ("desenvolvendo", 50) and planner.task["priority"] == 3
    attendance.wait(actor=bruno, ticket_id=ticket.pk, waiting_for="Peça")
    assert card() == ("aguardando", 50)
    attendance.resume(actor=bruno, ticket_id=ticket.pk, next_action="Trocar.")
    assert card() == ("desenvolvendo", 50)
    attendance.close(actor=bruno, ticket_id=ticket.pk, kind="SOLUCAO", note="Trocado.")
    assert card() == ("finalizada", 100)
    attendance.request_reopen(actor=people["ana"], ticket_id=ticket.pk, reason="Voltou.")
    attendance.reopen(actor=bruno, ticket_id=ticket.pk, assignee=bruno, next_action="Ver.")
    assert card() == ("desenvolvendo", 50)
    assert len(planner.patches) == 5
    before = NotificationOutbox.objects.count()
    version = Ticket.objects.get(pk=ticket.pk).version
    assert read(ticket, planner)["changed"] is False  # a leitura não repete a mudança nem o aviso
    assert (ticket.version, NotificationOutbox.objects.count()) == (version, before)


def test_card_moved_in_planner_changes_the_board(ticket, people, planner):
    planner.move(bucketId="desenvolvendo", percentComplete=50)
    read(ticket, planner)
    assert ticket.status == "EM_ATENDIMENTO" and ticket.assignee_id is None
    # Sem responsável no portal, qualquer pessoa da TI continua o atendimento.
    attendance.wait(actor=people["carla"], ticket_id=ticket.pk, waiting_for="Peça")
    process_portal_moves(graph_client=planner)
    planner.move(bucketId="finalizada", percentComplete=100)
    read(ticket, planner)
    assert (ticket.status, ticket.waiting_for, ticket.next_action) == ("RESOLVIDO", "", "")
    planner.move(bucketId="desenvolvendo", percentComplete=50)
    read(ticket, planner)
    assert ticket.status == "EM_ATENDIMENTO" and ticket.resolved_at is None


def test_planner_reopens_a_ticket_closed_in_the_portal(ticket, people, planner):
    triage(ticket, people)
    attendance.close(actor=people["bruno"], ticket_id=ticket.pk, kind="SOLUCAO", note="Pronto.")
    process_portal_moves(graph_client=planner)
    planner.move(percentComplete=100, bucketId="finalizada")
    read(ticket, planner)
    assert ticket.status == "FECHADO" and ticket.closing_note == "Pronto."
    planner.move(bucketId="desenvolvendo", percentComplete=50)
    read(ticket, planner)
    assert (ticket.status, ticket.closing_note, ticket.closed_at) == ("EM_ATENDIMENTO", "", None)


def test_reading_never_undoes_a_pending_move(client, ticket, people, planner):
    triage(ticket, people)
    with pytest.raises(PlannerError, match="enviada ao Planner"):
        sync_ticket(actor=people["ana"], ticket_id=ticket.pk, graph_client=planner)
    process_portal_moves(graph_client=planner)
    with pytest.raises(PlannerError):  # o Graph ainda pode devolver o cartão antigo
        sync_ticket(actor=people["ana"], ticket_id=ticket.pk, graph_client=planner)
    ticket.refresh_from_db()
    assert ticket.status == "EM_ATENDIMENTO"


def test_move_made_during_the_reading_is_kept(ticket, people, planner):
    original = planner.get_task

    def slow(task_id):
        data = original(task_id)
        triage(ticket, people)
        return data
    planner.get_task = slow
    with pytest.raises(PlannerError):
        sync_ticket(actor=people["ana"], ticket_id=ticket.pk, graph_client=planner)
    ticket.refresh_from_db()
    assert ticket.status == "EM_ATENDIMENTO"


def test_portal_prevails_when_both_moved_and_history_tells(ticket, people, planner):
    planner.move(bucketId="aguardando")
    triage(ticket, people)
    process_portal_moves(graph_client=planner)
    assert planner.task["bucketId"] == "desenvolvendo"
    assert ticket.events.filter(event_type="PORTAL_MOVE_PREVAILED").count() == 1


def test_move_made_during_the_sending_is_sent_next(ticket, people, planner):
    triage(ticket, people)

    def act():
        planner.during_patch = None
        attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="Peça")
    planner.during_patch = act
    process_portal_moves(graph_client=planner)
    assert ticket.planner_move.status_pending
    process_portal_moves(graph_client=planner)
    assert planner.task["bucketId"] == "aguardando"
    assert not PlannerPortalMove.objects.get().status_pending


@pytest.mark.parametrize("code,status", [("CONFLICT", 412), ("GRAPH_UNAVAILABLE", 503), ("THROTTLED", 429)])
def test_failed_sending_is_retried(ticket, people, planner, code, status):
    triage(ticket, people)
    planner.error = PlannerError(code, "x", status=status)
    process_portal_moves(graph_client=planner)
    move = PlannerPortalMove.objects.get()
    assert move.status_pending and move.attempts == 1 and move.available_at > timezone.now()
    ticket.refresh_from_db()
    assert ticket.status == "EM_ATENDIMENTO" and ticket.sync_error_code == code
    planner.error = None
    PlannerPortalMove.objects.update(available_at=timezone.now())
    process_portal_moves(graph_client=planner)
    assert planner.task["bucketId"] == "desenvolvendo"


def test_deleted_card_is_left_to_the_normal_reading(ticket, people, planner):
    triage(ticket, people)
    planner.get_task = MagicMock(side_effect=PlannerError("TASK_NOT_FOUND", "x", status=404))
    process_portal_moves(graph_client=planner)
    assert not PlannerPortalMove.objects.get().status_pending


def test_action_before_the_card_exists_waits_for_it(both, people, planner):
    ticket = create_ticket(actor=people["ana"], title="Monitor", description="Pisca.", priority="NORMAL")
    triage(ticket, people)
    assert process_portal_moves(graph_client=planner) == 0
    process_pending_provisioning(graph_client=planner)
    process_portal_moves(graph_client=planner)
    ticket.refresh_from_db()
    assert planner.task["bucketId"] == "desenvolvendo" and ticket.status == "EM_ATENDIMENTO"


def test_without_waiting_column_the_portal_keeps_its_state(both, ticket, people, planner):
    both.bucket_mapping = {**BUCKETS, "PLANNER_WAITING_BUCKET_ID": ""}
    both.save()
    triage(ticket, people)
    process_portal_moves(graph_client=planner)
    attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="Peça")
    process_portal_moves(graph_client=planner)
    read(ticket, planner)
    assert planner.task["bucketId"] == "desenvolvendo" and ticket.status == "AGUARDANDO_SOLICITANTE"


def test_only_status_and_priority_are_sent(ticket, people, planner):
    triage(ticket, people)
    process_portal_moves(graph_client=planner)
    planner.move(priority=1)
    attendance.transfer(actor=people["carla"], ticket_id=ticket.pk, assignee=people["carla"], reason="Turno.", next_action="Ver.")
    assert process_portal_moves(graph_client=planner) == 0
    assert planner.task["priority"] == 1


def test_restricted_ticket_never_reaches_planner(both, people):
    group = Group.objects.get(name="TECNICO_TI")
    ticket = create_ticket(actor=people["ana"], title="Restrito", description="x", priority="NORMAL", is_sensitive=True,
                           restricted_group_ids=[group.pk])
    triage(ticket, people)
    assert not PlannerPortalMove.objects.exists() and not PlannerTaskProvisioning.objects.filter(ticket=ticket).exists()


def test_scheduled_task_sends_pending_moves(monkeypatch, ticket, people, planner):
    triage(ticket, people)
    monkeypatch.setattr("apps.planner_integration.portal_moves.configured_client", lambda: planner)
    monkeypatch.setattr(tasks, "process_pending_provisioning", lambda **_: 0)
    assert tasks.provision_pending_tasks() == 1
    assert planner.task["bucketId"] == "desenvolvendo"
    PlannerRuntime.objects.update(automation_enabled=False)
    attendance.wait(actor=people["bruno"], ticket_id=ticket.pk, waiting_for="Peça")
    assert tasks.provision_pending_tasks() == 0


def test_switch_stops_planner_only_when_asked(settings, ticket, people):
    settings.PORTAL_BOARD_WITH_PLANNER = False
    assert not automation_enabled()
    triage(ticket, people)
    assert not PlannerPortalMove.objects.exists()


def test_checklist_is_marked_in_planner(client, ticket, people, planner, monkeypatch, settings):
    settings.GRAPH_TENANT_ID = settings.GRAPH_CLIENT_ID = "fake"
    remote = {"1": {"title": "Conferir cabo", "isChecked": False},
              "2": {"title": "Item externo", "isChecked": True}}
    planner.get_task_details = lambda task_id: {"@odata.etag": "details", "checklist": remote}
    read(ticket, planner)
    monkeypatch.setattr("apps.tickets.checklist.configured_client", lambda: planner)
    client.force_login(people["bruno"])
    path = reverse("tickets:checklist", args=[ticket.pk])
    assert "Salvar checklist" in client.get(reverse("tickets:detail", args=[ticket.pk])).content.decode()
    payload = {"done": ["1", "2"], "version": ticket.version}
    planner.patch_task_checklist = MagicMock(side_effect=PlannerError("CONFLICT", "erro", status=412))
    assert "Não foi possível confirmar" in client.post(path, payload, follow=True).content.decode()
    ticket.refresh_from_db()
    assert ticket.planner_checklist_completed == 1

    def patch(task_id, *, checklist, etag):
        assert etag == "details" and list(checklist) == ["1"]
        remote["1"]["isChecked"] = checklist["1"]["isChecked"]

    planner.patch_task_checklist.side_effect = patch
    assert "Checklist salvo" in client.post(path, payload, follow=True).content.decode()
    read(ticket, planner)
    assert ticket.planner_checklist_completed == 2
    assert "Checklist salvo" not in client.post(path, payload, follow=True).content.decode()
    remote["1"]["title"] = "Mudou no Planner"
    client.post(path, {"version": ticket.version})
    assert planner.patch_task_checklist.call_count == 2
    read(ticket, planner)  # leitura divergente logo após a gravação: o checklist do portal é mantido
    ticket.refresh_from_db()
    assert ticket.planner_checklist_completed == 2


def test_read_only_planner_and_concurrent_change(client, ticket, people, planner, monkeypatch, settings):
    remote = {"1": {"title": "Rede", "isChecked": False}}
    planner.get_task_details = lambda task_id: {"@odata.etag": "v1", "checklist": remote}
    read(ticket, planner)
    client.force_login(people["bruno"])
    settings.PLANNER_ENABLED = False
    page = client.get(reverse("tickets:detail", args=[ticket.pk])).content.decode()
    assert "Somente leitura" in page and "Salvar checklist" not in page
    settings.PLANNER_ENABLED = True

    def patch(task_id, *, checklist, etag):
        remote["1"]["isChecked"] = True
        Ticket.objects.filter(pk=ticket.pk).update(priority="ALTA", version=ticket.version + 1)

    planner.patch_task_checklist = patch
    monkeypatch.setattr("apps.tickets.checklist.configured_client", lambda: planner)
    client.post(reverse("tickets:checklist", args=[ticket.pk]), {"version": ticket.version, "done": "1"})
    ticket.refresh_from_db()
    assert ticket.priority == "ALTA" and ticket.planner_checklist_completed == 1
    assert ticket.events.filter(event_type="CHECKLIST_UPDATED", is_internal=True, actor=people["bruno"]).exists()


def test_client_converts_truncated_checklist_response_into_planner_error():
    response = MagicMock(status=200)
    response.__enter__.return_value = response
    response.read.side_effect = IncompleteRead(b"{")
    graph = GraphClient(token_provider=lambda: "ficticio", opener=MagicMock(return_value=response))
    with pytest.raises(PlannerError) as error:
        graph.patch_task_checklist("t", checklist={}, etag="v1")
    assert error.value.code == "GRAPH_UNAVAILABLE"


def test_client_sends_the_etag_and_asks_for_the_result():
    response = MagicMock(status=200)
    response.__enter__.return_value = response
    response.read.return_value = json.dumps({"id": "t", "@odata.etag": "v2"}).encode()
    opener = MagicMock(return_value=response)
    result = GraphClient(token_provider=lambda: "ficticio", opener=opener).update_task("t", {"bucketId": "b"}, etag="v1")
    request = opener.call_args.args[0]
    assert (request.method, request.get_header("If-match"), json.loads(request.data)) == ("PATCH", "v1", {"bucketId": "b"})
    assert request.get_header("Prefer") == "return=representation" and result["@odata.etag"] == "v2"


def test_items_marked_in_planner_enter_the_internal_history_without_an_author(client, ticket, people, planner):
    remote = {"1": {"title": "Rede", "isChecked": False}, "2": {"title": "Cabo", "isChecked": True}}
    planner.get_task_details = lambda task_id: {"@odata.etag": "v1", "checklist": remote}
    read(ticket, planner)
    events = ticket.events.filter(event_type="CHECKLIST_PLANNER")
    assert not events.exists()  # a primeira leitura traz a lista, não uma marcação
    remote["1"]["isChecked"], remote["2"]["isChecked"] = True, False
    remote["3"] = {"title": "Item novo", "isChecked": True}
    read(ticket, planner)
    read(ticket, planner)
    event = events.get()
    assert event.payload == {"checked": ["Rede"], "unchecked": ["Cabo"], "checked_ids": ["1"], "unchecked_ids": ["2"]}
    assert event.actor is None and event.is_internal
    path = reverse("tickets:detail", args=[ticket.pk])
    client.force_login(people["carla"])
    page = client.get(path).content.decode()
    assert "Marcações recebidas do Planner, sem autor identificado." in page and "<b>Marcado:</b> Rede" in page
    client.force_login(people["ana"])
    page = client.get(path).content.decode()
    assert "Marcações recebidas" not in page and "Rede" not in page and "Cabo" not in page


def test_conflicting_edit_records_the_items_sent_to_planner(client, ticket, people, planner, monkeypatch, settings):
    settings.GRAPH_TENANT_ID = settings.GRAPH_CLIENT_ID = "fake"
    remote = {"1": {"title": "Rede", "isChecked": False}}
    planner.get_task_details = lambda task_id: {"@odata.etag": "v1", "checklist": remote}
    read(ticket, planner)

    def patch(task_id, *, checklist, etag):
        remote["1"]["isChecked"] = True
        Ticket.objects.filter(pk=ticket.pk).update(planner_checklist=[])

    planner.patch_task_checklist = patch
    monkeypatch.setattr("apps.tickets.checklist.configured_client", lambda: planner)
    client.force_login(people["bruno"])
    client.post(reverse("tickets:checklist", args=[ticket.pk]), {"version": ticket.version, "done": "1"})
    event = ticket.events.get(event_type="CHECKLIST_CONFLICT")
    assert event.payload["checked"] == ["Rede"] and event.payload["unchecked"] == [] and event.actor == people["bruno"]


def test_reading_during_the_portal_edit_does_not_hide_the_author(client, ticket, people, planner, monkeypatch, settings):
    settings.GRAPH_TENANT_ID = settings.GRAPH_CLIENT_ID = "fake"
    remote = {"1": {"title": "Rede", "isChecked": False}}
    planner.get_task_details = lambda task_id: {"@odata.etag": "v1", "checklist": remote}
    read(ticket, planner)

    def patch(task_id, *, checklist, etag):
        remote["1"]["isChecked"] = True
        sync_ticket(actor=people["ana"], ticket_id=ticket.pk, graph_client=planner)

    planner.patch_task_checklist = patch
    monkeypatch.setattr("apps.tickets.checklist.configured_client", lambda: planner)
    client.force_login(people["bruno"])
    client.post(reverse("tickets:checklist", args=[ticket.pk]), {"version": ticket.version, "done": "1"})
    event = ticket.events.get(event_type__startswith="CHECKLIST")
    assert (event.event_type, event.actor, event.origin) == ("CHECKLIST_UPDATED", people["bruno"], "PORTAL")
    assert event.payload == {"checked": ["Rede"], "unchecked": []} and event.is_internal


@pytest.fixture
def remote(ticket, planner, monkeypatch, settings):
    settings.GRAPH_TENANT_ID = settings.GRAPH_CLIENT_ID = "fake"
    items = {"1": {"title": "Rede", "isChecked": False}, "2": {"title": "Cabo", "isChecked": True}}
    planner.get_task_details = lambda task_id: {"@odata.etag": "v1", "checklist": json.loads(json.dumps(items))}
    planner.patch_task_checklist = lambda task_id, *, checklist, etag: [
        items[key].update(isChecked=value["isChecked"]) for key, value in checklist.items()]
    monkeypatch.setattr("apps.tickets.checklist.configured_client", lambda: planner)
    read(ticket, planner)
    return items


def mark(client, user, ticket, *done):
    client.force_login(user)
    return client.post(reverse("tickets:checklist", args=[ticket.pk]), {"version": ticket.version, "done": done},
                       follow=True).content.decode()


def checklist_events(ticket):
    return list(ticket.events.filter(event_type__startswith="CHECKLIST").order_by("pk"))


@pytest.mark.parametrize("failure", ["timeout", "confirmation", "stale_replica", "408", "cut", "cut_read", "invalid", "missing", "race"])
def test_unconfirmed_edit_is_an_attempt_and_never_names_the_author(client, ticket, people, planner, remote, failure):
    apply, details = planner.patch_task_checklist, planner.get_task_details
    before = details("cartao")

    def patch(task_id, *, checklist, etag):
        apply(task_id, checklist=checklist, etag=etag)
        if failure == "408":
            raise PlannerError("GRAPH_UNAVAILABLE", "erro", status=408)
        if failure == "cut":
            raise IncompleteRead(b"")
        if failure == "cut_read":
            planner.get_task_details = MagicMock(side_effect=IncompleteRead(b""))
            return
        if failure == "missing":
            planner.get_task_details = lambda task_id: {"checklist": {"1": remote["1"]}}
            return
        if failure == "invalid":
            planner.get_task_details = lambda task_id: {"checklist": {"1": {"title": "Rede"}}}
            return
        if failure == "race":
            read(ticket, planner)
            raise PlannerError("GRAPH_UNAVAILABLE", "erro")
        if failure == "timeout":
            raise PlannerError("GRAPH_UNAVAILABLE", "erro")
        planner.get_task_details = (MagicMock(side_effect=PlannerError("GRAPH_UNAVAILABLE", "erro"))
                                    if failure == "confirmation" else lambda task_id: before)

    planner.patch_task_checklist = patch
    assert "Checklist salvo" not in mark(client, people["bruno"], ticket, "1")
    attempt = checklist_events(ticket)[0]
    assert (attempt.event_type, attempt.actor, attempt.is_internal) == ("CHECKLIST_UNCONFIRMED", people["bruno"], True)
    ticket.refresh_from_db()
    if failure != "race":
        assert ticket.planner_checklist_completed == 1
    planner.get_task_details = details
    read(ticket, planner)
    _, received = checklist_events(ticket)
    assert received.event_type == "CHECKLIST_PLANNER" and received.actor is None
    assert received.summary == "Marcações recebidas do Planner, sem autor identificado."
    path = reverse("tickets:detail", args=[ticket.pk])
    client.force_login(people["carla"])
    page = client.get(path).content.decode()
    assert "<b>Tentou marcar:</b> Rede" in page and "<b>Tentou desmarcar:</b> Cabo" in page
    client.force_login(people["ana"])
    page = client.get(path).content.decode()
    assert "Tentativa" not in page and "Tentou" not in page and "Rede" not in page


@pytest.mark.parametrize("code,status", [("CONFLICT", 412), ("THROTTLED", 429), ("FORBIDDEN", 403), ("AUTH_REQUIRED", 503)])
def test_refused_edit_leaves_no_history(client, ticket, people, planner, remote, code, status):
    planner.patch_task_checklist = MagicMock(side_effect=PlannerError(code, "erro", status=status))
    assert "Não foi possível confirmar" in mark(client, people["bruno"], ticket, "1", "2")
    assert checklist_events(ticket) == []


def test_edit_applied_while_the_list_grows_keeps_the_author(client, ticket, people, planner, remote):
    apply = planner.patch_task_checklist

    def patch(task_id, **kwargs):
        apply(task_id, **kwargs)
        remote["3"] = {"title": "Item novo", "isChecked": False}

    planner.patch_task_checklist = patch
    assert "Checklist salvo" not in mark(client, people["bruno"], ticket, "1", "2")
    event, = checklist_events(ticket)
    assert (event.event_type, event.actor) == ("CHECKLIST_CONFLICT", people["bruno"])
    assert event.payload["checked"] == ["Rede"] and event.payload["checked_ids"] == ["1"]
    remote["1"]["isChecked"] = False  # réplica anterior ao PATCH
    assert read(ticket, planner)["pending"]
    assert ticket.planner_checklist_completed == 2 and ticket.planner_checklist_total == 3
    remote["1"]["isChecked"] = True
    read(ticket, planner)
    read(ticket, planner)
    assert ticket.planner_checklist_total == 3
    assert checklist_events(ticket) == [event]


def test_interrupted_patch_leaves_a_private_attempt(ticket, people, planner, remote):
    from apps.tickets.checklist import update_checklist

    def interrupt(task_id, **kwargs):
        assert checklist_events(ticket)[0].event_type == "CHECKLIST_UNCONFIRMED"
        remote["1"]["isChecked"] = True
        raise SystemExit

    planner.patch_task_checklist = interrupt
    with pytest.raises(SystemExit):
        update_checklist(actor=people["bruno"], ticket_id=ticket.pk, done={"1", "2"}, version=str(ticket.version))
    ticket.events.update(detected_at=timezone.now() - timedelta(days=10))
    read(ticket, planner)
    attempt, observed = checklist_events(ticket)
    assert attempt.actor == people["bruno"] and attempt.is_internal
    assert observed.actor is None and observed.is_internal
    assert observed.summary == "Marcações recebidas do Planner, sem autor identificado."


def test_concurrent_sync_preserves_other_marks_with_identical_titles(client, ticket, people, planner, remote):
    remote["3"] = {"title": "Rede", "isChecked": False}
    read(ticket, planner)
    apply = planner.patch_task_checklist

    def patch(task_id, **kwargs):
        apply(task_id, **kwargs)
        remote["3"]["isChecked"] = True
        read(ticket, planner)

    planner.patch_task_checklist = patch
    mark(client, people["bruno"], ticket, "1", "2")
    read(ticket, planner)
    confirmed, other = checklist_events(ticket)
    assert confirmed.actor == people["bruno"] and confirmed.event_type == "CHECKLIST_CONFLICT"
    assert other.actor is None and other.payload["checked_ids"] == ["3"]
    assert other.payload["checked"] == ["Rede"]


def test_later_planner_marks_are_not_linked_to_another_attempt(client, ticket, people, planner, remote):
    planner.patch_task_checklist = MagicMock(side_effect=PlannerError("GRAPH_UNAVAILABLE", "erro"))
    mark(client, people["bruno"], ticket, "1", "2")
    remote["2"]["isChecked"] = False
    read(ticket, planner)
    assert checklist_events(ticket)[-1].summary == "Marcações recebidas do Planner, sem autor identificado."


def test_recent_checklist_edit_does_not_hold_the_rest_of_the_card(client, ticket, people, planner, remote):
    assert "Checklist salvo" in mark(client, people["bruno"], ticket, "1", "2")
    remote["1"]["isChecked"] = False
    planner.move(percentComplete=100, bucketId="finalizada")
    ticket.refresh_from_db()
    result = sync_ticket(actor=people["ana"], ticket_id=ticket.pk, graph_client=planner)
    ticket.refresh_from_db()
    assert result["pending"] and ticket.is_closed and ticket.sync_state == Ticket.SyncState.SYNCED
    assert ticket.planner_checklist_completed == 2 and len(checklist_events(ticket)) == 1
    ticket.events.filter(event_type="CHECKLIST_UPDATED").update(detected_at=timezone.now() - timedelta(minutes=2))
    result = sync_ticket(actor=people["ana"], ticket_id=ticket.pk, graph_client=planner)
    ticket.refresh_from_db()
    assert not result["pending"] and ticket.planner_checklist_completed == 1
    assert checklist_events(ticket)[-1].payload == {
        "checked": [], "unchecked": ["Rede"], "checked_ids": [], "unchecked_ids": ["1"]}
