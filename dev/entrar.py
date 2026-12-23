"""Entra com uma conta fictícia, sem senha: http://localhost:8000/?como=diana"""

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.core.exceptions import MiddlewareNotUsed
from django.shortcuts import redirect

CONTAS = {
    "ana": "solicitante", "olga": "solicitante",
    "bruno": "técnico de TI", "carla": "técnica de TI", "diana": "supervisora de TI",
    "eva": "administradora do portal",
}


class EntrarComo:
    def __init__(self, get_response):
        if not settings.DEBUG:
            raise MiddlewareNotUsed
        self.get_response = get_response

    def __call__(self, request):
        nome = request.GET.get("como")
        if nome in CONTAS and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}:
            user = get_user_model().objects.get(username=nome)
            login(request, user, backend="apps.accounts.backends.LocalBackend")
            return redirect(request.path)
        return self.get_response(request)
