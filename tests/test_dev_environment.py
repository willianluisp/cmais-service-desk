"""O ambiente fictício de dev/ não pode chegar à produção nem abrir acesso fora do computador local."""

from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import MiddlewareNotUsed
from django.urls import reverse

from apps.tickets.models import Ticket

ROOT = Path(__file__).resolve().parents[1]


def test_dev_folder_stays_out_of_the_image_and_production_settings():
    assert "dev" in (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for name in ("base", "production", "development", "build"):
        assert "dev.entrar" not in (ROOT / "config/settings" / f"{name}.py").read_text(encoding="utf-8")


def test_quick_login_is_disabled_without_debug(settings):
    from dev.entrar import EntrarComo

    settings.DEBUG = False
    with pytest.raises(MiddlewareNotUsed):
        EntrarComo(lambda request: None)


@pytest.mark.django_db
def test_fictional_data_fills_every_screen_state(client, settings, tmp_path):
    from dev.dados import criar

    settings.PRIVATE_ATTACHMENT_ROOT = tmp_path
    settings.PORTAL_BOARD_ENABLED = True
    settings.DEBUG = True
    criar()
    criar()  # repetir não duplica
    assert Ticket.objects.count() == 6
    assert {Ticket.portal_status_for(status) for status in Ticket.objects.values_list("status", flat=True)} == set(
        Ticket.PORTAL_STATUS_GROUPS)
    assert all(user.email.endswith("@example.test") and not user.has_usable_password()
               for user in get_user_model().objects.all())
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, "dev.entrar.EntrarComo"]
    board = reverse("tickets:board")
    client.get(board + "?como=diana", REMOTE_ADDR="192.0.2.1")
    assert "_auth_user_id" not in client.session
    assert client.get("/login/?como=diana").status_code == 302
    assert client.get(board).status_code == 200
