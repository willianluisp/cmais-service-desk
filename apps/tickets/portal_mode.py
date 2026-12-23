"""Chaves do atendimento no portal."""

from django.conf import settings


def portal_board_enabled():
    return bool(getattr(settings, "PORTAL_BOARD_ENABLED", False))


def planner_active():
    """O Planner continua em uso: sem o quadro, ou com o quadro no período em que os dois funcionam juntos."""
    return not portal_board_enabled() or bool(getattr(settings, "PORTAL_BOARD_WITH_PLANNER", True))


def planner_coexists():
    return portal_board_enabled() and planner_active()
