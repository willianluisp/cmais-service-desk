"""Pessoas, empresas, formulários e chamados inventados, com um exemplo de cada situação da tela."""

import struct
import zlib

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.accounts.models import LocalAccount
from apps.custom_forms.models import FormDefinition
from apps.custom_forms.presets import get_cmais_presets
from apps.sectors.models import Company, Sector
from apps.tickets import attendance
from apps.tickets.services import create_ticket


def _pessoa(login, grupo=None, **extra):
    user = User(username=login, email=f"{login}@example.test", first_name=login.title(), last_name="Fictícia", **extra)
    user.set_unusable_password()  # a entrada é por ?como=, ver dev/entrar.py
    user.save()
    if grupo:
        user.groups.add(Group.objects.get_or_create(name=grupo)[0])
    LocalAccount.objects.update_or_create(user=user, defaults={"must_change_password": False})
    return user


def _imagem():
    def bloco(tipo, dados):
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados))

    linhas = (b"\0" + b"\x9b\xbc\xe0" * 80) * 50
    return (b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", struct.pack(">IIBBBBB", 80, 50, 8, 2, 0, 0, 0))
            + bloco(b"IDAT", zlib.compress(linhas)) + bloco(b"IEND", b""))


def criar():
    if User.objects.exists():
        return
    ana, olga = _pessoa("ana"), _pessoa("olga")
    bruno, carla = _pessoa("bruno", "TECNICO_TI"), _pessoa("carla", "TECNICO_TI")
    diana = _pessoa("diana", "SUPERVISOR_TI")
    _pessoa("eva", "ADMIN_PORTAL", is_staff=True, is_superuser=True)
    locais = {
        ana: (Company.objects.create(name="Empresa Fictícia"), Sector.objects.get_or_create(name="Financeiro")[0]),
        olga: (Company.objects.create(name="Outra Empresa Fictícia com Nome Comprido Ltda"),
               Sector.objects.get_or_create(name="Recursos Humanos")[0]),
    }
    for ordem, modelo in enumerate(get_cmais_presets()):
        publicado = {"title": modelo["title"], "description": modelo["description"], "icon": modelo["icon"],
                     "display_order": ordem, "version": 1, "fields": modelo["fields"], "is_sensitive": False,
                     "default_priority": "NORMAL"}
        FormDefinition.objects.create(
            title=modelo["title"], description=modelo["description"], icon=modelo["icon"], fields=modelo["fields"],
            provision_key=modelo["provision_key"], status="PUBLISHED", published_version=1,
            published_snapshot=publicado, display_order=ordem)

    def abrir(quem, assunto, local, prioridade="NORMAL", **extra):
        empresa, setor = locais[quem]
        return create_ticket(actor=quem, title=assunto, description=f"Descrição fictícia: {assunto.lower()}.",
                             priority=prioridade, company=empresa, sector=setor, service_location=local, impact="SETOR",
                             **extra).pk

    def triar(quem, chamado, responsavel, proxima, prioridade="NORMAL"):
        attendance.triage(actor=quem, ticket_id=chamado, priority=prioridade, assignee=responsavel, next_action=proxima)

    abrir(olga, "Monitor piscando", "Remoto")
    abrir(ana, "Sem acesso ao sistema fiscal", "Sala 3", "CRITICA")

    chamado = abrir(ana, "Impressora do financeiro não aparece", "Sala 12",
                    attachments=[SimpleUploadedFile("erro.png", _imagem(), "image/png")])
    triar(bruno, chamado, bruno, "Reinstalar a fila de impressão.", "ALTA")
    attendance.message(actor=bruno, ticket_id=chamado, body="Pode reiniciar o computador e me dizer se a impressora volta?")
    attendance.message(actor=ana, ticket_id=chamado, body="Reiniciei e continua sem aparecer.")
    attendance.transfer(actor=bruno, ticket_id=chamado, assignee=carla, reason="Fim do turno.",
                        next_action="Trocar o cabo de rede da impressora.")

    chamado = abrir(olga, "Notebook novo para o setor", "Sala 5")
    triar(carla, chamado, diana, "Pedir orçamento.", "BAIXA")
    attendance.wait(actor=diana, ticket_id=chamado, waiting_for="Orçamento do fornecedor")

    chamado = abrir(ana, "Teams sem som", "Remoto")
    triar(carla, chamado, carla, "Conferir o driver.")
    attendance.close(actor=carla, ticket_id=chamado, kind="SOLUCAO", note="Driver de áudio atualizado.")
    attendance.request_reopen(actor=ana, ticket_id=chamado, reason="O som sumiu de novo.")

    chamado = abrir(olga, "Teclado com falha", "Sala 2")
    attendance.dismiss(actor=bruno, ticket_id=chamado, kind="DUPLICADO", note="Mesmo caso de outro chamado.")
