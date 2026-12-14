import hmac
import io
import logging
import os
import random
import re
from collections import Counter

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.core.management import call_command
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .forms import ContactoForm, ResenaForm
from .bot_detector import es_bot
from .middleware import _sumar
from .models import Ciudad, ClickWhatsApp, Especialidad, Orientacion, Pais, Psicologo, Publico, Resena
from . import buscador
from .destacados import CANTIDAD_DESTACADOS_INICIO, mezcla_de_psicologos
from .taxonomia import clave

logger = logging.getLogger(__name__)


def robots_txt(request):
    # Bloquea todo lo privado/funcional (portal de profesionales, admin,
    # checkout) -- lo mismo que hace Terapify con /mi-espacio/, /checkout/,
    # etc. -- para que Google no gaste rastreo ahí ni indexe una página de
    # login o de pago por error. El buscador y los perfiles publicados
    # quedan abiertos, y se apunta al sitemap para que los encuentre rápido.
    lineas = [
        'User-agent: *',
        'Disallow: /admin/',
        'Disallow: /portal/',
        'Disallow: /*/whatsapp/',
        '',
        f'Sitemap: {request.scheme}://{request.get_host()}/sitemap.xml',
    ]
    return HttpResponse('\n'.join(lineas), content_type='text/plain')


def hub(request):
    paises = Pais.objects.filter(activo=True)
    return render(request, 'directorio/hub.html', {
        'paises': paises,
        # Mezcla distinta en cada visita, de todos los países activos.
        'destacados': mezcla_de_psicologos(CANTIDAD_DESTACADOS_INICIO),
    })


def sobre_nosotros(request):
    pais = Pais.objects.filter(activo=True, es_externo=False).order_by('orden').first()
    return render(request, 'directorio/sobre_nosotros.html', {
        'pais_inicio': pais,
        'contacto_email': settings.CONTACTO_EMAIL,
        'contacto_whatsapp': settings.CONTACTO_WHATSAPP,
        'contacto_telefono': settings.CONTACTO_TELEFONO,
    })


def faq(request):
    return render(request, 'directorio/faq.html')


def terminos(request):
    # Un país por sección, con sus dos planes y precios reales -- así la
    # misma página sirve para mandar a dLocal sin importar para cuál de los
    # 3 países activos sea el chequeo. Argentina no entra (es externa, vive
    # en atencionpsi.com.ar) y los países todavía inactivos tampoco tienen
    # plan cargado.
    paises_con_plan = Pais.objects.filter(activo=True, es_externo=False).order_by('orden')
    return render(request, 'directorio/terminos.html', {
        'contacto_email': settings.CONTACTO_EMAIL,
        'contacto_whatsapp': settings.CONTACTO_WHATSAPP,
        'contacto_telefono': settings.CONTACTO_TELEFONO,
        'paises_con_plan': paises_con_plan,
        'terminos_datos_legales': settings.TERMINOS_DATOS_LEGALES,
    })


def privacidad(request):
    return render(request, 'directorio/privacidad.html', {
        'contacto_email': settings.CONTACTO_EMAIL,
        'contacto_whatsapp': settings.CONTACTO_WHATSAPP,
        'contacto_telefono': settings.CONTACTO_TELEFONO,
        'terminos_datos_legales': settings.TERMINOS_DATOS_LEGALES,
    })


def contacto(request):
    enviado = False
    if request.method == 'POST':
        form = ContactoForm(request.POST)
        if form.is_valid():
            # El remitente real siempre tiene que ser DEFAULT_FROM_EMAIL (así
            # lo exige Brevo -- no deja mandar "de parte de" un email que no
            # esté verificado), así que el email de quien escribe va como
            # reply_to para poder responderle directo desde el cliente de
            # mail de la dueña sin tener que copiar y pegar la dirección.
            try:
                EmailMessage(
                    subject=f"Contacto desde atencionpsi.lat -- {form.cleaned_data['nombre']}",
                    body=(
                        f"Nombre: {form.cleaned_data['nombre']}\n"
                        f"Email: {form.cleaned_data['email']}\n\n"
                        f"{form.cleaned_data['mensaje']}"
                    ),
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[settings.CONTACTO_EMAIL],
                    reply_to=[form.cleaned_data['email']],
                ).send()
            except Exception:
                # El envío depende del SMTP de Brevo -- si falla (credenciales
                # mal cargadas, Brevo caído, etc.) no tiene que tirar un 500,
                # sino avisar que no se pudo mandar y dejar un canal alternativo.
                logger.exception('No se pudo enviar el mail de contacto')
                messages.error(
                    request,
                    f'Hubo un problema enviando tu mensaje. Probá de nuevo en unos minutos, '
                    f'o escribinos directo a {settings.CONTACTO_EMAIL} (WhatsApp {settings.CONTACTO_TELEFONO}).'
                )
            else:
                messages.success(request, 'Mensaje enviado, te vamos a responder a la brevedad.')
                enviado = True
                form = ContactoForm()
    else:
        form = ContactoForm()

    return render(request, 'directorio/contacto.html', {
        'form': form, 'enviado': enviado,
        'contacto_email': settings.CONTACTO_EMAIL,
        'contacto_whatsapp': settings.CONTACTO_WHATSAPP,
        'contacto_telefono': settings.CONTACTO_TELEFONO,
    })


def _pais_o_404(pais_slug):
    """País activo y propio de este sitio. Argentina (externa) no tiene páginas
    acá: vive en atencionpsi.com.ar."""
    pais = Pais.objects.filter(slug=pais_slug, activo=True).first()
    if not pais or pais.es_externo:
        raise Http404('País no disponible todavía')
    return pais


def _publicados(pais):
    """Psicólogos publicados de un país, con todo lo que muestran las tarjetas
    ya traído (publicado es una property, no un campo: se filtra en Python)."""
    qs = pais.psicologos.all().select_related('pais').prefetch_related(
        'orientaciones', 'publicos', 'especialidades', 'tipos_sesion')
    return [p for p in qs if p.publicado]


def _ciudades_con_psicologos(pais, publicados):
    """[(Ciudad, cantidad)] solo de ciudades aprobadas con al menos un
    profesional publicado, de más a menos -- una página sin nadie adentro no se
    enlaza ni se indexa."""
    cuenta = Counter(clave(p.ciudad_publica) for p in publicados if p.ciudad_publica)
    resultado = []
    for ciudad in Ciudad.objects.filter(pais=pais, aprobado=True):
        n = cuenta.get(clave(ciudad.nombre), 0)
        if n:
            resultado.append((ciudad, n))
    return sorted(resultado, key=lambda par: (-par[1], par[0].nombre))


def _especialidades_con_psicologos(publicados):
    """[(Especialidad, cantidad)] aprobadas con al menos un profesional publicado."""
    cuenta, objetos = Counter(), {}
    for p in publicados:
        for e in p.especialidades_publicas:
            cuenta[e.pk] += 1
            objetos[e.pk] = e
    return sorted(((objetos[pk], n) for pk, n in cuenta.items()), key=lambda par: (-par[1], par[0].nombre))


def pais_home(request, pais_slug):
    # Landing por país (2026-09-09): antes /peru/ ERA el buscador directo,
    # pero para un mercado nuevo con pocos profesionales cargados, caer de
    # una en una grilla de filtros semivacía da mala primera impresión --
    # atencionpsi.com.ar ya resuelve esto con un home propio + "Profesionales
    # destacados" antes del buscador, mismo patrón acá.
    try:
        pais = Pais.objects.get(slug=pais_slug, activo=True)
    except Pais.DoesNotExist:
        raise Http404('País no disponible todavía')

    if pais.es_externo:
        return redirect(pais.url_externa)

    publicados = _publicados(pais)
    return render(request, 'directorio/home_pais.html', {
        'pais': pais,
        'psicologos_destacados': _elegidos_para_home(pais),
        'total_publicados': len(publicados),
        # Enlaces internos a las páginas por ciudad y por especialidad (solo
        # las que tienen gente adentro).
        'ciudades_con_psicologos': _ciudades_con_psicologos(pais, publicados)[:12],
        'especialidades_con_psicologos': _especialidades_con_psicologos(publicados)[:12],
    })


def _elegidos_para_home(pais, cantidad=6):
    """Hasta `cantidad` psicólogos publicados de ese país para el home,
    siempre en orden aleatorio. Los marcados `destacado` entran primero (si
    hay más que `cantidad`, se eligen al azar entre ellos); el resto de los
    lugares se completa al azar con el resto de los publicados. Mismo
    criterio que `_seis_para_home` en profesionales/views.py de
    atencionpsi.com.ar."""
    publicados = [p for p in pais.psicologos.all().prefetch_related('orientaciones', 'publicos', 'tipos_sesion') if p.publicado]
    destacados = [p for p in publicados if p.destacado]
    random.shuffle(destacados)
    elegidos = destacados[:cantidad]

    if len(elegidos) < cantidad:
        usados = {p.id for p in elegidos}
        resto = [p for p in publicados if p.id not in usados]
        random.shuffle(resto)
        elegidos += resto[:cantidad - len(elegidos)]

    random.shuffle(elegidos)
    return elegidos


def buscador_pais(request, pais_slug):
    try:
        pais = Pais.objects.get(slug=pais_slug, activo=True)
    except Pais.DoesNotExist:
        raise Http404('País no disponible todavía')

    # Argentina (y cualquier otro país marcado "externo") no vive en esta
    # base -- si alguien toca este link a mano, se lo manda directo afuera
    # en vez de mostrarle un buscador interno vacío.
    if pais.es_externo:
        return redirect(pais.url_externa)

    publicados = _publicados(pais)
    datos = buscador.leer_parametros(request.GET)
    ruta = request.path

    # 1) filtros exactos, 2) búsqueda por palabras, 3) orden
    resultado = buscador.aplicar_filtros(publicados, datos)
    resultado = buscador.filtrar_por_texto(resultado, datos['q'])
    orden = datos['orden'] if (datos['orden'] not in ('precio_asc', 'precio_desc') or pais.muestra_precio_sesion) else ''
    psicologos = buscador.ordenar(resultado, orden, con_texto=bool(buscador.palabras(datos['q'])))

    nombres = buscador.nombres_por_id()
    pills = buscador.pills_activas(ruta, datos, nombres)

    populares = buscador.motivos_populares(publicados)
    contexto = {
        'pais': pais,
        'psicologos': psicologos,
        'total': len(psicologos),
        'total_pais': len(publicados),
        'datos': datos,
        'ruta': ruta,
        'pills': pills,
        'hay_filtros': bool(pills),
        'limpiar_url': ruta,
        'motivos_chips': [{
            'nombre': nombre, 'cantidad': n,
            'activo': datos['especialidad'] == str(pk),
            'url': buscador.url_con(ruta, datos, especialidad='' if datos['especialidad'] == str(pk) else str(pk)),
        } for pk, nombre, n in populares],
        'motivos_sugeridos': [
            {'nombre': nombre, 'cantidad': n, 'url': f'{ruta}?especialidad={pk}'} for pk, nombre, n in populares[:6]
        ],
        'modalidades': [{
            'etiqueta': etiqueta, 'activo': datos['modalidad'] == valor,
            'url': buscador.url_con(ruta, datos, modalidad=valor),
        } for valor, etiqueta in buscador.MODALIDADES],
        'ordenes': buscador.ORDENES if pais.muestra_precio_sesion else [o for o in buscador.ORDENES if not o[0].startswith('precio')],
    }

    # Listas de los desplegables: solo lo que tiene al menos un profesional publicado.
    ids_orient = {o.pk for p in publicados for o in p.orientaciones_publicas}
    ids_esp = {e.pk for p in publicados for e in p.especialidades_publicas}
    ids_pub = {pu.pk for p in publicados for pu in p.publicos_publicos}
    contexto.update({
        'ciudades': buscador.ciudades_con_gente(publicados),
        'orientaciones_list': [o for o in Orientacion.objects.filter(aprobado=True) if o.pk in ids_orient],
        'publicos_list': [pu for pu in Publico.objects.filter(aprobado=True) if pu.pk in ids_pub],
        'especialidades_list': [e for e in Especialidad.objects.filter(aprobado=True) if e.pk in ids_esp],
        'filtros_extra': sum(1 for k in ('ciudad', 'orientacion', 'especialidad', 'publico', 'tipo') if datos[k]),
        # El filtro «Tipo» solo aparece si hay centros publicados en este país.
        'hay_centros': pais.acepta_centros and any(p.es_centro for p in publicados),
        'tipos': buscador.TIPOS[1:],
        'centros_url': buscador.url_con(ruta, datos, tipo='' if datos['tipo'] == 'centro' else 'centro'),
    })

    # Con ?fragmento=1 se devuelve solo la parte que cambia (la usa el buscador en vivo).
    if request.GET.get('fragmento'):
        return render(request, 'directorio/_buscador_resultados.html', contexto)

    contexto['sugerencias'] = buscador.sugerencias(publicados)
    return render(request, 'directorio/buscador.html', contexto)


RESENAS_POR_HORA_Y_PERSONA = 1
RESENAS_PENDIENTES_MAXIMAS = 25


def _ip(request):
    return (request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR', 'desconocida'))


def dejar_resena(request, pais_slug, pk):
    """Recibe la opinión de un paciente (formulario del perfil). No se publica: queda pendiente hasta que el
    profesional la apruebe en su portal, y se le avisa por mail. Defensas: campo trampa, robots, tope de una por
    persona y por hora, y tope de pendientes por profesional (para que nadie le llene la bandeja)."""
    pais = _pais_o_404(pais_slug)
    psicologo = pais.psicologos.select_related('pais', 'usuario').filter(pk=pk).first()
    if not psicologo or not psicologo.publicado:
        raise Http404('Perfil no encontrado')
    destino = psicologo.url_publica + '#opiniones'
    if request.method != 'POST':
        return redirect(destino)
    if es_bot(request):
        return redirect(destino)
    form = ResenaForm(request.POST)
    if not form.is_valid():
        if form.errors.get('sitio_web'):   # la trampa: se descarta sin avisar
            return redirect(destino)
        return render(request, 'directorio/detalle_psicologo.html', contexto_perfil(pais, psicologo, resena_form=form), status=400)

    clave_ip = f'resena:{_ip(request)}'
    cache.add(clave_ip, 0, 3600)
    if cache.incr(clave_ip) > RESENAS_POR_HORA_Y_PERSONA:
        messages.error(request, 'Ya dejaste una opinión hace poco. Podés dejar otra dentro de una hora.')
        return redirect(destino)
    if psicologo.resenas.filter(estado=Resena.PENDIENTE).count() >= RESENAS_PENDIENTES_MAXIMAS:
        messages.error(request, 'Por ahora no podemos recibir más opiniones para este perfil. Probá más adelante.')
        return redirect(destino)

    Resena.objects.create(
        psicologo=psicologo, autor=form.cleaned_data['autor'], puntaje=form.cleaned_data['puntaje'],
        texto=form.cleaned_data['texto'],
    )
    try:
        EmailMessage(
            subject='Tenés una opinión nueva para aprobar en Atención Psi',
            body=(
                f'Hola {psicologo.nombre}:\n\nAlguien dejó una opinión en tu perfil. No se muestra hasta que la apruebes.\n'
                f'Revisala y aprobala (o rechazala) acá: {request.build_absolute_uri(reverse("portal_resenas"))}\n\n'
                'Atención Psi'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[psicologo.usuario.email],
        ).send()
    except Exception:
        logger.warning('No se pudo avisar de la opinión nueva al profesional %s', pk, exc_info=True)
    messages.success(request, '¡Gracias por tu opinión! Se publica en cuanto el profesional la apruebe.')
    return redirect(destino)


def ir_a_whatsapp(request, pais_slug, pk):
    """Cuenta el click en el botón de WhatsApp de un profesional y manda a su chat (wa.me).

    Solo cuenta clicks de personas reales: no robots, ni quien administra el sitio, ni al
    profesional probando su propio botón. Si contar falla, igual redirige: el paciente nunca
    se queda sin llegar al WhatsApp."""
    pais = _pais_o_404(pais_slug)
    psicologo = pais.psicologos.select_related('usuario').filter(pk=pk).first()
    if not psicologo or not psicologo.publicado or not psicologo.whatsapp_limpio():
        raise Http404('Perfil no encontrado')
    try:
        usuario = getattr(request, 'user', None)
        es_staff = usuario is not None and usuario.is_authenticated and usuario.is_staff
        es_el_mismo = usuario is not None and usuario.is_authenticated and psicologo.usuario_id == usuario.pk
        if not (es_bot(request) or es_staff or es_el_mismo):
            origen = request.GET.get('o') if request.GET.get('o') in ('perfil', 'buscador') else 'buscador'
            _sumar(ClickWhatsApp, fecha=timezone.localdate(), psicologo=psicologo, origen=origen)
    except Exception:
        logger.warning('No se pudo contar el click de WhatsApp del profesional %s', pk, exc_info=True)
    respuesta = redirect(f'https://wa.me/{psicologo.whatsapp_limpio()}')
    respuesta['Cache-Control'] = 'no-store'
    return respuesta


def detalle_psicologo(request, pais_slug, pk):
    """URL vieja del perfil (/<país>/p/<id>/): se mantiene viva y redirige con
    301 a la URL con el nombre adentro, así nada de lo ya compartido se rompe."""
    pais = _pais_o_404(pais_slug)
    psicologo = pais.psicologos.select_related('pais').filter(pk=pk).first()
    if not psicologo or not psicologo.publicado:
        raise Http404('Perfil no encontrado')
    return redirect(psicologo.url_publica, permanent=True)


def perfil_psicologo(request, pais_slug, slug):
    pais = _pais_o_404(pais_slug)
    m = re.search(r'-(\d+)$', slug)
    if not m:
        raise Http404('Perfil no encontrado')
    psicologo = pais.psicologos.select_related('pais').prefetch_related(
        'orientaciones', 'publicos', 'especialidades', 'tipos_sesion', 'formaciones',
    ).filter(pk=int(m.group(1))).first()
    if not psicologo or not psicologo.publicado:
        raise Http404('Perfil no encontrado')
    if slug != psicologo.slug_url:
        # El nombre cambió o la URL está mal escrita: va a la correcta.
        return redirect(psicologo.url_publica, permanent=True)

    return render(request, 'directorio/detalle_psicologo.html', contexto_perfil(pais, psicologo))


def contexto_perfil(pais, psicologo, **extra):
    """Todo lo que necesita la página del perfil de un profesional. Lo usa también la vista previa
    del portal, así el profesional ve exactamente lo que va a ver el público."""
    ciudad_nombre = psicologo.ciudad_publica
    ciudad_obj = None
    otros = []
    if ciudad_nombre:
        k = clave(ciudad_nombre)
        ciudad_obj = next((c for c in Ciudad.objects.filter(pais=pais, aprobado=True) if clave(c.nombre) == k), None)
        otros = [p for p in _publicados(pais) if p.pk != psicologo.pk and clave(p.ciudad_publica) == k][:3]

    resenas = psicologo.resenas_publicas()
    puntajes = [r.puntaje for r in resenas if r.puntaje]
    return {
        'pais': pais,
        'p': psicologo,
        'resenas': resenas,
        'resenas_promedio': round(sum(puntajes) / len(puntajes), 1) if puntajes else None,
        'resenas_con_puntaje': len(puntajes),
        'resena_form': extra.pop('resena_form', None) or ResenaForm(),
        'formaciones': psicologo.formaciones.all(),
        'sesiones': list(psicologo.tipos_sesion.all()),
        'ciudad_obj': ciudad_obj,
        'otros_en_la_ciudad': otros,
        **extra,
    }


def psicologos_en_ciudad(request, pais_slug, ciudad_slug):
    pais = _pais_o_404(pais_slug)
    ciudad = get_object_or_404(Ciudad, pais=pais, slug=ciudad_slug, aprobado=True)
    publicados = _publicados(pais)
    k = clave(ciudad.nombre)
    psicologos = [p for p in publicados if clave(p.ciudad_publica) == k]
    return render(request, 'directorio/landing_seo.html', {
        'pais': pais,
        'tipo': 'ciudad',
        'titulo_zona': ciudad.nombre,
        'ciudad': ciudad,
        'psicologos': psicologos,
        'chips_titulo': 'Por especialidad en %s' % ciudad.nombre,
        'chips': [(e.nombre, reverse_especialidad(pais, e), n) for e, n in _especialidades_con_psicologos(psicologos)],
        'otros_titulo': 'Otras ciudades de %s' % pais.nombre,
        'otros': [(c.nombre, reverse_ciudad(pais, c), n) for c, n in _ciudades_con_psicologos(pais, publicados) if c.pk != ciudad.pk][:15],
        'noindex': not psicologos,
    })


def psicologos_por_especialidad(request, pais_slug, especialidad_slug):
    pais = _pais_o_404(pais_slug)
    especialidad = get_object_or_404(Especialidad, slug=especialidad_slug, aprobado=True)
    publicados = _publicados(pais)
    psicologos = [p for p in publicados if especialidad in p.especialidades_publicas]
    return render(request, 'directorio/landing_seo.html', {
        'pais': pais,
        'tipo': 'especialidad',
        'titulo_zona': especialidad.nombre,
        'especialidad': especialidad,
        'psicologos': psicologos,
        'chips_titulo': 'Por ciudad',
        'chips': [(c.nombre, reverse_ciudad(pais, c), n) for c, n in _ciudades_con_psicologos(pais, psicologos)],
        'otros_titulo': 'Otras especialidades',
        'otros': [(e.nombre, reverse_especialidad(pais, e), n) for e, n in _especialidades_con_psicologos(publicados) if e.pk != especialidad.pk][:15],
        'noindex': not psicologos,
    })


def reverse_ciudad(pais, ciudad):
    from django.urls import reverse
    return reverse('psicologos_en_ciudad', args=[pais.slug, ciudad.slug])


def reverse_especialidad(pais, especialidad):
    from django.urls import reverse
    return reverse('psicologos_por_especialidad', args=[pais.slug, especialidad.slug])


@csrf_exempt
def tareas_diarias(request, token):
    """Corre las dos tareas que tienen que pasar todos los días: confirmar contra dLocal Go quién pagó
    (red de seguridad por si se pierde un aviso) y mandar los mails de seguimiento a quien no terminó su perfil.

    Está pensada para que la visite una vez por día un servicio de tareas programadas (Render Cron Job o uno
    gratuito como cron-job.org). Solo funciona con la clave secreta TAREAS_DIARIAS_TOKEN (cargada en Render) en la
    dirección; sin clave, o con otra, responde como si la página no existiera. Seguro de repetir: los recordatorios
    ya llevan su propia cuenta de cuántos mandó y cuándo."""
    esperado = os.environ.get('TAREAS_DIARIAS_TOKEN', '')
    if not esperado or not hmac.compare_digest(token, esperado):
        raise Http404
    if request.method not in ('GET', 'POST'):
        return HttpResponse(status=405)
    if not cache.add('tareas_diarias_en_curso', 1, 900):
        return HttpResponse('Ya hay una corrida en curso: no se hizo nada.', status=409, content_type='text/plain; charset=utf-8')

    lineas, fallo = [], False
    try:
        for titulo, comando, argumentos in (
            ('Pagos (dLocal Go)', 'sincronizar_suscripciones', []),
            ('Recordatorios por mail', 'enviar_recordatorios', ['--apply']),
        ):
            salida = io.StringIO()
            lineas.append(f'== {titulo}')
            try:
                call_command(comando, *argumentos, stdout=salida, stderr=salida)
            except Exception as error:
                fallo = True
                logger.exception('Falló la tarea diaria %s', comando)
                lineas.append(f'FALLÓ: {str(error)[:200]}')
            lineas.append(salida.getvalue().strip() or '(sin novedades)')
    finally:
        cache.delete('tareas_diarias_en_curso')
    return HttpResponse('\n'.join(lineas) + '\n', status=500 if fallo else 200, content_type='text/plain; charset=utf-8')
