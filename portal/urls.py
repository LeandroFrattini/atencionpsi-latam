from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.generic import TemplateView

from . import views
from .contrasenas import NuevaContrasenaView, OlvideContrasenaView
from .forms import LoginForm

urlpatterns = [
    path('<slug:pais_slug>/registro/', views.registro, name='portal_registro'),
    path('<slug:pais_slug>/registro-centros/', views.registro_centro, name='portal_registro_centro'),
    path('login/', auth_views.LoginView.as_view(template_name='portal/login.html', authentication_form=LoginForm), name='portal_login'),
    path('logout/', auth_views.LogoutView.as_view(), name='portal_logout'),

    # Crear o recuperar la contraseña con un link por mail
    path('contrasena/olvide/', OlvideContrasenaView.as_view(), name='portal_contrasena_olvide'),
    path('contrasena/enviada/', TemplateView.as_view(template_name='portal/contrasena_enviada.html'), name='portal_contrasena_enviada'),
    path('contrasena/nueva/<uidb64>/<token>/', NuevaContrasenaView.as_view(), name='portal_contrasena_nueva'),

    # Confirmación de email
    path('verificar/enviado/', views.verificar_enviado, name='portal_verificar_enviado'),
    path('verificar/reenviar/', views.reenviar_verificacion, name='portal_reenviar_verificacion'),
    path('verificar/<uidb64>/<token>/', views.verificar_email, name='portal_verificar_email'),
    path('checkout/', views.checkout, name='portal_checkout'),
    path('checkout/simular-pago/', views.simular_pago, name='portal_simular_pago'),
    path('checkout/retorno/', views.checkout_retorno, name='portal_checkout_retorno'),
    path('dlocal/webhook/', views.dlocal_webhook, name='portal_dlocal_webhook'),
    path('', views.dashboard, name='portal_dashboard'),
    path('perfil/', views.editar_perfil, name='portal_editar_perfil'),
    path('calendario/renovar/', views.renovar_calendario, name='portal_calendario_renovar'),
    path('contrasena/', views.CambiarContrasenaView.as_view(), name='portal_cambiar_contrasena'),
    path('vista-previa/', views.vista_previa, name='portal_vista_previa'),
    path('publicar/', views.publicar, name='portal_publicar'),
    path('despublicar/', views.despublicar, name='portal_despublicar'),

    # Opiniones de pacientes: el profesional aprueba o rechaza
    path('opiniones/', views.resenas, name='portal_resenas'),
    path('opiniones/<int:pk>/accion/', views.resena_accion, name='portal_resena_accion'),

    # Agenda (tipos de sesión + disponibilidad + días que no atiende)
    path('agenda/', views.agenda, name='portal_agenda'),

    # Turnos
    path('turnos/', views.turnos_lista, name='portal_turnos'),
    path('turnos/<int:pk>/', views.turno_detalle, name='portal_turno_detalle'),
    path('turnos/<int:pk>/accion/', views.turno_accion, name='portal_turno_accion'),

    # Pacientes
    path('pacientes/', views.pacientes_lista, name='portal_pacientes'),
    path('pacientes/nuevo/', views.paciente_nuevo, name='portal_paciente_nuevo'),
    path('pacientes/<int:pk>/', views.paciente_detalle, name='portal_paciente_detalle'),
    path('pacientes/<int:pk>/eliminar/', views.paciente_eliminar, name='portal_paciente_eliminar'),
]
