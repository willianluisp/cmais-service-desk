"""Grupo padrão COLABORADOR no primeiro vínculo com o AD (modo LDAP_ROLE_SOURCE=portal)."""

import logging
import threading
import uuid
from io import StringIO
from unittest.mock import patch
from uuid import UUID

import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.db import close_old_connections, connection
from django.utils import timezone

from apps.accounts import default_group
from apps.accounts.backends import ActiveDirectoryBackend, PortalRolesDirectoryBackend
from apps.accounts.directory import DirectoryIdentity, identity_from_attributes
from apps.accounts.models import AccountAudit, LocalAccount, UserProfile
from apps.custom_forms.models import FormDefinition
from apps.custom_forms.services import available_forms, publish_form
from apps.tickets.services import create_ticket
from config.ldap import build_ldap_settings
from tests.test_ldap_configuration import fake_dependencies
from tests.test_ldap_portal_roles import (  # noqa: F401 (fixtures)
    USUARIOS,
    ad_attributes,
    portal_environment,
    portal_settings,
)

GUID = UUID("0b6f1e3a-1c2d-4e5f-8a9b-0c1d2e3f4a5b")
OU = f"OU=DP,{USUARIOS}"


def ident(login="ana.silva", guid=GUID, ou=OU):
    return identity_from_attributes(
        ad_attributes(login, guid=guid), f"CN={login},{ou}", (), require_roles=False,
    )


def assigned_audits(user=None):
    rows = AccountAudit.objects.filter(action=default_group.ASSIGNED_ACTION)
    return rows.filter(target=user) if user is not None else rows


def group_names(user):
    return set(user.groups.values_list("name", flat=True))


@pytest.fixture
def on(portal_settings):  # noqa: F811
    portal_settings.LDAP_AUTO_CREATE_BASE = USUARIOS
    portal_settings.LDAP_DEFAULT_GROUP_ENABLED = True
    return portal_settings


@pytest.fixture
def colaborador(db):
    return Group.objects.create(name="COLABORADOR")


def old_group_page_edit(django_user_model):
    """Edição na tela do grupo de antes da auditoria por pessoa (não diz quem saiu)."""
    editor = django_user_model.objects.create_user("editor.antigo")
    LogEntry.objects.create(user=editor, content_type=ContentType.objects.get_for_model(Group), object_id="1",
                            object_repr="COLABORADOR", action_flag=CHANGE, change_message="[]")


def field():
    return {"id": str(uuid.uuid4()), "type": "short_text", "label": "Pergunta fictícia", "required": True,
            "default": "", "options": [], "help_text": "", "placeholder": ""}


def published(title, groups, *, sensitive=False):
    admin = Group.objects.get_or_create(name="ADMIN_PORTAL")[0]
    actor = admin.user_set.first()
    if actor is None:
        from django.contrib.auth import get_user_model

        actor = get_user_model().objects.create_user("forms.admin.ficticio")
        actor.groups.add(admin)
    form = FormDefinition.objects.create(title=title, fields=[field()], is_sensitive=sensitive,
                                         draft_audience=[group.pk for group in groups])
    publish_form(actor=actor, form_id=form.pk, revision=form.revision)
    form.refresh_from_db()
    return form


# ---------- primeiro acesso ----------

@pytest.mark.django_db
def test_first_login_of_auto_created_account_joins_colaborador_and_sees_its_forms(on, colaborador):
    for_colaborador = published("Formulário do colaborador", [colaborador])
    other = Group.objects.create(name="Fiscal fictício")
    for_other = published("Formulário de outro grupo", [other])
    sensitive_other = published("Sensível de outro grupo", [other], sensitive=True)
    public = published("Formulário aberto", [])

    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))

    assert group_names(user) == {"COLABORADOR"}
    assert not user.is_staff and not user.is_superuser and not user.user_permissions.exists()
    audit = assigned_audits(user).get()
    assert audit.actor is None and audit.changes == {"group": "COLABORADOR", "source": "first_ad_login"}
    visible = set(available_forms(user).values_list("pk", flat=True))
    assert {for_colaborador.pk, public.pk} <= visible
    assert for_other.pk not in visible and sensitive_other.pk not in visible


@pytest.mark.django_db
def test_first_ad_link_of_account_registered_by_admin_without_groups(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva", password="Temporaria-123!")
    LocalAccount.objects.create(user=user, must_change_password=True)

    linked = PortalRolesDirectoryBackend().link(ident("ana.silva"))

    assert linked.pk == user.pk and group_names(linked) == {"COLABORADOR"}
    assert assigned_audits(user).count() == 1


@pytest.mark.django_db
def test_user_profile_creation_is_the_only_trigger(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva")
    UserProfile.objects.create(user=user, object_guid=GUID, sam_account_name="ana.silva",
                               distinguished_name=f"CN=ana.silva,{OU}", last_verified_at=timezone.now())
    # Já vinculada (ex.: entrou antes desta melhoria): login e revalidação não mexem em grupos.
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert not user.groups.exists() and not assigned_audits().exists()


# ---------- permissões existentes ----------

@pytest.mark.django_db
def test_existing_colaborador_member_stays_once(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva")
    user.groups.add(colaborador)
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert list(user.groups.values_list("name", flat=True)) == ["COLABORADOR"]
    assert not assigned_audits().exists()


@pytest.mark.django_db
@pytest.mark.parametrize("names", [
    ["SUPERVISOR_TI"], ["ADMIN_PORTAL"], ["TECNICO_TI"], ["Fiscal fictício"], ["SUPERVISOR_TI", "Fiscal fictício"],
])
def test_users_with_any_group_keep_exactly_their_groups(on, colaborador, django_user_model, names):
    user = django_user_model.objects.create_user("ana.silva")
    user.groups.add(*[Group.objects.get_or_create(name=name)[0] for name in names])
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert group_names(user) == set(names)
    assert not assigned_audits().exists()


@pytest.mark.django_db
@pytest.mark.parametrize("flags", [{"is_staff": True}, {"is_superuser": True, "is_staff": True}])
def test_privileged_accounts_are_untouched(on, colaborador, django_user_model, flags):
    user = django_user_model.objects.create_user("ana.silva", **flags)
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert not user.groups.exists() and not assigned_audits().exists()


@pytest.mark.django_db
def test_direct_permissions_count_as_manual_configuration(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva")
    user.user_permissions.add(Permission.objects.first())
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert not user.groups.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("action,changes", [
    ("USER_CHANGED", {"groups": {"before": [7], "after": []}}),
    ("USER_CHANGED", {"ADMIN_PORTAL": {"before": True, "after": False}}),
    (default_group.GROUP_MEMBERS_ACTION, {"group": "COLABORADOR", "change": "removed"}),
])
def test_manual_group_changes_before_first_login_are_respected(on, colaborador, django_user_model,
                                                               action, changes):
    user = django_user_model.objects.create_user("ana.silva")
    AccountAudit.objects.create(actor=None, target=user, action=action, changes=changes)
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert not user.groups.exists() and not assigned_audits().exists()


@pytest.mark.django_db
def test_unrelated_user_changes_do_not_block(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva")
    AccountAudit.objects.create(target=user, action="USER_CHANGED",
                                changes={"first_name": {"before": "A", "after": "Ana"}})
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert group_names(user) == {"COLABORADOR"}


@pytest.mark.django_db
def test_old_group_page_edits_make_existing_accounts_ambiguous(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva")
    old_group_page_edit(django_user_model)
    PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert not user.groups.exists()
    assert default_group.eligibility(user) == default_group.REVIEW


# ---------- removidos, bloqueados, repetidos ----------

@pytest.mark.django_db
def test_removed_default_group_is_never_restored(on, colaborador):
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    user.groups.remove(colaborador)  # mesmo sem auditoria (ex.: shell), não volta
    for _ in range(3):
        again = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert again.pk == user.pk and not again.groups.exists()
    assert assigned_audits().count() == 1
    assert default_group.eligibility(again) == "JA_ATRIBUIDO_ANTES"


@pytest.mark.django_db
def test_manual_change_after_first_login_is_kept_on_next_logins(on, colaborador):
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    fiscal = Group.objects.create(name="Fiscal fictício")
    user.groups.set([fiscal])
    PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert group_names(user) == {"Fiscal fictício"}


@pytest.mark.django_db
def test_repeated_logins_are_idempotent(on, colaborador, django_user_model):
    for _ in range(3):
        user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert django_user_model.objects.count() == 1 and UserProfile.objects.count() == 1
    assert user.groups.count() == 1 and assigned_audits().count() == 1


@pytest.mark.django_db
def test_disabled_portal_account_gets_nothing(on, colaborador, django_user_model):
    user = django_user_model.objects.create_user("ana.silva", is_active=False)
    with pytest.raises(PermissionDenied):
        PortalRolesDirectoryBackend().link(ident("ana.silva"))
    assert not user.groups.exists() and not UserProfile.objects.exists()
    assert default_group.eligibility(user) == "INATIVA"


@pytest.mark.django_db
def test_disabled_ad_account_is_rejected_before_any_account_exists(on, colaborador, django_user_model):
    with pytest.raises(PermissionDenied):
        identity_from_attributes(ad_attributes("claudia.borges", flags="514"),
                                 f"CN=claudia.borges,{OU}", (), require_roles=False)
    assert not django_user_model.objects.exists()


@pytest.mark.django_db
def test_account_outside_auto_create_ou_is_still_denied(on, colaborador, django_user_model):
    with pytest.raises(PermissionDenied):
        PortalRolesDirectoryBackend().link(ident("svc.chamados", ou="OU=Servico,OU=CMAIS,DC=example,DC=invalid"))
    assert not django_user_model.objects.exists()


@pytest.mark.django_db
def test_authenticate_failure_rolls_back_the_assignment(on, colaborador, django_user_model):
    backend = PortalRolesDirectoryBackend()

    def fail_after_link(request, username, password):
        backend.link(ident(username))
        raise PermissionDenied

    with patch.object(backend, "_authenticate_directory", side_effect=fail_after_link):
        assert backend.authenticate(None, username="claudia.borges", password="x") is None
    assert not django_user_model.objects.exists() and not assigned_audits().exists()


# ---------- grupo ausente, ambíguo ou perigoso ----------

@pytest.mark.django_db
def test_missing_group_is_not_created_and_login_still_works(on, caplog):
    with caplog.at_level(logging.WARNING, logger="apps.accounts.default_group"):
        user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert user.is_active and not user.groups.exists()
    assert not Group.objects.filter(name__iexact="COLABORADOR").exists()
    assert "não existe" in caplog.text
    # Criado depois o grupo, o próximo login não atribui (só o primeiro vínculo atribui);
    # a regularização é o caminho para essa conta.
    Group.objects.create(name="COLABORADOR")
    PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert not user.groups.exists()
    assert default_group.eligibility(user) == default_group.ELIGIBLE


@pytest.mark.django_db
def test_group_name_is_case_insensitive_without_fixed_ids(on):
    group = Group.objects.create(name="Colaborador")
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert list(user.groups.all()) == [group]


@pytest.mark.django_db
def test_ambiguous_group_names_assign_nothing(on):
    Group.objects.create(name="COLABORADOR")
    Group.objects.create(name="Colaborador")
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert not user.groups.exists()


@pytest.mark.django_db
def test_group_with_django_permissions_is_refused(on, colaborador):
    colaborador.permissions.add(Permission.objects.get(codename="change_user"))
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert not user.groups.exists()


@pytest.mark.django_db
def test_group_in_sensitive_form_audience_is_refused(on, colaborador):
    published("Sensível do colaborador", [colaborador], sensitive=True)
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert not user.groups.exists()
    with pytest.raises(default_group.DefaultGroupUnavailable, match="formulário sensível"):
        default_group.resolve_default_group()


@pytest.mark.django_db
def test_group_that_approves_or_sees_sensitive_tickets_is_refused(on, colaborador, django_user_model):
    form = FormDefinition.objects.create(title="Legado", fields=[field()])
    form.approver_groups.add(colaborador)
    with pytest.raises(default_group.DefaultGroupUnavailable, match="aprova"):
        default_group.resolve_default_group()
    form.approver_groups.clear()
    requester = django_user_model.objects.create_user("solicitante.ficticio")
    create_ticket(actor=requester, title="Sensível", description="x", priority="NORMAL",
                  is_sensitive=True, restricted_group_ids=[colaborador.pk])
    with pytest.raises(default_group.DefaultGroupUnavailable, match="chamados sensíveis"):
        default_group.resolve_default_group()


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(default_group.PRIVILEGED_GROUP_NAMES))
def test_privileged_role_names_can_never_be_the_default(on, name):
    group = Group.objects.create(name=name)
    assert default_group.elevated_access_reasons(group)


# ---------- configuração e modo "ad" ----------

@pytest.mark.django_db
def test_feature_switch_off_assigns_nothing(on, colaborador):
    on.LDAP_DEFAULT_GROUP_ENABLED = False
    user = PortalRolesDirectoryBackend().link(ident("claudia.borges"))
    assert not user.groups.exists()


def test_configuration_defaults(portal_environment):  # noqa: F811
    assert build_ldap_settings(portal_environment, dependencies=fake_dependencies())["LDAP_DEFAULT_GROUP_ENABLED"] is True
    portal_environment["LDAP_DEFAULT_GROUP_ENABLED"] = "false"
    assert build_ldap_settings(portal_environment, dependencies=fake_dependencies())["LDAP_DEFAULT_GROUP_ENABLED"] is False
    assert build_ldap_settings({"LDAP_ENABLED": "false"}).get("LDAP_DEFAULT_GROUP_ENABLED") is None


def test_ad_mode_never_enables_default_group(portal_environment):  # noqa: F811
    environment = {**portal_environment, "LDAP_ROLE_SOURCE": "ad", "LDAP_DEFAULT_GROUP_ENABLED": "true",
                   "AUTH_LDAP_GROUP_SEARCH_BASE": "OU=Grupos,DC=example,DC=invalid",
                   "LDAP_GROUP_TECNICO_TI_DN": "CN=TI,DC=example,DC=invalid"}
    assert build_ldap_settings(environment, dependencies=fake_dependencies())["LDAP_DEFAULT_GROUP_ENABLED"] is False


@pytest.mark.django_db
def test_ad_mode_provisioning_is_unchanged(settings, colaborador):
    settings.LDAP_ENABLED = True
    settings.LDAP_ROLE_SOURCE = "ad"
    settings.LDAP_DEFAULT_GROUP_ENABLED = True
    identity = DirectoryIdentity(
        object_guid=GUID, sam_account_name="ana.silva", user_principal_name="", display_name="",
        department="", distinguished_name=f"CN=ana.silva,{OU}", first_name="Ana", last_name="Silva",
        email="", roles=frozenset({"TECNICO_TI"}),
    )
    user = ActiveDirectoryBackend().provision(identity)
    assert group_names(user) == {"TECNICO_TI"} and not assigned_audits().exists()


# ---------- tela de grupos registra entradas e saídas ----------

def portal_manager(client, django_user_model):
    manager = django_user_model.objects.create_user("willian.pedroso")
    manager.groups.add(Group.objects.get_or_create(name="ADMIN_PORTAL")[0])
    LocalAccount.objects.create(user=manager, must_change_password=False)
    client.force_login(manager)
    return manager


@pytest.mark.django_db
def test_group_page_records_removals_so_they_are_not_undone(client, colaborador, django_user_model):
    manager = portal_manager(client, django_user_model)
    person = django_user_model.objects.create_user("ana.silva")
    colaborador.user_set.add(person)

    response = client.post(f"/admin/auth/group/{colaborador.pk}/change/",
                           {"name": "COLABORADOR", "users": [], "_save": "Save"})

    assert response.status_code == 302 and response["Location"] == "/admin/auth/group/"
    audit = AccountAudit.objects.get(action=default_group.GROUP_MEMBERS_ACTION, target=person)
    assert audit.actor == manager and audit.changes == {"group": "COLABORADOR", "change": "removed"}
    assert default_group.eligibility(person) == "GRUPOS_ALTERADOS"
    # O registro por pessoa encerra a ambiguidade das edições pela tela do grupo daqui em diante.
    newcomer = django_user_model.objects.create_user("bruno.costa")
    assert default_group.eligibility(newcomer) == default_group.ELIGIBLE


@pytest.mark.django_db
def test_group_deletion_records_members(client, django_user_model):
    portal_manager(client, django_user_model)
    person = django_user_model.objects.create_user("ana.silva")
    group = Group.objects.create(name="Temporário fictício")
    group.user_set.add(person)
    assert client.post(f"/admin/auth/group/{group.pk}/delete/", {"post": "yes"}).status_code == 302
    assert AccountAudit.objects.get(target=person, action=default_group.GROUP_MEMBERS_ACTION).changes == {
        "group": "Temporário fictício", "change": "removed"}


# ---------- regularização ----------

def linked_user(django_user_model, login, guid=None, **extra):
    user = django_user_model.objects.create_user(login, **extra)
    UserProfile.objects.create(user=user, object_guid=guid or uuid.uuid4(), sam_account_name=login,
                               distinguished_name=f"CN={login},{OU}", last_verified_at=timezone.now())
    return user


@pytest.fixture
def population(on, colaborador, django_user_model):
    users = {
        "elegivel": linked_user(django_user_model, "ana.silva"),
        "supervisor": linked_user(django_user_model, "sup.ficticio"),
        "inativa": linked_user(django_user_model, "inativa.ficticia", is_active=False),
        "removida": linked_user(django_user_model, "removida.ficticia"),
        "ja_atribuida": linked_user(django_user_model, "ja.atribuida"),
        "staff": linked_user(django_user_model, "staff.ficticio", is_staff=True),
    }
    users["supervisor"].groups.add(Group.objects.get_or_create(name="SUPERVISOR_TI")[0])
    AccountAudit.objects.create(target=users["removida"], action="USER_CHANGED",
                                changes={"groups": {"before": [colaborador.pk], "after": []}})
    AccountAudit.objects.create(target=users["ja_atribuida"], action=default_group.ASSIGNED_ACTION,
                                changes={"group": "COLABORADOR", "source": "first_ad_login"})
    django_user_model.objects.create_user("sem.vinculo")  # sem UserProfile: fica para o primeiro login
    return users


def run(*args):
    out = StringIO()
    call_command("assign_default_group", *args, stdout=out)
    return out.getvalue()


def members():
    return set(Group.objects.get(name="COLABORADOR").user_set.values_list("username", flat=True))


@pytest.mark.django_db
def test_regularization_preview_is_default_and_changes_nothing(population):
    output = run()
    assert "ELEGIVEL            ana.silva" in output
    assert "JA_TEM_GRUPOS       sup.ficticio" in output
    assert "INATIVA             inativa.ficticia" in output
    assert "GRUPOS_ALTERADOS    removida.ficticia" in output
    assert "JA_ATRIBUIDO_ANTES  ja.atribuida" in output
    assert "PRIVILEGIADA        staff.ficticio" in output
    assert "sem.vinculo" not in output
    assert "Prévia: 1 conta(s)" in output and "Nada foi alterado" in output
    assert members() == set()


@pytest.mark.django_db
def test_regularization_requires_typed_confirmation(population):
    with patch("builtins.input", return_value="sim"), pytest.raises(CommandError, match="Confirmação"):
        run("--apply")
    assert members() == set()
    with patch("builtins.input", return_value="APLICAR"):
        assert "1 conta(s) colocadas" in run("--apply")
    assert members() == {"ana.silva"}


@pytest.mark.django_db
def test_regularization_applies_only_to_eligible_and_is_idempotent(population):
    run("--apply", "--yes")
    assert members() == {"ana.silva"}
    assert group_names(population["supervisor"]) == {"SUPERVISOR_TI"}
    assert assigned_audits(population["elegivel"]).get().changes["source"] == "regularization"
    assert "Nenhuma conta para regularizar" in run("--apply", "--yes")
    assert assigned_audits(population["elegivel"]).count() == 1


@pytest.mark.django_db
def test_ambiguous_accounts_need_explicit_only(population, django_user_model):
    old_group_page_edit(django_user_model)
    assert "REVISAR             ana.silva" in run()
    run("--apply", "--yes")
    assert members() == set()
    run("--apply", "--yes", "--only", "ana.silva,removida.ficticia")
    assert members() == {"ana.silva"}  # GRUPOS_ALTERADOS nunca é restaurada, nem com --only


@pytest.mark.django_db
def test_regularization_without_group_changes_nothing(population):
    Group.objects.filter(name="COLABORADOR").delete()
    assert "Grupo padrão indisponível" in run()
    with pytest.raises(CommandError, match="indisponível"):
        run("--apply", "--yes")
    assert not Group.objects.filter(name__iexact="COLABORADOR").exists()


@pytest.mark.django_db
def test_regularization_requires_portal_mode(settings):
    settings.LDAP_ENABLED = False
    with pytest.raises(CommandError, match="LDAP_ROLE_SOURCE=portal"):
        run()


# ---------- concorrência real (PostgreSQL descartável) ----------

@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("pre_registered", [False, True])
def test_simultaneous_first_logins_assign_once(on, colaborador, django_user_model, pre_registered):
    if connection.vendor != "postgresql":
        pytest.skip("Concorrência real exige PostgreSQL descartável")
    if pre_registered:
        django_user_model.objects.create_user("claudia.borges")
    barrier = threading.Barrier(4)
    results = []

    def attempt():
        close_old_connections()
        try:
            barrier.wait()
            # Mesmo caminho do login: authenticate() trata conflitos e devolve None.
            backend = PortalRolesDirectoryBackend()
            with patch.object(backend, "_authenticate_directory",
                              side_effect=lambda request, username, password: backend.link(ident(username))):
                results.append(backend.authenticate(None, username="claudia.borges", password="x"))
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert any(result is not None for result in results)
    user = django_user_model.objects.get(username__iexact="claudia.borges")
    assert django_user_model.objects.count() == 1 and UserProfile.objects.count() == 1
    assert group_names(user) == {"COLABORADOR"} and assigned_audits().count() == 1
    # Depois da corrida, um login normal segue funcionando e não reatribui.
    assert PortalRolesDirectoryBackend().link(ident("claudia.borges")).pk == user.pk
    assert assigned_audits().count() == 1
