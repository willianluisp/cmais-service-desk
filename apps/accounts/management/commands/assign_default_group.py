"""Regulariza contas já vinculadas ao AD que ficaram sem grupo antes do grupo padrão automático.

Sem ``--apply`` é só prévia (não altera nada). Para aplicar é preciso ``--apply`` e digitar
APLICAR (ou ``--yes`` em execução não interativa). Contas ``REVISAR`` só recebem o grupo se
forem nomeadas em ``--only``, depois de a TI conferir que ninguém tirou o grupo de propósito.
"""

from collections import Counter

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts import default_group
from apps.accounts.models import UserProfile

CONFIRMATION = "APLICAR"


class Command(BaseCommand):
    help = ("Prévia (padrão) ou aplicação do grupo COLABORADOR para contas vinculadas ao AD "
            "que estão sem nenhum grupo. Nunca restaura grupos removidos por um administrador.")

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Aplica (sem isso é só prévia).")
        parser.add_argument("--yes", action="store_true",
                            help=f"Dispensa digitar {CONFIRMATION} (execução não interativa).")
        parser.add_argument("--only", action="append", default=[], metavar="LOGIN",
                            help="Limita a estes logins (pode repetir ou separar por vírgula). "
                                 "Necessário para contas REVISAR.")

    def handle(self, *args, **options):
        if not settings.LDAP_ENABLED or getattr(settings, "LDAP_ROLE_SOURCE", "ad") != "portal":
            raise CommandError("Disponível só com LDAP_ENABLED e LDAP_ROLE_SOURCE=portal.")
        only = {name.strip().casefold() for value in options["only"] for name in value.split(",")
                if name.strip()}
        try:
            group = default_group.resolve_default_group()
            self.stdout.write(f"Grupo padrão: {group.name} (ok)")
        except default_group.DefaultGroupUnavailable as exc:
            group = None
            self.stdout.write(f"Grupo padrão indisponível: {exc}")

        rows = self._rows(only)
        counts = Counter(status for _, status in rows)
        for user, status in rows:
            self.stdout.write(f"{status:<19} {user.username}")
        self.stdout.write("")
        for status, description in default_group.STATUS.items():
            if counts[status]:
                self.stdout.write(f"{counts[status]:>4}  {status}: {description}")
        if only:
            missing = only - {user.username.casefold() for user, _ in rows}
            for name in sorted(missing):
                self.stdout.write(f"   -  {name}: não encontrada entre as contas vinculadas ao AD")

        targets = [user for user, status in rows if self._selected(status, user, only)]
        if not options["apply"]:
            self.stdout.write(f"\nPrévia: {len(targets)} conta(s) receberiam o grupo. Nada foi alterado.")
            return
        if group is None:
            raise CommandError("Grupo padrão indisponível; nada foi alterado.")
        if not targets:
            self.stdout.write("Nenhuma conta para regularizar. Nada foi alterado.")
            return
        if not options["yes"]:
            answer = input(f"\nDigite {CONFIRMATION} para colocar {len(targets)} conta(s) em {group.name}: ")
            if answer.strip() != CONFIRMATION:
                raise CommandError("Confirmação não recebida; nada foi alterado.")
        assigned = 0
        for user in targets:
            try:
                assigned += self._apply(user.pk, only)
            except default_group.DefaultGroupUnavailable as exc:
                raise CommandError(f"Interrompido ({exc}); {assigned} conta(s) já regularizadas.") from None
        self.stdout.write(f"{assigned} conta(s) colocadas em {group.name}; {len(targets) - assigned} ignorada(s) "
                          "porque mudaram durante a execução.")

    def _rows(self, only):
        linked = UserProfile.objects.values("user_id")
        users = get_user_model().objects.filter(pk__in=linked).order_by("username")
        return [(user, default_group.eligibility(user)) for user in users
                if not only or user.username.casefold() in only]

    @staticmethod
    def _selected(status, user, only):
        if status == default_group.ELIGIBLE:
            return True
        return status == default_group.REVIEW and user.username.casefold() in only

    def _apply(self, user_id, only):
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().filter(pk=user_id).first()
            if user is None or not self._selected(default_group.eligibility(user), user, only):
                return False
            # O grupo é conferido de novo dentro da transação (pode ter mudado na prévia).
            default_group.assign(user, default_group.resolve_default_group(), source="regularization")
            return True
