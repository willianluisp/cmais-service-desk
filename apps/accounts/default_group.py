"""Grupo padrão (COLABORADOR) no primeiro vínculo com o AD, no modo ``LDAP_ROLE_SOURCE=portal``.

Regras:

* O grupo é buscado pelo nome (nunca por id) e nunca é criado aqui.
* Só é atribuído a quem não tem nenhum grupo nem permissão direta, não é superusuário nem
  ``is_staff`` e nunca teve grupos alterados por um administrador (auditoria do portal e
  histórico do admin do Django). Na dúvida, nada é atribuído.
* Cada conta recebe o grupo automaticamente no máximo uma vez (``DEFAULT_GROUP_ASSIGNED``);
  se depois um administrador tirar o grupo, ele não volta.
* O grupo é recusado se puder dar acesso elevado: nome de papel de TI/administração,
  permissões do Django, aprovação de formulários/chamados ou público de formulário sensível
  (os chamados sensíveis ficam visíveis a todo o grupo do público).
"""

import logging

from django.conf import settings
from django.contrib.admin.models import CHANGE, DELETION, LogEntry
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from .models import AccountAudit

logger = logging.getLogger(__name__)

DEFAULT_GROUP_NAME = "COLABORADOR"
PRIVILEGED_GROUP_NAMES = frozenset({"ADMIN_PORTAL", "TECNICO_TI", "SUPERVISOR_TI"})
ASSIGNED_ACTION = "DEFAULT_GROUP_ASSIGNED"
GROUP_MEMBERS_ACTION = "GROUP_MEMBERS_CHANGED"

ELIGIBLE = "ELEGIVEL"
REVIEW = "REVISAR"
STATUS = {
    ELIGIBLE: "sem grupos e sem sinal de alteração manual; recebe o grupo padrão",
    REVIEW: "sem grupos, mas houve edição de grupos no admin depois da criação da conta; "
            "pode ter sido remoção intencional (só com --only)",
    "INATIVA": "conta desativada no portal; nada é feito",
    "PRIVILEGIADA": "superusuário ou is_staff; nada é feito",
    "JA_TEM_GRUPOS": "já tem grupos; permissões mantidas",
    "PERMISSOES_DIRETAS": "tem permissões diretas; configuração manual mantida",
    "JA_ATRIBUIDO_ANTES": "já recebeu o grupo padrão antes; remoção posterior é respeitada",
    "GRUPOS_ALTERADOS": "um administrador já alterou os grupos desta conta; nada é restaurado",
}


class DefaultGroupUnavailable(Exception):
    """O grupo padrão não existe, é ambíguo ou daria acesso elevado."""


def enabled():
    return bool(
        settings.LDAP_ENABLED and getattr(settings, "LDAP_ROLE_SOURCE", "ad") == "portal"
        and getattr(settings, "LDAP_DEFAULT_GROUP_ENABLED", False)
    )


def resolve_default_group():
    """Devolve o grupo COLABORADOR, ou levanta ``DefaultGroupUnavailable`` com o motivo."""
    groups = list(Group.objects.filter(name__iexact=DEFAULT_GROUP_NAME).order_by("pk")[:2])
    if not groups:
        raise DefaultGroupUnavailable(f"grupo {DEFAULT_GROUP_NAME} não existe")
    if len(groups) > 1:
        raise DefaultGroupUnavailable(f"mais de um grupo com o nome {DEFAULT_GROUP_NAME}")
    group = groups[0]
    unsafe = elevated_access_reasons(group)
    if unsafe:
        raise DefaultGroupUnavailable(
            f"grupo {group.name} daria acesso elevado: " + "; ".join(unsafe)
        )
    return group


def elevated_access_reasons(group):
    from apps.custom_forms.models import FormDefinition
    from apps.tickets.models import Ticket

    reasons = []
    if group.name.strip().upper() in PRIVILEGED_GROUP_NAMES:
        reasons.append("nome de papel de TI ou administração")
    if group.permissions.exists():
        reasons.append("tem permissões do Django")
    if FormDefinition.objects.filter(approver_groups=group).exists():
        reasons.append("aprova formulários")
    if FormDefinition.objects.filter(is_sensitive=True, allowed_groups=group).exists():
        reasons.append("é público de formulário sensível")
    if Ticket.objects.filter(
        Q(approver_groups=group) | Q(is_sensitive=True, restricted_groups=group)
    ).exists():
        reasons.append("vê chamados sensíveis")
    return reasons


def _manual_group_changes(user):
    for changes in AccountAudit.objects.filter(
        target=user, action="USER_CHANGED",
    ).values_list("changes", flat=True):
        if isinstance(changes, dict) and ({"groups", "ADMIN_PORTAL"} & changes.keys()):
            return True
    return AccountAudit.objects.filter(target=user, action=GROUP_MEMBERS_ACTION).exists()


def _group_page_edited_since(user):
    """Edição na tela do grupo, depois da criação da conta, sem auditoria por pessoa.

    A tela do grupo passou a registrar quem entrou e quem saiu (``GROUP_MEMBERS_CHANGED``).
    Edições anteriores ao primeiro registro desses não dizem quem saiu: são ambíguas.
    """
    edits = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Group),
        action_flag__in=(CHANGE, DELETION), action_time__gte=user.date_joined,
    )
    audited_since = (
        AccountAudit.objects.filter(action=GROUP_MEMBERS_ACTION)
        .order_by("created_at").values_list("created_at", flat=True).first()
    )
    if audited_since is not None:
        edits = edits.filter(action_time__lt=audited_since)
    return edits.exists()


def eligibility(user):
    """Situação da conta para o grupo padrão (um código de ``STATUS``)."""
    if not user.is_active:
        return "INATIVA"
    if user.is_superuser or user.is_staff:
        return "PRIVILEGIADA"
    if user.groups.exists():
        return "JA_TEM_GRUPOS"
    if user.user_permissions.exists():
        return "PERMISSOES_DIRETAS"
    if AccountAudit.objects.filter(target=user, action=ASSIGNED_ACTION).exists():
        return "JA_ATRIBUIDO_ANTES"
    if _manual_group_changes(user):
        return "GRUPOS_ALTERADOS"
    if _group_page_edited_since(user):
        return REVIEW
    return ELIGIBLE


def assign(user, group, *, source):
    """Atribui o grupo e registra na auditoria. Chame dentro de transação, com a conta travada."""
    user.groups.add(group)
    AccountAudit.objects.create(actor=None, target=user, action=ASSIGNED_ACTION, changes={
        "group": group.name, "source": source,
    })
    for cache_name in ("_perm_cache", "_group_perm_cache", "_user_perm_cache"):
        user.__dict__.pop(cache_name, None)


def assign_on_first_link(user):
    """Chamado só quando o UserProfile é criado (primeiro vínculo com o AD). Nunca impede o login."""
    if not enabled():
        return False
    status = eligibility(user)
    if status != ELIGIBLE:
        logger.info("Grupo padrão não atribuído a %s: %s", user.username, status)
        return False
    try:
        group = resolve_default_group()
    except DefaultGroupUnavailable as exc:
        logger.warning("Grupo padrão não atribuído a %s: %s", user.username, exc)
        return False
    assign(user, group, source="first_ad_login")
    logger.info("Grupo %s atribuído a %s no primeiro acesso pelo AD", group.name, user.username)
    return True
