from unittest import mock

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


@pytest.fixture
def usuario(django_user_model):
    return django_user_model.objects.create_user("annie.loren", email="annie@example.test", password="x")


def entrar(client, usuario, retorno=None, erro=None):
    with mock.patch("apps.notifications.recipients.marca", return_value=retorno, side_effect=erro):
        client.force_login(usuario)
    return client.get(reverse("home")).content.decode()


def tem_as_tres_marcas(html):
    return all(f'alt="{marca}"' in html for marca in (
        "C+ Contabilidade", "C+ Soluções Contábeis", "Astax Consultoria Tributária"))


def test_quem_esta_no_grupo_da_solucoes_ve_as_tres_marcas(client, usuario):
    html = entrar(client, usuario, "solucoes")
    assert tem_as_tres_marcas(html)
    assert client.session["portal_marca"] == "solucoes"


def test_os_demais_veem_as_tres_marcas(client, usuario):
    assert tem_as_tres_marcas(entrar(client, usuario, "cmais"))


def test_falha_ao_consultar_o_ad_nao_impede_o_login_e_fica_a_cmais(client, usuario):
    html = entrar(client, usuario, erro=RuntimeError("AD"))
    assert tem_as_tres_marcas(html)
    assert client.session["portal_marca"] == "cmais"


def test_antes_do_login_aparecem_as_tres_marcas(client):
    html = client.get(reverse("login")).content.decode()
    assert tem_as_tres_marcas(html)


@pytest.mark.parametrize("nomes", [[], ["Bruno Fictício", " Carla "]])
def test_esqueci_a_senha_mostra_quem_chamar_na_ti(client, settings, nomes):
    settings.TI_CONTACTS = nomes
    html = client.get(reverse("password_reset")).content.decode()
    assert "Chame a TI no Teams" in html
    assert ("ti-contacts" in html) == bool(nomes)
    assert all(nome.strip() in html for nome in nomes)
