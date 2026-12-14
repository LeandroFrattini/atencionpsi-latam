import json
import logging
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.views import PasswordChangeView
from django.contrib.messages.views import SuccessMessageMixin
from django.urls import reverse_lazy
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.db import InterfaceError, OperationalError, close_old_connections, transaction
from django.db.models import Count, Max
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.csrf import csrf_exempt

from directorio import dlocal_go, suscripciones, visitas
from directorio.views import contexto_perfil
from directorio.models import Ciudad, CodigoFundador, Especialidad, Orientacion, Pais, PlanDLocal, Psicologo, Publico, Resena
from directorio.taxonomia import buscar_o_proponer
from turnos.models import Paciente, Turno

from .forms import (
    CambiarContrasenaForm,
    DIAS_DE_LA_SEMANA,
    DisponibilidadFormSetInicial,
    DiaNoAtiendeFormSet,
    DisponibilidadFormSet,
    FormacionFormSet,
    PacienteForm,
    PerfilForm,
    RegistroCentroForm,
    RegistroForm,
    TipoSesionFormSet,
)

logger = logging.getLogger(__name__)

_LOGIN_BACKEND = 'directorio.auth_backends.EmailCaseInsensitiveBackend'


def _enviar_verificacion(request, usuario):
    """Manda el link de confirmación de email. El token es el mismo
    mecanismo que usa Django para "olvidé mi contraseña" (PasswordResetTokenGenerator):
    queda atado al hash de la contraseña y a last_login, así que se invalida
    solo apenas se usa una vez (login() actualiza last_login)."""
    uid = urlsafe_base64_encode(force_bytes(usuario.pk))
    token = default_token_generator.make_token(usuario)
    url = request.build_absolute_uri(reverse('portal_verificar_email', args=[uid, token]))
    contexto = {
        'nombre': usuario.psicologo.nombre, 'url': url, 'contacto_email': settings.CONTACTO_EMAIL,
        'contacto_whatsapp': settings.CONTACTO_WHATSAPP, 'contacto_telefono': settings.CONTACTO_TELEFONO,
    }

    email = EmailMultiAlternatives(
        subject='Confirmá tu email -- Atención Psi',
        body=render_to_string('portal/email/verificacion.txt', contexto),
        from_email=None,
        to=[usuario.email],
    )
    email.attach_alternative(render_to_string('portal/email/verificacion.html', contexto), 'text/html')
    email.send()


def _avisar_nuevo_registro(request, psicologo, mail_enviado):
    """Le avisa a la dueña del sitio que se registró alguien nuevo, con los
    datos para contactarlo y si el mail de confirmación salió bien (así se
    entera enseguida si alguien queda trabado). Nunca rompe el registro: si
    este aviso falla solo se anota en los logs."""
    try:
        pais = psicologo.pais
        admin_url = request.build_absolute_uri(reverse('admin:directorio_psicologo_change', args=[psicologo.pk]))
        total = Psicologo.objects.filter(pais=pais).count()
        lineas = [
            '¡FELICITACIONES! 🎉 Tenés un nuevo registro en Atención Psi.',
            '',
            f'Nombre: {psicologo.nombre}',
        ] + ([f'Tipo: CENTRO ESPECIALIZADO (RUC {psicologo.ruc})'] if psicologo.es_centro else []) + [
            f'País: {pais.nombre}',
            f'Email: {psicologo.usuario.email}',
            f'WhatsApp: {psicologo.whatsapp or "(no cargó)"}',
        ]
        if psicologo.codigo_fundador_id:
            lineas.append(
                f'Código de fundador: {psicologo.codigo_fundador.codigo} '
                f'(gratis hasta el {psicologo.gratis_hasta:%d/%m/%Y})'
            )
        else:
            lineas.append('Código de fundador: no usó')
        lineas += [
            f'Se registró: {timezone.localtime():%d/%m/%Y %H:%M}',
            '',
            'Mail de confirmación: ' + (
                'enviado (queda pendiente que lo confirme).' if mail_enviado
                else 'NO SE PUDO ENVIAR ⚠️ -- activale la cuenta a mano desde el admin o escribile.'
            ),
            f'Ya son {total} profesionales registrados en {pais.nombre}.',
            '',
            f'Ver en el admin: {admin_url}',
        ]
        EmailMultiAlternatives(
            subject=f'🎉 ¡Nuevo registro! {psicologo.nombre} ({pais.nombre}){" – centro" if psicologo.es_centro else ""}',
            body='\n'.join(lineas),
            from_email=None,
            to=settings.REGISTROS_NOTIFICAR_A,
        ).send()
    except Exception:
        logger.exception('No se pudo mandar el aviso de nuevo registro (%s)', getattr(psicologo, 'pk', '?'))


def registro(request, pais_slug):
    return _registro(request, pais_slug, centro=False)


def registro_centro(request, pais_slug):
    """Registro de centros especializados: solo en los países que lo habilitan (ej: Perú)."""
    return _registro(request, pais_slug, centro=True)


def _registro(request, pais_slug, centro):
    pais = get_object_or_404(Pais, slug=pais_slug, activo=True)
    if centro and not pais.acepta_centros:
        raise Http404('Este país todavía no registra centros')
    Formulario = RegistroCentroForm if centro else RegistroForm
    plantilla = 'portal/registro_centro.html' if centro else 'portal/registro.html'

    if request.user.is_authenticated:
        return redirect('portal_dashboard')

    if request.method == 'POST':
        form = Formulario(request.POST, pais=pais)
        if form.is_valid():
            # is_active=False hasta que confirme el mail -- si no, cualquiera
            # se registra con un email ajeno o inventado y nunca se entera.
            # Lo bloquea solo: tanto AuthenticationForm (login de /portal/)
            # como los dos backends de auth chequean is_active antes de
            # dejar entrar.
            #
            # Usuario + perfil + código van en una sola transacción: si la base
            # se corta a mitad de camino (pasó con la conexión a Postgres) no
            # queda una cuenta a medias, sin mail y que además bloquea el email
            # para volver a intentar el registro.
            try:
                with transaction.atomic():
                    usuario = User.objects.create_user(
                        username=form.cleaned_data['email'],
                        email=form.cleaned_data['email'],
                        password=form.cleaned_data['password'],
                        is_active=False,
                    )
                    psicologo = Psicologo.objects.create(
                        usuario=usuario,
                        pais=pais,
                        nombre=form.cleaned_data['nombre'],
                        whatsapp=form.cleaned_data['whatsapp'],
                        matricula='',
                        tipo='centro' if centro else 'profesional',
                        ruc=form.cleaned_data['ruc'] if centro else '',
                        plan_primero=True,
                        terminos_aceptados_en=timezone.now(),
                    )
                    codigo = form.cleaned_data.get('codigo_fundador')
                    if codigo:
                        _canjear_codigo(request, psicologo, codigo, pais)
                    elif getattr(form, 'invitacion_no_valida', False):
                        messages.warning(request, MENSAJE_INVITACION_NO_VIGENTE)
            except (OperationalError, InterfaceError):
                logger.exception('Falló la base de datos al registrar a %s', form.cleaned_data['email'])
                close_old_connections()
                messages.error(request, 'No pudimos completar el registro por un problema momentáneo. Probá de nuevo en un minuto: no se guardó nada.')
                return render(request, plantilla, {'pais': pais, 'form': form})
            mail_enviado = True
            try:
                _enviar_verificacion(request, usuario)
            except Exception:
                mail_enviado = False
                # El envío depende del SMTP de Brevo -- si falla, la cuenta ya
                # existe (sin eso no hay forma de que llegue a confirmarla
                # nunca), pero no tiene que tirar un 500 en pleno registro.
                logger.exception('No se pudo enviar el mail de verificación a %s', usuario.email)
            _avisar_nuevo_registro(request, psicologo, mail_enviado)
            if not mail_enviado:
                messages.error(
                    request,
                    f'Tu cuenta se creó, pero hubo un problema mandando el mail de confirmación. '
                    f'Escribinos a {settings.CONTACTO_EMAIL} (o por WhatsApp al {settings.CONTACTO_TELEFONO}) para activarla.'
                )
                return redirect('portal_login')
            return render(request, 'portal/verificar_enviado.html', {'email': usuario.email})
    else:
        form = Formulario(pais=pais, initial={'codigo_fundador': request.GET.get('codigo', '').strip().upper()})

    return render(request, plantilla, {'pais': pais, 'form': form})


# La invitación llega por link (?codigo=...) y la gente no ve ningún "código": los avisos hablan de
# "invitación" y de los meses gratis, sin nombrar códigos ni fundadores.
MENSAJE_INVITACION_NO_VIGENTE = (
    'Tu cuenta se creó, pero esa invitación ya no está vigente (ya se usó, venció o es de otro país). '
    'Si creés que es un error, escribinos desde Contacto y lo resolvemos.'
)


def _canjear_codigo(request, psicologo, codigo, pais):
    """Canjea el código de fundador con la fila bloqueada, para que dos
    personas no puedan usar a la vez un código de un solo uso."""
    with transaction.atomic():
        bloqueado = CodigoFundador.objects.select_for_update().get(pk=codigo.pk)
        motivo = bloqueado.motivo_de_rechazo(pais)
        if motivo:
            messages.warning(request, MENSAJE_INVITACION_NO_VIGENTE)
            return
        psicologo.canjear_codigo_fundador(bloqueado)
    messages.success(request, f'¡Listo! Tenés {bloqueado.meses_gratis} meses gratis para armar y publicar tu perfil.')


class CambiarContrasenaView(SuccessMessageMixin, PasswordChangeView):
    """El profesional cambia su contraseña desde el menú de su cuenta. Sigue con la
    sesión iniciada después de cambiarla."""
    form_class = CambiarContrasenaForm
    template_name = 'portal/cambiar_contrasena.html'
    success_url = reverse_lazy('portal_dashboard')
    success_message = 'Listo, cambiaste tu contraseña.'


def verificar_enviado(request):
    """Accesible directo (no solo recién registrado) para quien vuelve a
    buscar el formulario de reenvío sin tener que recordar su mail en la URL."""
    return render(request, 'portal/verificar_enviado.html', {'email': None})


def verificar_email(request, uidb64, token):
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        usuario = User.objects.select_related('psicologo').get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        usuario = None

    if usuario is None:
        return render(request, 'portal/verificar_invalido.html')

    if usuario.is_active:
        # Ya se había confirmado (ej: tocó el link dos veces) -- no es un error.
        messages.info(request, 'Tu email ya estaba confirmado. Iniciá sesión para continuar.')
        return redirect('portal_login')

    if not default_token_generator.check_token(usuario, token):
        return render(request, 'portal/verificar_invalido.html')

    usuario.is_active = True
    usuario.save(update_fields=['is_active'])
    login(request, usuario, backend=_LOGIN_BACKEND)
    # Siguiente paso: elegir el plan y pagar. El perfil se arma después, ya con la suscripción activa.
    if not (usuario.psicologo.plan_primero and not usuario.psicologo.tiene_acceso):
        messages.success(request, '¡Listo, tu email quedó confirmado! Completá tu perfil con calma: abajo ves cómo te van a ver los pacientes.')
        return redirect('portal_editar_perfil')
    messages.success(request, '¡Listo, tu email quedó confirmado! Último paso antes de armar tu perfil: elegí tu plan.')
    return redirect('portal_checkout')


def reenviar_verificacion(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    email = request.POST.get('email', '').strip().lower()
    usuario = User.objects.filter(username__iexact=email, is_active=False).select_related('psicologo').first()
    if usuario is not None:
        try:
            _enviar_verificacion(request, usuario)
        except Exception:
            logger.exception('No se pudo reenviar el mail de verificación a %s', usuario.email)
    # Mismo mensaje exista o no la cuenta (y exista o no haya fallado el
    # envío) -- no delatar qué emails están registrados.
    messages.success(request, 'Si ese email tiene una cuenta pendiente de confirmar, te reenviamos el link.')
    return redirect('portal_verificar_enviado')


def _dlocal_go_conectado():
    return dlocal_go.conectado()


def psicologo_required(view_func):
    """Como @login_required, pero además exige que la cuenta logueada
    tenga un Psicologo asociado -- todas las vistas de acá abajo hacen
    request.user.psicologo de entrada. Sin esto, cualquier cuenta logueada
    sin perfil (ej: un superusuario creado por createsuperuser para entrar
    a /admin/, que nunca pasó por el registro público) tira un 500 en vez
    de un error entendible (bug real, visto en producción 2026-10-01)."""
    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not hasattr(request.user, 'psicologo'):
            logout(request)
            messages.error(
                request,
                'Esa cuenta no tiene un perfil de profesional asociado '
                '(¿es una cuenta de administración?). Iniciá sesión con tu cuenta de psicólogo/a.'
            )
            return redirect('portal_login')
        return view_func(request, *args, **kwargs)
    return wrapper


def acceso_required(view_func):
    """El recorrido es: registro, confirmar el email, ELEGIR PLAN Y PAGAR, y recién después armar el perfil.
    Sin acceso (plan activo, período gratis o exenta) todo el portal, salvo el checkout, lleva a elegir el plan.
    Lo que ya cargó queda guardado: lo retoma apenas se confirma el pago."""
    @wraps(view_func)
    @psicologo_required
    def wrapper(request, *args, **kwargs):
        yo = request.user.psicologo
        if yo.plan_primero and not yo.tiene_acceso:
            messages.info(request, 'Para seguir, elegí tu plan y activá tu suscripción. Apenas se confirme el pago '
                                   'armás tu perfil.')
            return redirect('portal_checkout')
        return view_func(request, *args, **kwargs)
    return wrapper


@psicologo_required
def checkout(request):
    psicologo = request.user.psicologo
    if psicologo.suscripcion_activa or psicologo.exento_de_pago:
        return redirect('portal_dashboard')

    conectado = _dlocal_go_conectado()
    planes = {p.plan: p for p in PlanDLocal.objects.filter(pais=psicologo.pais, activo=True)} if conectado else {}

    if request.method == 'POST' and conectado:
        plan = request.POST.get('plan', '')
        plan_dlocal = planes.get(plan)
        if not plan_dlocal:
            messages.error(
                request,
                'Ese plan todavía no está disponible para cobrar en tu país. Escribinos desde Contacto y lo resolvemos.',
            )
            return redirect('portal_checkout')
        psicologo.plan = plan
        psicologo.save(update_fields=['plan'])
        # El link de pago es de dLocal Go (ahí se cargan los datos de la
        # tarjeta, nunca pasan por este sitio). Se le adelanta el mail y se
        # le pone un identificador propio -- el estado real del pago se
        # confirma después contra la API (ver directorio/suscripciones.py),
        # no por lo que traiga la redirección de vuelta.
        return redirect(plan_dlocal.subscribe_url + '?' + urlencode({
            'email': psicologo.usuario.email,
            'external_id': suscripciones.external_id_de(psicologo),
        }))

    return render(request, 'portal/checkout.html', {
        'psicologo': psicologo,
        # En producción con claves cargadas ya no corre el modo de prueba.
        'integracion_pendiente': not conectado,
        'planes_disponibles': set(planes),
        'error_de_pago': request.GET.get('error') == '1',
    })


@psicologo_required
def checkout_retorno(request):
    """A donde vuelve el profesional después de pagar en dLocal Go
    (success_url del plan). No alcanza con que haya llegado acá: se consulta
    la API y recién ahí se activa. Si dLocal todavía está procesando, la
    página se recarga sola unos segundos."""
    psicologo = request.user.psicologo
    if _dlocal_go_conectado():
        try:
            suscripciones.sincronizar_psicologo(psicologo)
        except dlocal_go.DLocalError:
            logger.exception('No se pudo confirmar el pago del profesional %s al volver de dLocal Go', psicologo.pk)
    psicologo.refresh_from_db()
    if psicologo.suscripcion_activa:
        if psicologo.publicado:
            messages.success(request, '¡Listo! Tu suscripción está activa y tu perfil ya está publicado en el buscador.')
            return redirect('portal_dashboard')
        if psicologo.plan_primero and not psicologo.perfil_completo:
            messages.success(request, '¡Pago confirmado! Ahora armá tu perfil: podés ir guardándolo de a partes y publicarlo cuando esté listo.')
            return redirect('portal_editar_perfil')
        if psicologo.publicado_por_usuario:
            messages.success(request, '¡Listo! Tu suscripción está activa. Completá lo que falta de tu perfil y se publica solo.' if not psicologo.perfil_completo else '¡Listo! Tu suscripción está activa y tu perfil ya está completo: se publica solo.')
        else:
            messages.success(request, '¡Listo! Tu suscripción está activa. Cuando quieras, publicá tu perfil.')
        return redirect('portal_dashboard')
    try:
        intento = int(request.GET.get('n', 0))
    except ValueError:
        intento = 0
    return render(request, 'portal/checkout_retorno.html', {
        'intento': intento, 'siguiente': intento + 1, 'seguir_esperando': intento < 10,
    })


@csrf_exempt
def dlocal_webhook(request):
    """Notificación de dLocal Go (solo trae {"payment_id": ...}, firmada).
    No se confía en el contenido: se verifica la firma, se pide el pago a la
    API y con el mail de quien pagó se sincroniza a ese profesional. Si algo
    falla por culpa de dLocal/red se responde 502 a propósito: dLocal
    reintenta cada 10 minutos (hasta 30 días) las respuestas que no son 200."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if not dlocal_go.firma_valida(request.body, request.headers.get('Authorization', '')):
        return HttpResponse(status=403)
    try:
        payment_id = json.loads(request.body).get('payment_id')
    except (ValueError, AttributeError):
        return HttpResponse(status=400)
    if not payment_id:
        return HttpResponse(status=400)
    try:
        pago = dlocal_go.obtener_pago(payment_id)
        email = ((pago.get('payer') or {}).get('email') or '').strip()
        psicologo = (
            Psicologo.objects.filter(usuario__email__iexact=email, exento_de_pago=False)
            .select_related('usuario', 'pais').first() if email else None
        )
        if psicologo:
            suscripciones.sincronizar_psicologo(psicologo)
        else:
            logger.warning('Notificación de dLocal Go del pago %s sin profesional asociado (mail %r)', payment_id, email)
    except dlocal_go.DLocalError:
        logger.exception('Falló el procesamiento de la notificación de dLocal Go (pago %s)', payment_id)
        return HttpResponse(status=502)
    return HttpResponse(status=200)


@psicologo_required
def simular_pago(request):
    if _dlocal_go_conectado():
        raise Http404()
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    plan = request.POST.get('plan', 'basico')
    request.user.psicologo.activar_suscripcion(dlocal_subscription_id='SIMULADO-DEV', plan=plan)
    messages.success(request, 'Suscripción activada en modo de prueba.')
    return redirect('portal_dashboard')


@acceso_required
def dashboard(request):
    psicologo = request.user.psicologo
    ahora = timezone.now()
    proximos = (psicologo.turnos.filter(fecha_hora__gte=ahora, estado='agendado')
                .select_related('tipo_sesion').order_by('fecha_hora')[:5])
    url_calendario = ''
    if psicologo.es_premium:
        token = psicologo.asegurar_token_calendario()
        url_calendario = settings.SITE_URL.rstrip('/') + reverse('calendario_personal', args=[token])
    return render(request, 'portal/dashboard.html', {
        'p': psicologo,
        'url_calendario': url_calendario,
        'faltantes': psicologo.faltantes_perfil,
        'proximos_turnos': proximos,
        'turnos_por_confirmar': psicologo.turnos.filter(fecha_hora__lt=ahora, estado='agendado').count(),
        'total_pacientes': psicologo.pacientes.count(),
        'agenda_lista': psicologo.tipos_sesion.exists() and psicologo.disponibilidad_semanal.exists(),
        'visitas': visitas.resumen_perfil(psicologo),
    })


@acceso_required
def renovar_calendario(request):
    """Genera una clave nueva para el calendario personal: el link anterior deja de funcionar (por si
    se compartió sin querer). Hay que volver a suscribirse con el link nuevo."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    psicologo = request.user.psicologo
    if not psicologo.es_premium:
        raise Http404
    psicologo.renovar_token_calendario()
    messages.success(request, 'Listo: generamos un link nuevo para tu calendario. El anterior ya no funciona; '
                              'suscribite de nuevo con el link nuevo.')
    return redirect('portal_dashboard')


@acceso_required
def editar_perfil(request):
    psicologo = request.user.psicologo
    if request.method == 'POST':
        # "Guardar avance": guarda lo que haya, sin exigir lo obligatorio para publicar.
        parcial = request.POST.get('accion') == 'parcial'
        form = PerfilForm(request.POST, request.FILES, instance=psicologo, pais=psicologo.pais, parcial=parcial)
        formset = FormacionFormSet(request.POST, instance=psicologo)
        if form.is_valid() and formset.is_valid():
            try:
                # En su propia transacción: si falla la subida de la foto, se deshace solo esto
                # y se puede seguir mostrando el formulario con el aviso.
                with transaction.atomic():
                    psicologo = form.save()
            except Exception:
                # Si falla el almacenamiento de fotos (Supabase caído, claves o bucket mal
                # configurados) no se muestra una pantalla de error: se avisa en el campo
                # de la foto y queda el detalle en los logs. Cualquier otro error sigue siendo un 500.
                if 'foto' not in request.FILES:
                    raise
                logger.exception('No se pudo guardar la foto del profesional %s en el almacenamiento', psicologo.pk)
                form.add_error('foto', 'No pudimos guardar la foto en este momento. Probá de nuevo en unos minutos; '
                                       'si sigue pasando, guardá el resto de tu perfil sin cambiar la foto y escribinos.')
                return render(request, 'portal/editar_perfil.html', _contexto_editor(psicologo, form, formset))
            formset.save()

            # Lo escrito a mano no entra directo a la lista de todos: queda
            # pendiente y lo ve solo este profesional hasta que se apruebe
            # desde el admin (ver directorio/taxonomia.py).
            pendientes = []

            texto = form.cleaned_data.get('publico_nuevo', '')
            publico, pendiente = buscar_o_proponer(Publico, texto, psicologo)
            if publico:
                psicologo.publicos.add(publico)
                if pendiente:
                    pendientes.append(f'el público "{publico.nombre}"')

            texto = form.cleaned_data.get('especialidad_nueva', '')
            especialidad, pendiente = buscar_o_proponer(Especialidad, texto, psicologo)
            if especialidad:
                psicologo.especialidades.add(especialidad)
                if pendiente:
                    pendientes.append(f'el motivo de consulta "{especialidad.nombre}"')

            texto = form.cleaned_data.get('orientacion_nueva', '')
            orientacion, pendiente = buscar_o_proponer(Orientacion, texto, psicologo)
            if orientacion:
                psicologo.orientaciones.add(orientacion)
                if pendiente:
                    pendientes.append(f'la orientación "{orientacion.nombre}"')

            texto = form.cleaned_data.get('ciudad_nueva', '')
            ciudad, pendiente = buscar_o_proponer(Ciudad, texto, psicologo, pais=psicologo.pais)
            if ciudad:
                psicologo.ciudad = ciudad.nombre
                psicologo.save(update_fields=['ciudad'])
                if pendiente:
                    pendientes.append(f'la ciudad "{ciudad.nombre}"')

            if pendientes:
                messages.info(
                    request,
                    'Recibimos tu propuesta: ' + ', '.join(pendientes) + '. La revisamos y, si corresponde, '
                    'la sumamos a la lista; mientras tanto la ves solo vos y no se muestra en tu perfil público.',
                )

            if request.POST.get('accion') == 'publicar':
                # Se vuelve a leer: lo recién guardado (fotos, orientaciones) cambia lo que falta.
                return _intentar_publicar(request, Psicologo.objects.select_related('pais').get(pk=psicologo.pk))
            if parcial:
                # Se vuelve a leer para contar lo recién guardado (foto, orientaciones...).
                faltan = Psicologo.objects.select_related('pais').get(pk=psicologo.pk).faltantes_perfil
                if faltan:
                    messages.success(
                        request,
                        'Guardamos tu avance. Podés seguir cuando quieras: está todo lo que cargaste. '
                        'Para publicar te falta: ' + ', '.join(faltan) + '.',
                    )
                else:
                    messages.success(request, 'Guardamos tu avance. Ya tenés todo para publicar tu perfil.')
            else:
                messages.success(request, 'Perfil guardado.')
            return redirect('portal_editar_perfil')
    else:
        form = PerfilForm(instance=psicologo, pais=psicologo.pais)
        formset = FormacionFormSet(instance=psicologo)

    return render(request, 'portal/editar_perfil.html', _contexto_editor(psicologo, form, formset))


def _contexto_editor(psicologo, form, formset):
    return {
        'p': psicologo, 'form': form, 'formset': formset,
        'faltantes': psicologo.faltantes_perfil,
        'pais': psicologo.pais,
    }


@acceso_required
def vista_previa(request):
    """El perfil público tal cual lo ven los pacientes, pero visible solo para su dueño y sin importar si
    ya está publicado. Con los cambios guardados (no los que está escribiendo)."""
    psicologo = Psicologo.objects.select_related('pais').prefetch_related(
        'orientaciones', 'publicos', 'especialidades', 'tipos_sesion', 'formaciones',
    ).get(pk=request.user.psicologo.pk)
    contexto = contexto_perfil(psicologo.pais, psicologo, vista_previa=True, faltantes=psicologo.faltantes_perfil)
    return render(request, 'directorio/detalle_psicologo.html', contexto)


def _intentar_publicar(request, psicologo):
    """Lo que pasa al tocar "Publicar": si falta algo del perfil se avisa qué; si está completo se
    deja dicho que quiere publicar, y si todavía no tiene plan se lo lleva a elegirlo."""
    faltan = psicologo.faltantes_perfil
    if faltan:
        messages.warning(request, 'Para publicar te falta completar: ' + ', '.join(faltan) + '.')
        return redirect('portal_editar_perfil')
    # Quedó dicho que quiere publicar. Si todavía no tiene plan, el perfil no se muestra hasta
    # que lo active, y en ese momento sale solo (`publicado` exige las dos cosas).
    psicologo.publicado_por_usuario = True
    psicologo.save()
    if psicologo.tiene_acceso:
        messages.success(request, '¡Tu perfil ya está publicado y visible en el buscador!')
        return redirect('portal_dashboard')
    messages.info(request, '¡Tu perfil está listo! Elegí tu plan y en cuanto se confirme el pago se publica solo.')
    return redirect('portal_checkout')


@acceso_required
def publicar(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    return _intentar_publicar(request, request.user.psicologo)


@acceso_required
def despublicar(request):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    psicologo = request.user.psicologo
    psicologo.publicado_por_usuario = False
    psicologo.save()
    messages.success(request, 'Tu perfil dejó de mostrarse en el buscador.')
    return redirect('portal_dashboard')


# =========================================================================
# AGENDA -- tipos de sesión, disponibilidad semanal y días que no atiende.
# Las tres cosas se editan en una sola página con un solo "Guardar".
# =========================================================================
@acceso_required
def agenda(request):
    psicologo = request.user.psicologo

    # Sin ningún horario cargado: una fila por día (lunes a sábado), con el día ya elegido.
    # El mismo `initial` tiene que usarse al guardar: así una fila donde solo
    # está el día (sin horas) cuenta como vacía y se ignora.
    primera_vez = not psicologo.disponibilidad_semanal.exists()

    def armar(data=None):
        if primera_vez:
            disponibilidad = DisponibilidadFormSetInicial(
                data, instance=psicologo, prefix='disp',
                initial=[{'dia_semana': d} for d in DIAS_DE_LA_SEMANA],
            )
        else:
            disponibilidad = DisponibilidadFormSet(data, instance=psicologo, prefix='disp')
        return (
            TipoSesionFormSet(data, instance=psicologo, prefix='tipos'),
            disponibilidad,
            DiaNoAtiendeFormSet(data, instance=psicologo, prefix='libres'),
        )

    if request.method == 'POST':
        fs_tipos, fs_disp, fs_libres = armar(request.POST)
        if fs_tipos.is_valid() and fs_disp.is_valid() and fs_libres.is_valid():
            fs_tipos.save()
            fs_disp.save()
            fs_libres.save()
            messages.success(request, 'Agenda actualizada.')
            return redirect('portal_agenda')
    else:
        fs_tipos, fs_disp, fs_libres = armar()

    return render(request, 'portal/agenda.html', {
        'p': psicologo,
        'fs_tipos': fs_tipos,
        'fs_disp': fs_disp,
        'fs_libres': fs_libres,
    })


# =========================================================================
# TURNOS
# =========================================================================
_ACCIONES_TURNO = {
    'realizado': ('realizado', 'Turno marcado como realizado.'),
    'ausente': ('ausente', 'Turno marcado como "no asistió".'),
    'cancelado': ('cancelado', 'Turno cancelado.'),
    'reactivar': ('agendado', 'Turno reactivado.'),
}


@acceso_required
def turnos_lista(request):
    psicologo = request.user.psicologo
    ahora = timezone.now()
    base = psicologo.turnos.select_related('tipo_sesion', 'paciente')
    return render(request, 'portal/turnos.html', {
        'p': psicologo,
        'proximos': base.filter(fecha_hora__gte=ahora).exclude(estado='cancelado').order_by('fecha_hora'),
        'pasados': base.filter(fecha_hora__lt=ahora).order_by('-fecha_hora')[:100],
        'cancelados': base.filter(estado='cancelado', fecha_hora__gte=ahora).order_by('fecha_hora'),
    })


@acceso_required
def turno_detalle(request, pk):
    psicologo = request.user.psicologo
    turno = get_object_or_404(Turno.objects.select_related('tipo_sesion', 'paciente'),
                              pk=pk, psicologo=psicologo)

    if request.method == 'POST':
        turno.notas_profesional = request.POST.get('notas_profesional', '').strip()
        turno.save(update_fields=['notas_profesional'])
        messages.success(request, 'Notas guardadas.')
        return redirect('portal_turno_detalle', pk=turno.pk)

    return render(request, 'portal/turno_detalle.html', {'p': psicologo, 't': turno})


@acceso_required
def turno_accion(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    psicologo = request.user.psicologo
    turno = get_object_or_404(Turno, pk=pk, psicologo=psicologo)

    accion = request.POST.get('accion')
    if accion not in _ACCIONES_TURNO:
        messages.error(request, 'Acción no válida.')
    else:
        nuevo_estado, msg = _ACCIONES_TURNO[accion]
        turno.estado = nuevo_estado
        turno.save(update_fields=['estado'])
        messages.success(request, msg)

    return redirect(request.POST.get('next') or 'portal_turnos')


# =========================================================================
# OPINIONES -- el profesional aprueba, rechaza u oculta lo que dicen de él
# =========================================================================
@acceso_required
def resenas(request):
    psicologo = request.user.psicologo
    todas = list(psicologo.resenas.all())
    return render(request, 'portal/resenas.html', {
        'p': psicologo,
        'pendientes': [r for r in todas if r.estado == Resena.PENDIENTE],
        'aprobadas': [r for r in todas if r.estado == Resena.APROBADA],
        'rechazadas': [r for r in todas if r.estado == Resena.RECHAZADA],
    })


@acceso_required
def resena_accion(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    resena = get_object_or_404(Resena, pk=pk, psicologo=request.user.psicologo)   # solo las propias
    accion = request.POST.get('accion')
    if accion == 'aprobar':
        resena.decidir(Resena.APROBADA)
        messages.success(request, 'Aprobada: ya se muestra en tu perfil.')
    elif accion in ('rechazar', 'ocultar'):
        resena.decidir(Resena.RECHAZADA)
        messages.success(request, 'Listo: no se muestra en tu perfil.')
    return redirect('portal_resenas')


# =========================================================================
# PACIENTES
# =========================================================================
@acceso_required
def pacientes_lista(request):
    psicologo = request.user.psicologo
    q = request.GET.get('q', '').strip()
    pacientes = psicologo.pacientes.annotate(
        n_turnos=Count('turnos'), ultimo=Max('turnos__fecha_hora'),
    )
    if q:
        pacientes = pacientes.filter(nombres__icontains=q) | pacientes.filter(apellidos__icontains=q)
    return render(request, 'portal/pacientes.html', {
        'p': psicologo, 'pacientes': pacientes, 'q': q,
    })


@acceso_required
def paciente_nuevo(request):
    psicologo = request.user.psicologo
    if request.method == 'POST':
        form = PacienteForm(request.POST, psicologo=psicologo)
        if form.is_valid():
            paciente = form.save(commit=False)
            paciente.psicologo = psicologo
            paciente.save()
            messages.success(request, 'Paciente agregado.')
            return redirect('portal_paciente_detalle', pk=paciente.pk)
    else:
        form = PacienteForm(psicologo=psicologo)
    return render(request, 'portal/paciente_detalle.html', {
        'p': psicologo, 'form': form, 'paciente': None, 'turnos': [],
    })


@acceso_required
def paciente_detalle(request, pk):
    psicologo = request.user.psicologo
    paciente = get_object_or_404(Paciente, pk=pk, psicologo=psicologo)

    if request.method == 'POST':
        form = PacienteForm(request.POST, instance=paciente, psicologo=psicologo)
        if form.is_valid():
            form.save()
            messages.success(request, 'Ficha actualizada.')
            return redirect('portal_paciente_detalle', pk=paciente.pk)
    else:
        form = PacienteForm(instance=paciente, psicologo=psicologo)

    return render(request, 'portal/paciente_detalle.html', {
        'p': psicologo,
        'form': form,
        'paciente': paciente,
        'turnos': paciente.turnos.select_related('tipo_sesion').order_by('-fecha_hora'),
    })


@acceso_required
def paciente_eliminar(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    psicologo = request.user.psicologo
    paciente = get_object_or_404(Paciente, pk=pk, psicologo=psicologo)
    # Los turnos quedan (Turno.paciente es SET_NULL) con su snapshot de datos.
    paciente.delete()
    messages.success(request, 'Ficha de paciente eliminada.')
    return redirect('portal_pacientes')
