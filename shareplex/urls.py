from django.urls import path

from . import views

urlpatterns = [
    path('', views.inicio, name='shareplex_inicio'),
    path('central/<int:pk>/', views.ver_central, name='shareplex_central'),
    path('central/<int:pk>/consultar/', views.consultar_ahora, name='shareplex_consultar'),
    path('central/<int:pk>/consultar/<path:destino>/', views.consultar_otro, name='shareplex_consultar_otro'),
    path('central/<int:pk>/complemento/', views.consultar_complemento, name='shareplex_complemento'),
    path('central/<int:pk>/eventos/', views.eventos_visibles, name='shareplex_eventos'),
    path('central/<int:pk>/conexion/<path:destino>/', views.ver_conexion, name='shareplex_conexion'),
    path('central/<int:pk>/editar/', views.inicio, name='shareplex_editar'),
    path('central/<int:pk>/eliminar/', views.eliminar_central, name='shareplex_eliminar'),
]
