"""Portal local com SQLite, dados fictícios e nenhuma integração externa. Use: python dev/iniciar.py"""

from config.settings.development import *

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
CSRF_TRUSTED_ORIGINS = []
DEV_DIR = BASE_DIR / ".tmp"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": DEV_DIR / "dev.sqlite3"}}
PRIVATE_ATTACHMENT_ROOT = DEV_DIR / "dev-anexos"
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "dev"}}
SESSION_COOKIE_NAME, CSRF_COOKIE_NAME = "dev_sessionid", "dev_csrftoken"

# Mesmas telas da produção, com o quadro ligado e o Planner desligado de fato, mesmo que o ambiente tenha credenciais.
PORTAL_BOARD_ENABLED = PORTAL_BOARD_WITH_PLANNER = True
MICROSOFT_GRAPH_APPROVED = PLANNER_ENABLED = PLANNER_SYNC_ENABLED = EMAIL_ENABLED = LDAP_ENABLED = False
PLANNER_OBSERVATIONS_ENABLED = GRAPH_DELEGATED_OAUTH_ENABLED = False
GRAPH_CLIENT_SECRET = GRAPH_TOKEN_ENCRYPTION_KEY = ""
NOTIFICATIONS_PROVIDER = "console"
TI_CONTACTS = ["Bruno Fictício", "Carla Fictícia", "Diana Fictícia"]
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.LocalBackend"]
LOGGING["loggers"] = {"apps.notifications": {"level": "ERROR"}}

_depois = MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1
MIDDLEWARE = [*MIDDLEWARE[:_depois], "dev.entrar.EntrarComo", *MIDDLEWARE[_depois:]]
