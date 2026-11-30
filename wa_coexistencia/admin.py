from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import path, reverse

from . import diagnostico
from .models import ConfiguracionWhatsApp, ContactoLinea, ContactoWhatsApp, EventoWebhook, LineaWhatsApp, RespuestaPais


class RespuestaPaisInline(admin.TabularInline):
    model = RespuestaPais
    extra = 1
    fields = ('pais', 'texto', 'archivo')


@admin.register(ConfiguracionWhatsApp)
class ConfiguracionWhatsAppAdmin(admin.ModelAdmin):
    """Una sola configuración: no se agrega ni se borra, se edita."""
    inlines = [RespuestaPaisInline]
    fieldsets = (
        (None, {'fields': ('activa', 'horas_entre_respuestas')}),
        ('Primer mensaje', {'fields': ('texto_bienvenida',)}),
        ('Segundo mensaje', {
            'fields': ('texto_otro_pais',),
            'description': 'El segundo mensaje depende del país de quien escribe (se detecta por el código del '
                           'teléfono de cada país). Cargá uno por país en la tabla de abajo.',
        }),
    )

    def has_add_permission(self, request):
        return not ConfiguracionWhatsApp.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ContactoWhatsApp)
class ContactoWhatsAppAdmin(admin.ModelAdmin):
    """Para ver si los mensajes llegan y si se responden. Solo lectura (se puede borrar a pedido de la persona)."""
    list_display = ('telefono', 'ultimo_mensaje', 'ultima_respuesta', 'ultimo_error')
    ordering = ('-ultimo_mensaje',)
    search_fields = ('telefono',)
    readonly_fields = ('telefono', 'ultimo_mensaje', 'ultima_respuesta', 'ultimo_error', 'creado')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(EventoWebhook)
class EventoWebhookAdmin(admin.ModelAdmin):
    """Cada llamada que recibió el webhook de WhatsApp y qué pasó. Arriba, un resumen de qué revisar primero.
    Solo lectura (se pueden borrar para limpiar). No guarda contenido de mensajes ni teléfonos."""
    change_list_template = 'admin/wa_coexistencia/eventowebhook/change_list.html'
    list_display = ('creado', 'metodo', 'resultado', 'detalle', 'mensajes', 'numero_id')
    list_filter = ('resultado', 'metodo')
    ordering = ('-creado',)
    readonly_fields = ('creado', 'metodo', 'resultado', 'detalle', 'mensajes', 'numero_id', 'agente')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        extra_context = dict(extra_context or {}, estado=diagnostico.estado())
        return super().changelist_view(request, extra_context=extra_context)


@admin.register(LineaWhatsApp)
class LineaWhatsAppAdmin(admin.ModelAdmin):
    """Otros números (hoy: Argentina) con su bienvenida y su archivo, solo para chats nuevos."""
    list_display = ('nombre', 'phone_number_id', 'activa', 'solo_chats_nuevos', 'contactos_visible')
    actions = ['cargar_existentes_action']
    fieldsets = (
        (None, {'fields': ('nombre', 'phone_number_id', 'activa', 'solo_chats_nuevos', 'horas_entre_respuestas')}),
        ('Qué se manda', {
            'fields': ('texto_bienvenida', 'archivo', 'texto_archivo'),
            'description': 'Primero sale la bienvenida y después el archivo (si cargaste uno), desde este mismo número.',
        }),
    )

    @admin.display(description='Contactos (existentes / total)')
    def contactos_visible(self, obj):
        total = obj.contactos.count()
        return f'{obj.contactos.filter(existente=True).count()} / {total}'

    @admin.action(description='Cargar chats que ya existían (pegar teléfonos)…')
    def cargar_existentes_action(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, 'Elegí una sola línea para cargar sus chats existentes.', level=messages.WARNING)
            return None
        return redirect(reverse('admin:wa_coexistencia_lineawhatsapp_existentes', args=[queryset.first().pk]))

    def get_urls(self):
        return [
            path('<int:pk>/existentes/', self.admin_site.admin_view(self.existentes_view),
                 name='wa_coexistencia_lineawhatsapp_existentes'),
        ] + super().get_urls()

    def existentes_view(self, request, pk):
        """Pegás teléfonos (uno por línea o separados por coma) y quedan como chats que ya existían: esas personas no
        reciben la bienvenida. Sirve para tus pacientes o contactos de antes de prender la automatización."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        linea = LineaWhatsApp.objects.get(pk=pk)
        if request.method == 'POST':
            numeros = set()
            for trozo in request.POST.get('telefonos', '').replace(',', '\n').replace(';', '\n').splitlines():
                digitos = ''.join(c for c in trozo if c.isdigit())
                if 8 <= len(digitos) <= 15:
                    numeros.add(digitos)
            for numero in numeros:
                ContactoLinea.objects.update_or_create(linea=linea, telefono=numero, defaults={'existente': True})
            self.message_user(request, f'Se cargaron {len(numeros)} chat(s) existente(s).', level=messages.SUCCESS)
            return redirect(reverse('admin:wa_coexistencia_contactolinea_changelist') + f'?linea__id__exact={linea.pk}')
        contexto = {**self.admin_site.each_context(request), 'linea': linea, 'title': f'Chats que ya existían — {linea.nombre}',
                    'opts': self.model._meta}
        return render(request, 'admin/wa_coexistencia/cargar_existentes.html', contexto)


@admin.register(ContactoLinea)
class ContactoLineaAdmin(admin.ModelAdmin):
    """Quién escribió a cada línea y si se le respondió. Solo lectura; se corrige con las acciones."""
    list_display = ('telefono', 'linea', 'existente', 'primer_mensaje', 'ultima_respuesta', 'ultimo_error')
    list_filter = ('linea', 'existente')
    search_fields = ('telefono',)
    ordering = ('-ultimo_mensaje',)
    actions = ['marcar_existentes_action', 'considerar_nuevos_action']
    readonly_fields = ('linea', 'telefono', 'existente', 'primer_mensaje', 'ultimo_mensaje', 'ultima_respuesta', 'ultimo_error', 'creado')

    def has_add_permission(self, request):
        return False

    @admin.action(description='Marcar como chat que ya existía (no recibe bienvenida)')
    def marcar_existentes_action(self, request, queryset):
        hechos = queryset.update(existente=True)
        self.message_user(request, f'{hechos} contacto(s) marcados como chats existentes.', level=messages.SUCCESS)

    @admin.action(description='Volver a considerar nuevo (recibe la bienvenida la próxima vez que escriba)')
    def considerar_nuevos_action(self, request, queryset):
        hechos = queryset.update(existente=False, ultima_respuesta=None, ultimo_error='')
        self.message_user(request, f'{hechos} contacto(s) vueltos a considerar nuevos.', level=messages.SUCCESS)
