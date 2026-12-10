import datetime
import zipfile
from io import BytesIO, StringIO

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db.models import DateTimeField, Value
from django.db.models.functions import Coalesce
from django.shortcuts import redirect
from django import forms
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST
from django.contrib.admin import helpers
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.html import format_html

from . import dlocal_go, estados, planes_dlocal, suscripciones, visitas
from .models import Visita, VisitaPerfil, ClickWhatsApp, Ciudad, CodigoFundador, Especialidad, Formacion, Orientacion, Pais, PlanDLocal, Psicologo, Publico, Resena


@admin.register(Pais)
class PaisAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'codigo_iso', 'slug', 'moneda', 'codigo_telefono', 'precio_basico', 'precio_premium', 'etiqueta_matricula', 'muestra_precio_sesion', 'es_externo', 'acepta_centros', 'activo', 'orden')
    list_editable = ('activo', 'orden', 'codigo_telefono', 'precio_basico', 'precio_premium')
    prepopulated_fields = {'slug': ('nombre',)}


class ModeracionAdminMixin:
    """Orientaciones, públicos y ciudades que un profesional propuso a mano
    nacen con aprobado=False y solo los ve él (ver directorio/taxonomia.py).
    Acá se revisan: "Aprobar" los pasa a la lista de todos; si no querés
    alguno, borralo (se le saca al profesional que lo había propuesto)."""
    list_filter = ('aprobado',)
    actions = ['aprobar_seleccionados']

    @admin.display(description='Profesionales que lo usan')
    def usos(self, obj):
        return obj.psicologos.count() if hasattr(obj, 'psicologos') else Psicologo.objects.filter(
            pais=obj.pais, ciudad__iexact=obj.nombre).count()

    @admin.action(description='Aprobar seleccionados (pasan a estar disponibles para todos)')
    def aprobar_seleccionados(self, request, queryset):
        cantidad = queryset.filter(aprobado=False).update(aprobado=True)
        self.message_user(request, f'{cantidad} aprobado(s).', level=messages.SUCCESS)


@admin.register(Orientacion)
class OrientacionAdmin(ModeracionAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'aprobado', 'propuesto_por', 'usos', 'orden')
    list_editable = ('orden',)
    search_fields = ('nombre',)


@admin.register(Publico)
class PublicoAdmin(ModeracionAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'aprobado', 'propuesto_por', 'usos', 'orden')
    list_editable = ('orden',)
    search_fields = ('nombre',)


@admin.register(Especialidad)
class EspecialidadAdmin(ModeracionAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'aprobado', 'propuesto_por', 'usos', 'orden')
    list_filter = ('aprobado',)
    list_editable = ('orden',)
    search_fields = ('nombre',)
    prepopulated_fields = {'slug': ('nombre',)}


@admin.register(Ciudad)
class CiudadAdmin(ModeracionAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'pais', 'aprobado', 'propuesto_por', 'usos', 'orden')
    list_filter = ('aprobado', 'pais')
    list_editable = ('orden',)
    search_fields = ('nombre',)


class GratisHastaForm(forms.Form):
    fecha = forms.DateField(
        label='Gratis hasta (inclusive)', widget=forms.DateInput(attrs={'type': 'date'}),
        help_text='Hasta ese día, a las 23:59, tiene su perfil sin pagar. Después, si no activó la suscripción, se despublica solo.',
    )

    def clean_fecha(self):
        fecha = self.cleaned_data['fecha']
        if fecha < timezone.localdate():
            raise forms.ValidationError('Elegí una fecha de hoy en adelante.')
        return fecha


class GenerarCodigosForm(forms.Form):
    pais = forms.ModelChoiceField(Pais.objects.all(), required=False, empty_label='Cualquier país', label='País')
    cantidad = forms.IntegerField(min_value=1, max_value=200, initial=10, label='Cantidad de códigos')
    meses_gratis = forms.IntegerField(min_value=1, max_value=24, initial=3, label='Meses gratis')
    canjeable_hasta = forms.DateField(
        required=False, label='Canjeable hasta', widget=forms.DateInput(attrs={'type': 'date'}),
        help_text='Último día para registrarse con el código (opcional)',
    )
    nota = forms.CharField(max_length=100, required=False, label='Nota (opcional)', help_text='Ej: "Perú, primera tanda"')


@admin.register(CodigoFundador)
class CodigoFundadorAdmin(admin.ModelAdmin):
    """Códigos de fundador: N meses gratis al registrarse. El botón "Generar
    códigos en lote" crea varios de una (uno por profesional) y muestra el
    link de registro de cada uno, listo para pegar en el mensaje."""
    list_display = ('codigo', 'pais', 'meses_gratis', 'usos_de_maximo', 'canjeable_hasta', 'activo', 'nota')
    list_filter = ('pais', 'activo')
    search_fields = ('codigo', 'nota')
    change_list_template = 'admin/directorio/codigofundador/change_list.html'

    @admin.display(description='Usos')
    def usos_de_maximo(self, obj):
        return f'{obj.usos}/{obj.usos_maximos}'

    def get_urls(self):
        return [
            path('generar/', self.admin_site.admin_view(self.generar_view), name='directorio_codigofundador_generar'),
        ] + super().get_urls()

    def generar_view(self, request):
        form = GenerarCodigosForm(request.POST or None)
        creados = []
        if request.method == 'POST' and form.is_valid():
            datos = form.cleaned_data
            for _ in range(datos['cantidad']):
                creados.append(CodigoFundador.objects.create(
                    pais=datos['pais'], meses_gratis=datos['meses_gratis'],
                    canjeable_hasta=datos['canjeable_hasta'], nota=datos['nota'],
                ))
            self.message_user(request, f'{len(creados)} código(s) creados.', level=messages.SUCCESS)
        filas = []
        for c in creados:
            slug = c.pais.slug if c.pais else Pais.objects.filter(es_externo=False, activo=True).values_list('slug', flat=True).first()
            link = request.build_absolute_uri(reverse('portal_registro', args=[slug])) + f'?codigo={c.codigo}' if slug else ''
            filas.append({'codigo': c.codigo, 'pais': c.pais, 'link': link})
        contexto = {
            **self.admin_site.each_context(request),
            'title': 'Generar códigos de fundador', 'form': form, 'filas': filas, 'opts': self.model._meta,
        }
        return TemplateResponse(request, 'admin/directorio/codigofundador/generar.html', contexto)


class _SoloLecturaAdmin(admin.ModelAdmin):
    """Las visitas las cuenta el sitio solo: acá se miran, no se editan."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Visita)
class VisitaAdmin(_SoloLecturaAdmin):
    list_display = ('fecha', 'pagina', 'cantidad')
    list_filter = ('fecha',)
    search_fields = ('pagina',)
    date_hierarchy = 'fecha'


@admin.register(VisitaPerfil)
class VisitaPerfilAdmin(_SoloLecturaAdmin):
    list_display = ('fecha', 'psicologo', 'cantidad')
    list_filter = ('fecha', 'psicologo__pais')
    search_fields = ('psicologo__nombre',)
    date_hierarchy = 'fecha'


@admin.register(ClickWhatsApp)
class ClickWhatsAppAdmin(_SoloLecturaAdmin):
    list_display = ('fecha', 'psicologo', 'origen', 'cantidad')
    list_filter = ('fecha', 'origen', 'psicologo__pais')
    search_fields = ('psicologo__nombre',)
    date_hierarchy = 'fecha'


@admin.register(PlanDLocal)
class PlanDLocalAdmin(admin.ModelAdmin):
    """Los planes se crean con `manage.py crear_planes_dlocal --apply`, no a mano:
    acá se ven (con su link de pago) pero no se editan."""
    list_display = ('pais', 'plan', 'moneda', 'monto', 'dlocal_plan_id', 'activo')
    readonly_fields = [f.name for f in PlanDLocal._meta.fields]
    # Agrega el botón "Importar planes desde dLocal Go" arriba de la lista.
    change_list_template = 'admin/directorio/plandlocal/change_list.html'

    def has_add_permission(self, request):
        return False

    def get_urls(self):
        return [
            path('importar/', self.admin_site.admin_view(self.importar_view), name='directorio_plandlocal_importar'),
        ] + super().get_urls()

    @method_decorator(require_POST)
    def importar_view(self, request):
        """Registra los planes que ya existen en dLocal Go (creados desde su
        panel). Solo LEE de dLocal; lo único que escribe es esta tabla."""
        try:
            informe = planes_dlocal.importar_planes(aplicar=True)
        except dlocal_go.DLocalError as e:
            self.message_user(request, f'No se pudo hablar con dLocal Go: {e}', level=messages.ERROR)
            return redirect('admin:directorio_plandlocal_changelist')
        if not informe:
            self.message_user(request, 'dLocal Go no tiene ningún plan creado todavía.', level=messages.WARNING)
        for resultado, texto in informe:
            nivel = messages.SUCCESS if resultado in ('registrado', 'actualizado', 'igual') else messages.WARNING
            self.message_user(request, texto, level=nivel)
        return redirect('admin:directorio_plandlocal_changelist')


class FormacionInline(admin.TabularInline):
    model = Formacion
    extra = 1


class EstadoFilter(admin.SimpleListFilter):
    """Filtra por el punto en el que está cada profesional: publicado, solo cuenta, etc."""
    title = 'estado'
    parameter_name = 'estado'

    def lookups(self, request, model_admin):
        return [(codigo, etiqueta) for codigo, etiqueta, *_ in estados.ESTADOS]

    def queryset(self, request, queryset):
        if self.value() in estados.CODIGOS:
            return queryset.filter(estado_codigo=self.value())
        return queryset


@admin.register(Resena)
class ResenaAdmin(admin.ModelAdmin):
    """Opiniones de pacientes. Las aprueba el propio profesional desde su portal; acá se pueden cargar a mano
    (por ejemplo las que ya tenía en otra plataforma) y, si tenés su permiso, aprobarlas directamente."""
    list_display = ('psicologo', 'autor', 'puntaje', 'estado', 'origen', 'fecha')
    list_filter = ('estado', 'puntaje', 'psicologo__pais')
    search_fields = ('autor', 'texto', 'psicologo__nombre', 'psicologo__usuario__email')
    autocomplete_fields = ('psicologo',)
    list_select_related = ('psicologo',)
    actions = ['aprobar_action', 'rechazar_action']

    @admin.action(description='Aprobar (se muestran en el perfil)')
    def aprobar_action(self, request, queryset):
        for r in queryset:
            r.decidir(Resena.APROBADA)
        self.message_user(request, f'Aprobadas: {queryset.count()}. Hacelo solo si el profesional te autorizó.', level=messages.SUCCESS)

    @admin.action(description='Rechazar (no se muestran)')
    def rechazar_action(self, request, queryset):
        for r in queryset:
            r.decidir(Resena.RECHAZADA)
        self.message_user(request, f'Rechazadas: {queryset.count()}.', level=messages.SUCCESS)


@admin.register(Psicologo)
class PsicologoAdmin(admin.ModelAdmin):
    # Primero los países, y dentro de cada uno, los publicados arriba y los que solo hicieron la
    # cuenta al final. El estado se calcula con las mismas reglas que usa el sitio (ver estados.py).
    list_display = ('nombre', 'pais', 'estado_visible', 'publicado_el_visible', 'acceso_visible', 'ciudad', 'email_visible', 'whatsapp_visible',
                    'fecha_alta_visible', 'seguimiento_visible', 'visitas_30_visible', 'clicks_wa_30_visible')
    list_filter = ('pais', 'tipo', EstadoFilter, 'plan', 'modalidad', 'quiere_colaborar', 'suscripcion_activa', 'exento_de_pago', 'plan_primero',
                   'destacado', 'hace_factura', 'orientaciones', 'especialidades', 'publicos')
    search_fields = ('nombre', 'matricula', 'ruc', 'whatsapp', 'usuario__email')
    list_per_page = 50
    list_select_related = ('pais', 'usuario')
    filter_horizontal = ('orientaciones', 'especialidades', 'publicos')
    inlines = [FormacionInline]
    fieldsets = (
        (None, {'fields': ('usuario', 'pais', 'tipo', 'nombre', 'matricula', 'whatsapp', 'instagram', 'ciudad', 'modalidad')}),
        ('Centro especializado (solo si el tipo es «Centro»)', {
            'fields': ('ruc', 'ruc_verificado', 'direccion'),
            'description': 'El RUC se valida al registrarse (formato y dígito verificador). Comprobalo en SUNAT y tildá «RUC verificado» '
                           'para que el perfil público muestre el sello.',
        }),
        ('Perfil público', {'fields': ('foto', 'bio', 'docencia', 'hace_factura', 'precio_sesion', 'sesiones_atendidas', 'orientaciones', 'especialidades', 'publicos')}),
        ('Seguimiento por mail', {'fields': ('no_enviar_seguimiento', 'seguimientos_enviados', 'ultimo_seguimiento')}),
        ('Pago y publicación', {'fields': ('publicado_por_usuario', 'plan', 'plan_primero', 'suscripcion_activa', 'dlocal_subscription_id', 'pago_declinado_desde', 'exento_de_pago', 'codigo_fundador', 'gratis_hasta', 'quiere_colaborar', 'destacado', 'terminos_aceptados_en')}),
    )
    readonly_fields = ('terminos_aceptados_en', 'pago_declinado_desde', 'seguimientos_enviados', 'ultimo_seguimiento')
    actions = ['publicar_perfil_action', 'despublicar_perfil_action', 'generar_historia_y_feed_action', 'generar_imagenes_action', 'generar_imagen_feed_action', 'dar_de_baja_dlocal_action',
               'dar_gratis_hasta_action', 'quitar_gratis_action', 'pausar_seguimiento_action', 'reanudar_seguimiento_action']

    def get_queryset(self, request):
        # Primero se calcula el estado y recién después se ordena (el orden usa ese estado).
        queryset = estados.con_estado(self.model._default_manager.get_queryset())
        # Para ordenar por fecha de publicación: los que nunca se publicaron cuentan como muy antiguos (quedan al final).
        queryset = queryset.annotate(
            publicacion_orden=Coalesce('fecha_publicado', Value(datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc), output_field=DateTimeField())))
        return queryset.order_by(*self.get_ordering(request))

    def get_ordering(self, request):
        # El orden por estado solo vale en la lista de profesionales. En los desplegables de otras
        # pantallas del admin (que eligen un profesional) ese estado no existe: ahí, por nombre.
        if request.path == reverse('admin:directorio_psicologo_changelist'):
            return ('-publicacion_orden', 'estado_orden', 'pais__orden', 'nombre')
        return ('nombre',)

    @admin.display(description='Estado', ordering='estado_orden')
    def estado_visible(self, obj):
        codigo = obj.estado_codigo
        return format_html(
            '<span title="{}" style="display:inline-block;padding:2px 10px;border-radius:999px;color:#fff;'
            'font-size:11px;font-weight:600;white-space:nowrap;background:{}">{}</span>',
            estados.EXPLICACIONES[codigo], estados.COLORES[codigo], estados.ETIQUETAS[codigo],
        )

    @admin.display(description='Publicado el', ordering='publicacion_orden')
    def publicado_el_visible(self, obj):
        if not obj.fecha_publicado:
            return '—'
        return timezone.localtime(obj.fecha_publicado).strftime('%d/%m/%y')

    @admin.display(description='Acceso')
    def acceso_visible(self, obj):
        ahora = timezone.now()
        if obj.suscripcion_activa:
            return f'Paga ({obj.get_plan_display()})'
        if obj.exento_de_pago:
            return 'Exento de pago'
        if obj.gratis_hasta:
            fecha = timezone.localtime(obj.gratis_hasta).strftime('%d/%m/%Y')
            return f'Gratis hasta {fecha}' if obj.gratis_hasta > ahora else f'Gratis venció el {fecha}'
        return '—'

    @admin.display(description='Email', ordering='usuario__email')
    def email_visible(self, obj):
        return obj.usuario.email

    @admin.display(description='WhatsApp')
    def whatsapp_visible(self, obj):
        numero = obj.whatsapp_limpio()
        if not numero:
            return '—'
        codigo = obj.pais.codigo_telefono
        if codigo and not numero.startswith(codigo):
            # Sin el código de país, el link de WhatsApp de su perfil no funciona.
            return format_html(
                '<a href="https://wa.me/{}" target="_blank" rel="noopener" title="Le falta el código de país (+{}): '
                'el link de WhatsApp de su perfil no funciona. Avisale que lo corrija.">&#9888; {}</a>',
                numero, codigo, obj.whatsapp,
            )
        return format_html('<a href="https://wa.me/{}" target="_blank" rel="noopener">{}</a>', numero, obj.whatsapp)

    @admin.display(description='Alta', ordering='fecha_alta')
    def fecha_alta_visible(self, obj):
        return timezone.localtime(obj.fecha_alta).strftime('%d/%m/%y')

    @admin.display(description='Seguimiento')
    def seguimiento_visible(self, obj):
        if obj.no_enviar_seguimiento:
            return 'Pausado'
        if not obj.seguimientos_enviados:
            return '—'
        ultimo = timezone.localtime(obj.ultimo_seguimiento).strftime('%d/%m') if obj.ultimo_seguimiento else '?'
        return f'{obj.seguimientos_enviados} aviso(s) · último {ultimo}'

    @admin.display(description='Visitas (30 d)', ordering='visitas_30')
    def visitas_30_visible(self, obj):
        return obj.visitas_30 or 0

    @admin.display(description='Clicks WhatsApp (30 d)', ordering='clicks_wa_30')
    def clicks_wa_30_visible(self, obj):
        return obj.clicks_wa_30 or 0

    # ---- Seguimiento por mail de los perfiles sin publicar ----
    @admin.action(description='Pausar el seguimiento por mail')
    def pausar_seguimiento_action(self, request, queryset):
        hechos = queryset.update(no_enviar_seguimiento=True)
        self.message_user(request, f'Seguimiento pausado para {hechos} profesional(es).', level=messages.SUCCESS)

    @admin.action(description='Reanudar el seguimiento por mail (empieza de nuevo)')
    def reanudar_seguimiento_action(self, request, queryset):
        hechos = queryset.update(no_enviar_seguimiento=False, seguimientos_enviados=0, ultimo_seguimiento=None)
        self.message_user(request, f'Seguimiento reanudado para {hechos} profesional(es).', level=messages.SUCCESS)

    # ---- Publicar desde el admin (para los perfiles que armás vos y el profesional no publica) ----
    @admin.action(description='Publicar el perfil (dejarlo visible en el buscador)')
    def publicar_perfil_action(self, request, queryset):
        """Marca "quiere publicar" por el profesional. Para que se vea además tiene que estar completo y
        con acceso (pago, exento o período gratis): a los que no, se les avisa qué falta, en vez de
        dejar creer que quedaron visibles."""
        visibles, pendientes = 0, []
        for p in queryset.select_related('pais'):
            if not p.publicado_por_usuario:
                p.publicado_por_usuario = True
                p.save(update_fields=['publicado_por_usuario'])
            if p.publicado:
                visibles += 1
                continue
            motivos = list(p.faltantes_perfil)
            if not p.tiene_acceso:
                motivos.append('darle acceso (pago, exento de pago o período gratis)')
            pendientes.append(f'{p.nombre}: falta {", ".join(motivos)}')
        if visibles:
            self.message_user(request, f'Quedaron visibles en el buscador: {visibles}.', level=messages.SUCCESS)
        if pendientes:
            self.message_user(
                request,
                'Quedaron marcados para publicar pero todavía NO se ven (se publican solos cuando se resuelva): '
                + ' · '.join(pendientes),
                level=messages.WARNING,
            )

    @admin.action(description='Dejar de mostrar el perfil (despublicar)')
    def despublicar_perfil_action(self, request, queryset):
        hechos = queryset.update(publicado_por_usuario=False, fecha_publicado=None)
        self.message_user(request, f'Dejaron de mostrarse {hechos} perfil(es).', level=messages.SUCCESS)

    # ---- Período gratis (sin código): se le da a quien elijas, hasta la fecha que elijas ----
    @admin.action(description='Dar acceso gratis hasta una fecha…')
    def dar_gratis_hasta_action(self, request, queryset):
        """Deja a los profesionales tildados con el perfil habilitado sin pagar hasta el día
        elegido (mismo mecanismo que el código de fundador: `gratis_hasta`). A quien ya
        tiene la suscripción activa no se le toca nada."""
        form = GratisHastaForm(request.POST if 'apply' in request.POST else None)
        if 'apply' in request.POST and form.is_valid():
            fecha = form.cleaned_data['fecha']
            limite = timezone.make_aware(datetime.datetime.combine(fecha, datetime.time(23, 59, 59)))
            hechos = 0
            for p in queryset:
                if p.suscripcion_activa:
                    self.message_user(request, f'{p.nombre}: ya paga su suscripción, no se le cambió nada.', level=messages.WARNING)
                    continue
                p.gratis_hasta = limite
                p.recordatorio_vencimiento_enviado = False   # que vuelva a recibir el aviso de fin
                if not p.fecha_pago_confirmado:
                    p.fecha_pago_confirmado = timezone.now()   # referencia para el recordatorio de "completá tu perfil"
                p.save(update_fields=['gratis_hasta', 'recordatorio_vencimiento_enviado', 'fecha_pago_confirmado'])
                hechos += 1
            if hechos:
                self.message_user(
                    request, f'{hechos} profesional(es) con acceso gratis hasta el {fecha:%d/%m/%Y}.', level=messages.SUCCESS,
                )
            return None
        return self._pagina_gratis(request, queryset, form, 'dar')

    @admin.action(description='Quitar el período gratis…')
    def quitar_gratis_action(self, request, queryset):
        """Les saca el período gratis: si no tienen suscripción activa ni están exentos, el perfil
        deja de estar publicado en el acto. Pide confirmación por eso."""
        if 'apply' in request.POST:
            hechos = queryset.exclude(gratis_hasta__isnull=True).update(gratis_hasta=None)
            self.message_user(request, f'Se quitó el período gratis a {hechos} profesional(es).', level=messages.SUCCESS)
            return None
        return self._pagina_gratis(request, queryset, None, 'quitar')

    def _pagina_gratis(self, request, queryset, form, modo):
        contexto = {
            **self.admin_site.each_context(request),
            'title': 'Dar acceso gratis hasta una fecha' if modo == 'dar' else 'Quitar el período gratis',
            'queryset': queryset, 'form': form, 'modo': modo,
            'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
            'accion': 'dar_gratis_hasta_action' if modo == 'dar' else 'quitar_gratis_action',
            'media': self.media,
        }
        return TemplateResponse(request, 'admin/directorio/psicologo/gratis_hasta.html', contexto)

    # ---- Tareas que antes eran de consola: botones en el inicio del admin ----------------
    ETIQUETAS_SINCRONIZACION = {
        'activa': 'Con la suscripción al día (quedan publicados)',
        'en_gracia': 'Con el cobro rechazado, dentro de los días de gracia',
        'declinada': 'Despublicados por cobro rechazado',
        'baja': 'Dados de baja (cancelaron la suscripción)',
        'pendiente': 'Eligieron plan pero todavía no pagaron',
        'sin_suscripcion': 'Sin suscripción en dLocal Go',
        'exento': 'Exentos de pago',
        'error': 'No se pudieron revisar (mirá los logs)',
    }

    def get_urls(self):
        return [
            path('tareas/sincronizar/', self.admin_site.admin_view(self.sincronizar_view), name='directorio_psicologo_sincronizar'),
            path('tareas/recordatorios/', self.admin_site.admin_view(self.recordatorios_view), name='directorio_psicologo_recordatorios'),
            path('visitas/', self.admin_site.admin_view(self.visitas_view), name='directorio_psicologo_visitas'),
        ] + super().get_urls()

    def visitas_view(self, request):
        """Reporte de visitas reales (sin robots): páginas más vistas, visitas por profesional
        y visitas por día."""
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        contexto = {
            **self.admin_site.each_context(request),
            'title': 'Visitas', 'opts': self.model._meta, **visitas.reporte_general(),
        }
        return TemplateResponse(request, 'admin/directorio/psicologo/visitas.html', contexto)

    def _pagina_resultado(self, request, titulo, lineas, error=False, reenviar=False):
        contexto = {
            **self.admin_site.each_context(request),
            'title': titulo, 'lineas': lineas, 'error': error, 'reenviar': reenviar, 'opts': self.model._meta,
        }
        return TemplateResponse(request, 'admin/directorio/psicologo/resultado_tarea.html', contexto)

    @method_decorator(require_POST)
    def sincronizar_view(self, request):
        """Consulta a dLocal Go quién pagó y quién se dio de baja y actualiza las
        publicaciones (lo mismo que hacía `manage.py sincronizar_suscripciones`)."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        if not dlocal_go.conectado():
            return self._pagina_resultado(request, 'Sincronizar con dLocal Go',
                                          ['Faltan las claves de dLocal Go en Render (DLOCAL_GO_API_KEY / DLOCAL_GO_SECRET_KEY).'], error=True)
        try:
            resumen = suscripciones.sincronizar_todos()
        except dlocal_go.DLocalError as e:
            return self._pagina_resultado(request, 'Sincronizar con dLocal Go', [f'No se pudo hablar con dLocal Go: {e}'], error=True)
        if not resumen:
            lineas = ['Listo. Todavía no hay suscripciones en dLocal Go para revisar.']
        else:
            lineas = ['Listo. Esto es lo que encontré:']
            for estado, cantidad in sorted(resumen.items()):
                lineas.append(f'  • {self.ETIQUETAS_SINCRONIZACION.get(estado, estado)}: {cantidad}')
        return self._pagina_resultado(request, 'Sincronizar con dLocal Go', lineas)

    @method_decorator(require_POST)
    def recordatorios_view(self, request):
        """Muestra (modo=simular) o manda (modo=enviar) los mails de recordatorio:
        seguimiento a quien no publicó su perfil (cada 36 horas) y fin del período de fundador."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        enviar = request.POST.get('modo') == 'enviar'
        salida = StringIO()
        try:
            call_command('enviar_recordatorios', *(['--apply'] if enviar else []), stdout=salida)
        except Exception as e:
            return self._pagina_resultado(request, 'Recordatorios', [f'No se pudieron mandar los recordatorios: {e}'], error=True)
        lineas = [l for l in salida.getvalue().splitlines() if l.strip()]
        return self._pagina_resultado(
            request, 'Recordatorios enviados' if enviar else 'Recordatorios pendientes (todavía no se mandó nada)',
            lineas, reenviar=not enviar,
        )

    @admin.display(boolean=True)
    def publicado(self, obj):
        return obj.publicado

    def generar_imagenes_action(self, request, queryset):
        """Genera la historia de Instagram (1080x1920) de cada psicólogo
        seleccionado y las devuelve en un zip. Portado de atencionpsi.com.ar."""
        from .generador_imagenes import generar_imagen_story

        if 'apply' in request.POST:
            telefono_manual = request.POST.get('telefono_manual', '').strip()
            buf = BytesIO()
            with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
                for p in queryset:
                    nombre_slug = p.nombre.lower().replace(' ', '-')
                    story_img = generar_imagen_story(p, telefono_manual=telefono_manual or None)
                    story_buf = BytesIO()
                    story_img.save(story_buf, 'JPEG', quality=92)
                    zf.writestr(f'{nombre_slug}_historia.jpg', story_buf.getvalue())

            buf.seek(0)
            response = HttpResponse(buf.read(), content_type='application/zip')
            response['Content-Disposition'] = 'attachment; filename="historias_psicologos.zip"'
            return response

        context = {
            **self.admin_site.each_context(request),
            'title': 'Generar historias de Instagram',
            'queryset': queryset,
            'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
            'media': self.media,
        }
        return TemplateResponse(request, 'admin/generar_imagenes.html', context)

    generar_imagenes_action.short_description = 'Generar historia de Instagram'

    def generar_imagen_feed_action(self, request, queryset):
        """Genera el post de feed (1080x1350) de cada psicólogo seleccionado
        y los devuelve en un zip. Portado de atencionpsi.com.ar."""
        from .generador_imagenes import generar_imagen_feed

        if 'apply' in request.POST:
            buf = BytesIO()
            with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
                for p in queryset:
                    nombre_slug = p.nombre.lower().replace(' ', '-')
                    feed_img = generar_imagen_feed(p)
                    feed_buf = BytesIO()
                    feed_img.save(feed_buf, 'JPEG', quality=92)
                    zf.writestr(f'{nombre_slug}_feed.jpg', feed_buf.getvalue())

            buf.seek(0)
            response = HttpResponse(buf.read(), content_type='application/zip')
            response['Content-Disposition'] = 'attachment; filename="posts_feed_psicologos.zip"'
            return response

        context = {
            **self.admin_site.each_context(request),
            'title': 'Generar posts de feed de Instagram',
            'queryset': queryset,
            'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
            'media': self.media,
        }
        return TemplateResponse(request, 'admin/generar_imagen_feed.html', context)

    generar_imagen_feed_action.short_description = 'Generar post de feed de Instagram'

    def generar_historia_y_feed_action(self, request, queryset):
        """Genera la historia (1080x1920) Y el post de feed (1080x1350) de cada profesional seleccionado
        y las devuelve juntas en un solo zip (mucha gente lleva las dos)."""
        from .generador_imagenes import generar_imagen_feed, generar_imagen_story

        if 'apply' in request.POST:
            telefono_manual = request.POST.get('telefono_manual', '').strip()
            buf = BytesIO()
            with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
                for p in queryset:
                    nombre_slug = p.nombre.lower().replace(' ', '-')
                    for sufijo, imagen in (
                        ('historia', generar_imagen_story(p, telefono_manual=telefono_manual or None)),
                        ('feed', generar_imagen_feed(p)),
                    ):
                        imagen_buf = BytesIO()
                        imagen.save(imagen_buf, 'JPEG', quality=92)
                        zf.writestr(f'{nombre_slug}_{sufijo}.jpg', imagen_buf.getvalue())

            buf.seek(0)
            response = HttpResponse(buf.read(), content_type='application/zip')
            response['Content-Disposition'] = 'attachment; filename="historia_y_feed_psicologos.zip"'
            return response

        context = {
            **self.admin_site.each_context(request),
            'title': 'Generar historia y feed de Instagram',
            'queryset': queryset,
            'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
            'media': self.media,
        }
        return TemplateResponse(request, 'admin/generar_historia_y_feed.html', context)

    generar_historia_y_feed_action.short_description = 'Generar historia + feed de Instagram (las dos juntas)'

    def dar_de_baja_dlocal_action(self, request, queryset):
        """Cancela en dLocal Go la suscripción mensual (deja de cobrarse) y
        despublica al profesional. Los Términos dicen que la baja se pide por
        mail/WhatsApp, así que esto es lo que hace la dueña cuando se lo piden.
        Pide confirmación porque cancela un cobro real y no se puede deshacer
        desde acá (el profesional tendría que volver a suscribirse)."""
        if 'apply' in request.POST:
            for p in queryset:
                plan = PlanDLocal.objects.filter(pais=p.pais, plan=p.plan).first()
                if not (plan and p.dlocal_subscription_id.isdigit()):
                    self.message_user(
                        request, f'{p.nombre}: no tiene una suscripción real en dLocal Go (¿es de prueba o fundadora?).',
                        level=messages.WARNING,
                    )
                    continue
                try:
                    dlocal_go.desactivar_suscripcion(plan.dlocal_plan_id, int(p.dlocal_subscription_id))
                except dlocal_go.DLocalError as e:
                    self.message_user(request, f'{p.nombre}: no se pudo dar de baja en dLocal Go ({e}).', level=messages.ERROR)
                    continue
                p.suscripcion_activa = False
                p.save(update_fields=['suscripcion_activa'])
                self.message_user(request, f'{p.nombre}: suscripción dada de baja y perfil despublicado.', level=messages.SUCCESS)
            return None

        context = {
            **self.admin_site.each_context(request),
            'title': 'Dar de baja suscripciones en dLocal Go',
            'queryset': queryset,
            'action_checkbox_name': helpers.ACTION_CHECKBOX_NAME,
            'media': self.media,
        }
        return TemplateResponse(request, 'admin/confirmar_baja_dlocal.html', context)

    dar_de_baja_dlocal_action.short_description = 'Dar de baja la suscripción en dLocal Go (deja de cobrarse)'
