from django.urls import path

from . import board_views, lifecycle_views, observation_views, views

app_name = "tickets"
urlpatterns = [
    path('chamados/observacoes/resumos/', observation_views.summaries, name='observation-summaries'),
    path('chamados/<uuid:pk>/observacoes/', observation_views.observations, name='observations'),
    path('chamados/<uuid:pk>/excluir/', lifecycle_views.soft_delete, name='delete'),
    path('chamados/arquivados/', lifecycle_views.archived, name='archived'),
    path('chamados/<uuid:pk>/arquivar/', lifecycle_views.archive, name='archive'),
    path('chamados/<uuid:pk>/restaurar/', lifecycle_views.restore, name='restore'),
    path('chamados/<uuid:pk>/excluir-permanentemente/', lifecycle_views.permanent_delete, name='permanent-delete'),
    path("chamados/quadro/", board_views.board, name="board"),
    path("chamados/<uuid:pk>/mover/", board_views.move, {"column": ""}, name="move"),
    path("chamados/<uuid:pk>/mover/<str:column>/", board_views.move, name="move-to"),
    path("chamados/<uuid:pk>/atendimento/checklist/", board_views.checklist, name="checklist"),
    path("chamados/<uuid:pk>/atendimento/<str:action>/", board_views.act, name="act"),
    path("chamados/", views.ticket_list, name="list"),
    path("chamados/novo/", views.ticket_create, name="create"),
    path("chamados/novo/suporte/", views.ticket_create, {"standard": True}, name="standard-create"),
    path("chamados/<uuid:pk>/", views.ticket_detail, name="detail"),
    path("chamados/<uuid:pk>/anexos/<uuid:attachment_id>/", views.attachment_download,
         name="attachment"),
    path(
        "chamados/<uuid:pk>/anexos/<uuid:attachment_id>/visualizar/",
        views.attachment_preview,
        name="attachment-preview",
    ),
]
