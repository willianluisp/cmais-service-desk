from django.db.models import Q

from apps.accounts.permissions import is_portal_admin

from .portal_mode import portal_board_enabled

TI_GROUPS = ("TECNICO_TI", "SUPERVISOR_TI", "ADMIN_PORTAL")
MANAGER_GROUPS = ("SUPERVISOR_TI", "ADMIN_PORTAL")


def is_ti(user):
    return user.is_authenticated and user.is_active and user.groups.filter(name__in=TI_GROUPS).exists()


def is_manager(user):
    return (
        user.is_authenticated and user.is_active
        and user.groups.filter(name__in=MANAGER_GROUPS).exists()
    )


def can_attend(user):
    """Atender (triar, trocar responsável, mudar estado) é da TI, e só com o quadro ligado."""
    return portal_board_enabled() and is_ti(user)


def sees_all_tickets(user):
    return is_portal_admin(user) or can_attend(user)


def visible_tickets(user, queryset):
    queryset = queryset.filter(archived_at__isnull=True).filter(
        Q(planner_deleted_at__isnull=True) | Q(archive_reason='RESTORED_PLANNER_DELETED')
    )
    return authorized_tickets(user, queryset)


def authorized_tickets(user, queryset):
    """Row-level policy also used by archive/maintenance routes."""
    if not user.is_authenticated or not user.is_active:
        return queryset.none()
    # Portal administrators have read-only visibility through the same detail,
    # history and attachment endpoints. With the portal board on, the whole TI team
    # reads ordinary tickets; everyone else follows what they requested or opened.
    ordinary = Q(is_sensitive=False)
    if not sees_all_tickets(user):
        ordinary &= Q(requester=user) | Q(opened_by=user)
    # Legacy approval groups retain access only; approval is no longer a workflow.
    sensitive = Q(is_sensitive=True) & (Q(restricted_groups__in=user.groups.all())
                                      | Q(approver_groups__in=user.groups.all()))
    allowed_ids = queryset.model.objects.filter(ordinary | sensitive).values("pk")
    return queryset.filter(pk__in=allowed_ids)
