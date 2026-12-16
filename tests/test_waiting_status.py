"""Status "Aguardando" vindo do bucket Aguardando do Planner (docs/planner-waiting-status.md)."""

from unittest.mock import Mock

import pytest

from apps.notifications.email_layout import montar
from apps.notifications.models import NotificationOutbox
from apps.planner_integration.models import PlannerConfiguration
from apps.planner_integration.services import sync_ticket
from apps.tickets.models import Category, Ticket, TicketEvent
from apps.tickets.services import create_ticket

pytestmark = pytest.mark.django_db

MAPPING = {
    "PLANNER_INTAKE_BUCKET_ID": "pendentes",
    "PLANNER_IN_PROGRESS_BUCKET_ID": "desenvolvendo",
    "PLANNER_COMPLETED_BUCKET_ID": "finalizada",
}


@pytest.fixture
def config(settings):
    settings.PLANNER_PLAN_ID = "plan"
    settings.PORTAL_BASE_URL = "http://localhost:8010"
    settings.NOTIFICATIONS_TI_RECIPIENTS = ["ti@example.test"]
    return PlannerConfiguration.objects.create(plan_id="plan", bucket_mapping={
        **MAPPING, "PLANNER_WAITING_BUCKET_ID": "aguardando"})


def make_ticket(django_user_model, name="owner", task="task"):
    ticket = create_ticket(
        actor=django_user_model.objects.create_user(name, email=f"{name}@example.test"),
        title="Impressora sem toner", description="Descrição privada",
        category=Category.objects.get_or_create(name="Teste")[0], priority="NORMAL")
    ticket.planner_task_id = task
    ticket.save(update_fields=["planner_task_id"])
    return ticket


@pytest.fixture
def ticket(config, django_user_model):
    return make_ticket(django_user_model)


def graph(bucket, percent, task="task"):
    client = Mock()
    client.get_task.return_value = {"id": task, "planId": "plan", "bucketId": bucket,
                                    "percentComplete": percent, "@odata.etag": f"{bucket}{percent}"}
    client.get_task_details.return_value = {"checklist": {}}
    return client


def sync(ticket, bucket, percent):
    result = sync_ticket(actor=ticket.requester, ticket_id=ticket.pk,
                         graph_client=graph(bucket, percent, ticket.planner_task_id))
    ticket.refresh_from_db()
    return result


def status_notices():
    return [n.subject.rsplit(" — ", 1)[1] for n in NotificationOutbox.objects.order_by("pk")
            if "Recebido" not in n.subject]


def test_bucket_aguardando_vira_status_aguardando_com_aviso_neutro(ticket):
    sync(ticket, "desenvolvendo", 30)
    result = sync(ticket, "aguardando", 30)
    assert ticket.status == Ticket.Status.AGUARDANDO_SOLICITANTE
    assert result["status_label"] == ticket.portal_status_label == "Aguardando"
    assert status_notices() == ["Em andamento", "Aguardando"]
    notice = NotificationOutbox.objects.order_by("pk").last()
    assert "aguardando uma atualização para que o atendimento possa continuar" in notice.body_text
    assert "resposta sua" not in notice.body_text + notice.body_html
    assert "Descrição privada" not in notice.body_text + notice.body_html
    event = ticket.events.filter(event_type="PLANNER_CHANGED").last()
    assert event.payload["previous_status"] == "EM_ATENDIMENTO" and "reclassified" not in event.payload
    assert event.summary.endswith("Estado atual: Aguardando.")


def test_saida_do_aguardando_atualiza_status_sem_repetir_inicio(ticket):
    for bucket in ("desenvolvendo", "aguardando", "desenvolvendo"):
        sync(ticket, bucket, 30)
    assert ticket.status == Ticket.Status.EM_ATENDIMENTO
    assert status_notices() == ["Em andamento", "Aguardando"]
    sync(ticket, "pendentes", 0)
    assert ticket.status == Ticket.Status.ABERTO
    sync(ticket, "finalizada", 100)
    assert ticket.status == Ticket.Status.RESOLVIDO
    assert status_notices() == ["Em andamento", "Aguardando", "Finalizado"]


def test_concluir_tarefa_que_continua_no_aguardando_finaliza_e_reabrir_volta(ticket):
    sync(ticket, "aguardando", 50)
    sync(ticket, "aguardando", 100)
    assert ticket.status == Ticket.Status.RESOLVIDO and ticket.resolved_at
    assert ticket.portal_status_label == "Finalizada"
    assert status_notices() == ["Aguardando", "Finalizado"]
    sync(ticket, "aguardando", 50)  # conclusão desmarcada no Planner: chamado reaberto
    assert ticket.status == Ticket.Status.AGUARDANDO_SOLICITANTE and ticket.resolved_at is None
    sync(ticket, "desenvolvendo", 50)
    assert ticket.status == Ticket.Status.EM_ATENDIMENTO


def test_chamado_fechado_nao_e_reaberto_pelo_aguardando(ticket):
    Ticket.objects.filter(pk=ticket.pk).update(status=Ticket.Status.FECHADO)
    sync(ticket, "aguardando", 10)
    assert ticket.status == Ticket.Status.FECHADO


def test_configurar_bucket_aguardando_nao_dispara_emails_em_massa(config, django_user_model):
    config.bucket_mapping = dict(MAPPING)  # antes do mapeamento: comportamento anterior
    config.save(update_fields=["bucket_mapping"])
    tickets = [make_ticket(django_user_model, f"owner{i}", f"task{i}") for i in range(3)]
    for ticket, percent in zip(tickets, (0, 40, 70), strict=True):
        sync(ticket, "aguardando", percent)
    assert [t.status for t in tickets] == ["ABERTO", "EM_ATENDIMENTO", "EM_ATENDIMENTO"]
    before = NotificationOutbox.objects.count()

    config.bucket_mapping = {**MAPPING, "PLANNER_WAITING_BUCKET_ID": "aguardando"}
    config.save(update_fields=["bucket_mapping"])
    for ticket, percent in zip(tickets, (0, 40, 70), strict=True):
        sync(ticket, "aguardando", percent)
        assert ticket.status == Ticket.Status.AGUARDANDO_SOLICITANTE
        event = ticket.events.filter(event_type="PLANNER_CHANGED").last()
        assert event.payload["reclassified"] is True
        assert event.summary.startswith("Status ajustado à configuração das colunas do Planner")
    assert NotificationOutbox.objects.count() == before  # nenhum e-mail novo
    # Nada muda numa nova consulta; mudanças reais seguintes continuam avisando.
    events = TicketEvent.objects.count()
    sync(tickets[1], "aguardando", 40)
    assert TicketEvent.objects.count() == events
    sync(tickets[1], "finalizada", 100)
    assert NotificationOutbox.objects.count() == before + 1
    assert NotificationOutbox.objects.order_by("pk").last().subject.endswith("— Finalizado")


def test_retirar_mapeamento_tambem_reclassifica_sem_email(config, ticket):
    sync(ticket, "aguardando", 40)
    before = NotificationOutbox.objects.count()
    config.bucket_mapping = dict(MAPPING)
    config.save(update_fields=["bucket_mapping"])
    sync(ticket, "aguardando", 40)
    assert ticket.status == Ticket.Status.EM_ATENDIMENTO
    assert NotificationOutbox.objects.count() == before


def test_sem_bucket_aguardando_mapeado_comportamento_anterior(config, ticket):
    config.bucket_mapping = dict(MAPPING)
    config.save(update_fields=["bucket_mapping"])
    sync(ticket, "aguardando", 40)
    assert ticket.status == Ticket.Status.EM_ATENDIMENTO
    sync(ticket, "aguardando", 100)
    assert ticket.status == Ticket.Status.RESOLVIDO


def test_listagem_filtro_contadores_e_dashboard(ticket, client, django_user_model):
    sync(ticket, "aguardando", 20)
    other = make_ticket(django_user_model, "other", "task-other")
    Ticket.objects.filter(pk=other.pk).update(requester=ticket.requester, status=Ticket.Status.EM_ATENDIMENTO)
    client.force_login(ticket.requester)
    page = client.get("/chamados/").content.decode()
    for label in ("Em aberto", "Em andamento", "Aguardando", "Finalizada"):
        assert label in page
    assert '<option value="AGUARDANDO" >Aguardando</option>' in page
    response = client.get("/chamados/?status=AGUARDANDO")
    assert [t.pk for t in response.context["page_obj"]] == [ticket.pk]
    assert response.context["counts"]["AGUARDANDO"] == 1
    assert response.context["counts"]["EM_ATENDIMENTO"] == 0  # o filtro vale também para os contadores
    assert 'selected' in response.content.decode().split('value="AGUARDANDO"')[1][:12]
    # Código interno antigo na URL continua aceito e cai no mesmo grupo.
    legacy = client.get("/chamados/?status=AGUARDANDO_SOLICITANTE")
    assert [t.pk for t in legacy.context["page_obj"]] == [ticket.pk]
    unfiltered = client.get("/chamados/")
    assert unfiltered.context["counts"] == {"ABERTO": 0, "EM_ATENDIMENTO": 1, "AGUARDANDO": 1, "RESOLVIDO": 0}
    home = client.get("/")
    assert home.context["ticket_waiting"] == 1 and home.context["ticket_progress"] == 1
    assert "ui-icons.svg#pause" in home.content.decode()


def test_detalhe_mostra_mensagem_neutra(ticket, client):
    sync(ticket, "aguardando", 20)
    client.force_login(ticket.requester)
    page = client.get(f"/chamados/{ticket.pk}/").content.decode()
    assert 'data-status="AGUARDANDO_SOLICITANTE"' in page
    assert "aguardando uma atualização para continuar" in page
    assert "resposta sua" not in page


def test_atualizar_status_htmx_mantem_cor_do_status(ticket, client, monkeypatch):
    sync(ticket, "aguardando", 20)
    client.force_login(ticket.requester)
    monkeypatch.setattr("apps.planner_integration.services.configured_read_client",
                        lambda: graph("aguardando", 20))
    monkeypatch.setattr("apps.planner_integration.views.enforce_rate_limit", lambda *args: None)
    response = client.post(f"/chamados/{ticket.pk}/sincronizar/", HTTP_HX_REQUEST="true")
    body = response.content.decode()
    assert response.status_code == 200 and "O chamado já está atualizado" in body
    assert 'data-status="AGUARDANDO_SOLICITANTE" id="ticket-status-label" hx-swap-oob="true">Aguardando' in body


def test_layout_do_email_aguardando_e_aviso_de_observacao(ticket):
    from django.utils import timezone

    assunto, texto, html = montar(ticket, "AGUARDANDO", timezone.now())
    assert assunto.endswith("— Aguardando")
    assert "#fef9c3" in html and "#854d0e" in html
    assert html.index("Em aberto") < html.index("Aguardando</div>") < html.index("Finalizada")
    assunto, _, html = montar(ticket, "AGUARDANDO", timezone.now(), observacoes=2)
    assert "Há 2 novas observações" in html


def test_mapeamento_aceita_bucket_aguardando_distinto():
    from apps.planner_integration.admin_panel import MappingForm

    config = PlannerConfiguration(plan_id="plan", buckets=[
        {"id": key, "name": key} for key in ("a", "b", "c", "d")])
    data = {"PLANNER_INTAKE_BUCKET_ID": "a", "PLANNER_IN_PROGRESS_BUCKET_ID": "b",
            "PLANNER_WAITING_BUCKET_ID": "c", "PLANNER_COMPLETED_BUCKET_ID": "d"}
    assert MappingForm(data, config=config).is_valid()
    assert not MappingForm({**data, "PLANNER_WAITING_BUCKET_ID": "b"}, config=config).is_valid()
    assert MappingForm({**data, "PLANNER_WAITING_BUCKET_ID": ""}, config=config).is_valid()
