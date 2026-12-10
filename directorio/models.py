import re
import secrets

from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify


class Pais(models.Model):
    """Cada país de la expansión vive acá, no en repos separados.
    El slug es el path público: atencionpsi.lat/<slug>/."""
    nombre = models.CharField(max_length=60)
    slug = models.SlugField(max_length=30, unique=True)
    codigo_iso = models.CharField('Código ISO', max_length=2, help_text='Ej: PE, UY, CL')
    bandera_emoji = models.CharField(
        max_length=8,
        help_text='Ej: 🇵🇪 -- ya no se usa para mostrar la bandera en el sitio (eso sale de bandera_svg), se mantiene solo de referencia'
    )
    moneda = models.CharField('Moneda', max_length=3, help_text='Código ISO de moneda, ej: PEN, UYU')
    simbolo_moneda = models.CharField('Símbolo de moneda', max_length=6, blank=True, help_text='Ej: S/, $U, $')
    # Código de discado de WhatsApp (sin "+") -- lo necesita el generador de
    # imágenes de Instagram para armar el teléfono con formato ("+51 9 ...")
    # a partir del WhatsApp que cada profesional ya carga sin el prefijo.
    codigo_telefono = models.CharField('Código telefónico de país', max_length=4, blank=True, help_text='Sin "+", ej: 51, 598, 56')
    activo = models.BooleanField(default=False, help_text='Recién se activa cuando el país está listo para mostrarse al público')
    orden = models.PositiveIntegerField(default=0)

    # Argentina no vive en esta base -- sigue siendo atencionpsi.com.ar,
    # un proyecto totalmente aparte. Para que su bandera aparezca en el hub
    # y el menú junto a las demás sin que nadie termine en un buscador
    # interno vacío, se marca como "externo" y linkea directo afuera.
    es_externo = models.BooleanField(
        'Es un sitio externo (no vive en este proyecto)', default=False,
        help_text='Marcar para Argentina: la bandera linkea directo a url_externa en vez de abrir el buscador de acá'
    )
    url_externa = models.URLField(
        'URL externa', blank=True,
        help_text='Solo si "Es un sitio externo" está tildado, ej: https://atencionpsi.com.ar'
    )

    # Cada país llama distinto a la habilitación profesional -- mostrar el
    # rótulo correcto en el perfil público es lo que le da seriedad al perfil
    # ante un paciente de ese país. Confirmado por país (2026-08-11):
    # Perú = colegiatura (CPsP), Uruguay = matrícula (Colegio de Psicólogos),
    # Chile = registro RNPI (la colegiatura es voluntaria, no es la credencial
    # oficial), México = cédula profesional (SEP), Colombia = tarjeta
    # profesional (COLPSIC).
    acepta_centros = models.BooleanField(
        'Acepta centros especializados', default=False,
        help_text='Habilita el registro de centros (clínicas, institutos) en /portal/<país>/registro-centros/. '
                  'Los centros figuran en el buscador junto a los profesionales y pagan los mismos planes.',
    )
    etiqueta_matricula = models.CharField(
        'Etiqueta de habilitación profesional', max_length=60, default='N° de Matrícula',
        help_text='Ej: "N° de Colegiatura", "N° de Matrícula", "N° de Cédula Profesional"'
    )
    muestra_precio_sesion = models.BooleanField(
        'Mostrar precio de sesión en el perfil', default=False,
        help_text='Convención de mercado: en Perú se acostumbra publicar el costo de la sesión en el perfil, en otros países no'
    )

    # Dos planes reales (2026-09-09): Básico (perfil publicado y optimizado
    # para Google) y Premium (Básico + agenda de turnos online + el perfil
    # entra en la pauta paga de atencionpsi.lat que se promociona en ese
    # país -- no es una cuenta de Instagram separada por país). Precios en
    # moneda local, sin decimales -- así se cargan en los tres países
    # activos hoy. En 0 para los que todavía no tienen plan (inactivos o
    # externos).
    precio_basico = models.PositiveIntegerField(
        'Precio Plan Básico (moneda local)', default=0,
        help_text='En la moneda de este país, sin decimales. Ej: 49 (soles), 590 (pesos uruguayos)'
    )
    precio_premium = models.PositiveIntegerField(
        'Precio Plan Premium (moneda local)', default=0,
        help_text='Básico + agenda de turnos online + entra en la pauta paga de atencionpsi.lat en ese país'
    )

    class Meta:
        verbose_name = 'País'
        verbose_name_plural = 'Países'
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre

    @property
    def bandera_svg(self):
        """Ícono de bandera real (SVG en static/img/flags/) en vez del emoji
        -- en Windows los emoji de bandera a veces se ven como el código de
        país en texto plano en lugar de la bandera."""
        return f'img/flags/{self.codigo_iso.lower()}.svg'

    @property
    def ciudad_ejemplo(self):
        """Ciudad de referencia para el copy de marketing del Plan Básico:
        "te van a encontrar cuando busquen 'psicólogo en tu ciudad' (por ejemplo,
        'psicólogo en Lima')". Va SOLO como ejemplo -- si el copy nombra una
        ciudad sin más, la gente entiende que el plan sirve solo para esa ciudad.
        Es la capital/ciudad más grande de cada país, la que más se escribe en Google."""
        return {
            'peru': 'Lima', 'uruguay': 'Montevideo', 'chile': 'Santiago',
            'argentina': 'Buenos Aires', 'colombia': 'Bogotá', 'mexico': 'Ciudad de México',
        }.get(self.slug, self.nombre)


class Orientacion(models.Model):
    nombre = models.CharField(max_length=60, unique=True)
    orden = models.PositiveIntegerField(default=0)
    # Lo que un profesional escribe a mano ("¿no está en la lista?") nace
    # pendiente: lo ve solo él hasta que la dueña lo apruebe desde el admin
    # (2026-10-02). Lo cargado por ella o sembrado por migración es aprobado.
    aprobado = models.BooleanField(
        default=True, help_text='Si está en False, lo propuso un profesional y solo lo ve él hasta que lo apruebes'
    )
    propuesto_por = models.ForeignKey(
        'Psicologo', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Propuesto por',
    )

    class Meta:
        verbose_name = 'Orientación'
        verbose_name_plural = 'Orientaciones'
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre


class Publico(models.Model):
    nombre = models.CharField(max_length=60, unique=True)
    orden = models.PositiveIntegerField(default=0)
    aprobado = models.BooleanField(
        default=True, help_text='Si está en False, lo propuso un profesional y solo lo ve él hasta que lo apruebes'
    )
    propuesto_por = models.ForeignKey(
        'Psicologo', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Propuesto por',
    )

    class Meta:
        verbose_name = 'Público'
        verbose_name_plural = 'Públicos'
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre


class Especialidad(models.Model):
    """Temas de consulta ("Ansiedad", "Duelo", "Autoestima"...): lo que la gente
    busca en Google ("psicólogo para ansiedad"). Es distinto de la Orientación
    (el enfoque teórico: psicoanálisis, TCC...) y del Público (a quién atiende).
    Misma moderación que las otras listas: lo que un profesional escribe a mano
    nace pendiente y lo ve solo él hasta que se aprueba."""
    nombre = models.CharField(max_length=80, unique=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    orden = models.PositiveIntegerField(default=0)
    aprobado = models.BooleanField(
        default=True, help_text='Si está en False, la propuso un profesional y solo la ve él hasta que la apruebes'
    )
    propuesto_por = models.ForeignKey(
        'Psicologo', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Propuesta por',
    )

    class Meta:
        verbose_name = 'Especialidad'
        verbose_name_plural = 'Especialidades'
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.nombre) or 'especialidad'
            self.slug, n = base, 2
            while Especialidad.objects.filter(slug=self.slug).exclude(pk=self.pk).exists():
                self.slug, n = f'{base}-{n}', n + 1
        super().save(*args, **kwargs)


class Ciudad(models.Model):
    """Ciudades que el profesional puede elegir en su perfil, por país. Antes
    era texto libre (Psicologo.ciudad) -- escribir a mano daba "Lima",
    "lima " y "LIMA" como tres ciudades distintas en el filtro del buscador.
    Psicologo.ciudad sigue guardando el nombre como texto (no es una FK), esta
    tabla es la lista de opciones y de cuáles están aprobadas para mostrarse."""
    pais = models.ForeignKey(Pais, on_delete=models.CASCADE, related_name='ciudades')
    nombre = models.CharField(max_length=100)
    orden = models.PositiveIntegerField(default=0)
    aprobado = models.BooleanField(
        default=True, help_text='Si está en False, la propuso un profesional y solo la ve él hasta que la apruebes'
    )
    propuesto_por = models.ForeignKey(
        'Psicologo', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='Propuesta por',
    )
    # Para la página "Psicólogos en <ciudad>" (/<país>/psicologos-en-<slug>/).
    slug = models.SlugField(max_length=120, blank=True)

    class Meta:
        verbose_name = 'Ciudad'
        verbose_name_plural = 'Ciudades'
        ordering = ['pais', 'orden', 'nombre']
        constraints = [models.UniqueConstraint(fields=['pais', 'nombre'], name='ciudad_unica_por_pais')]

    def __str__(self):
        return f'{self.nombre} ({self.pais.codigo_iso})'

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.nombre) or 'ciudad'
            self.slug, n = base, 2
            while Ciudad.objects.filter(pais_id=self.pais_id, slug=self.slug).exclude(pk=self.pk).exists():
                self.slug, n = f'{base}-{n}', n + 1
        super().save(*args, **kwargs)


class CodigoFundador(models.Model):
    """Código para los primeros profesionales ("fundadores"): al registrarse
    con él tienen N meses gratis (`Psicologo.gratis_hasta`). Pasado ese plazo
    el perfil se despublica solo, salvo que activen la suscripción. Se genera
    uno por profesional (usos_maximos=1) para saber a quién se le dio y que no
    circule."""
    ALFABETO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'   # sin 0/O/1/I: se dictan por WhatsApp

    codigo = models.CharField(max_length=30, unique=True, blank=True, help_text='Vacío = se genera uno solo')
    pais = models.ForeignKey(
        Pais, null=True, blank=True, on_delete=models.CASCADE, related_name='codigos_fundador',
        help_text='Vacío = vale en cualquier país',
    )
    meses_gratis = models.PositiveSmallIntegerField(default=3)
    usos_maximos = models.PositiveSmallIntegerField(default=1)
    canjeable_hasta = models.DateField(null=True, blank=True, help_text='Último día para registrarse con este código (vacío = sin límite)')
    nota = models.CharField(max_length=120, blank=True, help_text='Para quién es (ej: nombre del profesional)')
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Código de fundador'
        verbose_name_plural = 'Códigos de fundador'
        ordering = ['-creado_en', 'codigo']

    def __str__(self):
        return self.codigo

    @classmethod
    def nuevo_texto(cls):
        while True:
            texto = 'FUNDADOR-' + ''.join(secrets.choice(cls.ALFABETO) for _ in range(6))
            if not cls.objects.filter(codigo=texto).exists():
                return texto

    def save(self, *args, **kwargs):
        self.codigo = (self.codigo or '').strip().upper() or self.nuevo_texto()
        super().save(*args, **kwargs)

    @property
    def usos(self):
        return self.psicologos.count()

    def motivo_de_rechazo(self, pais=None):
        """Texto para mostrarle al profesional si no se puede usar, o None."""
        if not self.activo:
            return 'Ese código ya no está activo.'
        if self.canjeable_hasta and timezone.localdate() > self.canjeable_hasta:
            return 'Ese código venció.'
        if self.usos >= self.usos_maximos:
            return 'Ese código ya fue utilizado.'
        if self.pais_id and pais and self.pais_id != pais.pk:
            return f'Ese código es para {self.pais.nombre}.'
        return None


class Psicologo(models.Model):
    MODALIDAD_CHOICES = [
        ('online', 'Online'),
        ('presencial', 'Presencial'),
        ('ambas', 'Online y presencial'),
    ]

    usuario = models.OneToOneField(User, on_delete=models.CASCADE, related_name='psicologo')
    pais = models.ForeignKey(Pais, on_delete=models.PROTECT, related_name='psicologos')

    nombre = models.CharField(max_length=150)
    # La etiqueta que ve el paciente ("N° de Colegiatura", "N° de Matrícula", etc.)
    # sale de pais.etiqueta_matricula, no de acá -- este campo solo guarda el número.
    matricula = models.CharField('N° de habilitación profesional', max_length=60)
    # Un centro especializado (clínica, instituto) es una ficha como la de un profesional: aparece en el buscador,
    # paga los mismos planes y se arma igual. Cambia el documento (RUC en vez de matrícula) y suma la dirección.
    TIPO_CHOICES = [('profesional', 'Profesional'), ('centro', 'Centro especializado')]
    tipo = models.CharField('Tipo de ficha', max_length=12, choices=TIPO_CHOICES, default='profesional', db_index=True)
    ruc = models.CharField('RUC del centro', max_length=20, blank=True, db_index=True)
    ruc_verificado = models.BooleanField(
        'RUC verificado', default=False,
        help_text='Tildalo después de comprobar el RUC en SUNAT. Es lo que muestra el sello «RUC verificado» en el perfil público.',
    )
    direccion = models.CharField('Dirección', max_length=200, blank=True)
    whatsapp = models.CharField(max_length=30)
    ciudad = models.CharField(max_length=100, blank=True)
    modalidad = models.CharField(max_length=12, choices=MODALIDAD_CHOICES, default='online')
    foto = models.ImageField(upload_to='psicologos/', blank=True, null=True)
    bio = models.TextField(blank=True)
    docencia = models.TextField('Docencia', blank=True, help_text='Un párrafo con la experiencia dando clases/formación a otros, si tiene')
    hace_factura = models.BooleanField(
        'Hago factura para reintegro', default=False,
        help_text='Tildalo si emitís factura o recibo oficial que tus pacientes puedan presentar para pedir reintegro a su '
                  'seguro de salud o a su empleador. Se muestra con un tilde en tu perfil público.',
    )
    precio_sesion = models.DecimalField(
        'Precio de sesión', max_digits=8, decimal_places=2, null=True, blank=True,
        help_text='Opcional. Se muestra en tu perfil público.'
    )

    # Rango aproximado, no un conteo exacto -- es autodeclarado en el
    # registro (todavía no hay turnos reales pasando por la plataforma para
    # medirlo solos). Se usa para mostrar "Más de X sesiones atendidas en su
    # trayectoria" en el perfil (nunca "a través de Atención Psi", sería
    # engañoso) y para sumar un total agregado en el buscador/hub. Opcional
    # -- no bloquea la publicación si no lo contesta.
    SESIONES_CHOICES = [
        (100, 'Más de 100'),
        (500, 'Más de 500'),
        (1000, 'Más de 1.000'),
        (2000, 'Más de 2.000'),
    ]
    sesiones_atendidas = models.PositiveIntegerField(
        'Sesiones atendidas (aprox.)', choices=SESIONES_CHOICES, null=True, blank=True,
        help_text='Elegí el rango que mejor represente tu trayectoria profesional (no hace falta ser exacto).'
    )

    orientaciones = models.ManyToManyField(Orientacion, blank=True, related_name='psicologos')
    publicos = models.ManyToManyField(Publico, blank=True, related_name='psicologos')
    especialidades = models.ManyToManyField(Especialidad, blank=True, related_name='psicologos')

    # Pago y publicación -- a diferencia de atencionpsi.com.ar, acá nadie
    # aprueba el alta a mano. Pero a diferencia de lo que se pensó al
    # principio, publicar NO es automático apenas se cumplen los requisitos:
    # el profesional tiene que tocar "Publicar mi perfil" él mismo (decisión
    # de la dueña, 2026-08-11) -- así puede revisar cómo queda antes de que
    # lo vea un paciente. Si más adelante deja de pagar o el perfil queda
    # incompleto, la propiedad `publicado` lo oculta solo, sin que haga falta
    # que alguien lo despublique a mano.
    suscripcion_activa = models.BooleanField(default=False)
    dlocal_subscription_id = models.CharField(max_length=100, blank=True)
    # Desde cuándo viene rechazado el cobro mensual (None si está al día).
    # Ver directorio/suscripciones.py: no se despublica de entrada, hay días
    # de gracia (settings.DLOCAL_GO_DIAS_DE_GRACIA).
    pago_declinado_desde = models.DateTimeField(null=True, blank=True)
    publicado_por_usuario = models.BooleanField('Publicado por el profesional', default=False)
    # Cuándo se marcó "publicado" (por el profesional o desde el admin). Se completa y se borra solo en save(); el admin
    # lo usa para ordenar la lista. Ojo: es el momento de "quiero publicar", no el de la primera vez que se vio en el buscador
    # (eso además exige perfil completo y acceso).
    fecha_publicado = models.DateTimeField('Fecha en que se publicó', null=True, blank=True, editable=False)
    # Usuario de Instagram (sin arroba) y, solo en el Plan Premium, si quiere
    # que lo sumemos como colaborador/a (Collab) en las publicaciones.
    instagram = models.CharField('Usuario de Instagram', max_length=30, blank=True)
    quiere_colaborar = models.BooleanField(
        'Quiere ser colaborador/a en Instagram', default=False,
        help_text='Solo Plan Premium: lo sumamos como colaborador/a (Collab) en las publicaciones de Atención Psi',
    )

    # Solo Plan Premium: link a la agenda que el profesional ya usa por fuera (Encuadrado,
    # Calendly, "citas" de Google Calendar, etc.). Si está cargado, el botón "Reservar turno"
    # de su perfil lleva ahí en vez de a la agenda de Atención Psi. Ver `agenda_externa`.
    link_agenda_externa = models.URLField('Link a tu agenda externa', max_length=300, blank=True)
    # Clave secreta de su calendario personal (feed .ics que se suscribe en Google Calendar).
    # Se crea la primera vez que la pide y se puede renovar si se filtra.
    token_calendario = models.CharField(max_length=64, blank=True, editable=False, db_index=True)

    # Recorrido nuevo (desde el 06/11/2026): registro, confirmar el email, ELEGIR PLAN Y PAGAR y recién
    # después armar el perfil. Se activa solo en las cuentas que se crean desde esa fecha (ver
    # portal/views.py::registro): las que ya existían siguen pudiendo armar el perfil antes de pagar.
    plan_primero = models.BooleanField(
        'Tiene que pagar antes de armar el perfil', default=False,
        help_text='Las cuentas nuevas lo tienen tildado: no pueden armar el perfil hasta activar un plan. '
                  'Destildalo para dejar entrar a alguien sin pagar.',
    )

    PLAN_CHOICES = [
        ('basico', 'Básico'),
        ('premium', 'Premium'),
    ]
    # Elegido en el checkout -- todavía no habilita/deshabilita nada por sí
    # solo (ver comentario de `destacado` más abajo), pero de acá sale qué le
    # cobra dLocal Go y es la base para diferenciar funcionalidad más
    # adelante (ej: agenda de turnos solo Premium).
    plan = models.CharField('Plan contratado', max_length=10, choices=PLAN_CHOICES, default='basico')

    # Excepción para las profesionales "fundadoras" reclutadas a pulmón antes
    # de tener el cobro automático andando -- ver plan de captación.
    exento_de_pago = models.BooleanField('Exenta de pago (fundadora)', default=False)

    # Período gratis de los fundadores (ver CodigoFundador). A diferencia de
    # exento_de_pago, que es para siempre, este vence: pasada la fecha, si no
    # activó la suscripción, el perfil deja de publicarse.
    codigo_fundador = models.ForeignKey(
        'CodigoFundador', null=True, blank=True, on_delete=models.SET_NULL, related_name='psicologos',
        verbose_name='Código de fundador usado',
    )
    gratis_hasta = models.DateTimeField('Gratis hasta', null=True, blank=True)
    recordatorio_vencimiento_enviado = models.BooleanField(default=False)

    # Mismo patrón que atencionpsi.com.ar: curación manual desde el admin
    # para la sección "Psicólogos destacados" del home de cada país -- no
    # depende del plan pagado (todavía no hay distinción de plan real en el
    # sistema, ver Pais.precio_premium).
    destacado = models.BooleanField('Destacado en el home', default=False)

    # Consentimiento explícito pedido por dLocal Go en el registro -- queda
    # la fecha como registro de cuándo se aceptó, no solo el hecho de que se
    # tildó el checkbox alguna vez.
    terminos_aceptados_en = models.DateTimeField('Términos aceptados el', null=True, blank=True)

    fecha_alta = models.DateTimeField(auto_now_add=True)
    # Se completa cuando dLocal confirma el primer pago (o al marcar
    # exento_de_pago a mano) -- de acá salen los 24hs para el recordatorio
    # de "completá tu perfil", separado del recordatorio de "completá el pago"
    # que se mide desde fecha_alta.
    fecha_pago_confirmado = models.DateTimeField(null=True, blank=True)
    recordatorio_pago_enviado = models.BooleanField(default=False)
    # Segundo aviso, a los 7 días de registrarse sin plan (el primero es a los 2).
    recordatorio_pago_2_enviado = models.BooleanField(default=False)
    # Seguimiento por mail a quien todavía no publicó (ver management/commands/enviar_recordatorios.py):
    # cuántos avisos se le mandaron, cuándo fue el último y si se lo pausó a mano.
    seguimientos_enviados = models.PositiveSmallIntegerField('Avisos de seguimiento enviados', default=0)
    ultimo_seguimiento = models.DateTimeField('Último aviso de seguimiento', null=True, blank=True)
    no_enviar_seguimiento = models.BooleanField(
        'No enviar avisos de seguimiento', default=False,
        help_text='Tildalo si la persona pidió no recibir más estos mails.',
    )
    recordatorio_perfil_enviado = models.BooleanField(default=False)

    class Meta:
        verbose_name = 'Psicólogo'
        verbose_name_plural = 'Psicólogos'
        ordering = ['nombre']

    def __str__(self):
        return f'{self.nombre} ({self.pais.codigo_iso})'

    def whatsapp_limpio(self):
        """Solo dígitos, sin espacios/guiones/paréntesis -- lo necesitan
        tanto el link de wa.me del perfil público como el generador de
        imágenes de Instagram (directorio/generador_imagenes.py)."""
        import re
        return re.sub(r'\D', '', self.whatsapp or '')

    def save(self, *args, **kwargs):
        # Si la marcan exenta a mano (fundadora) sin pasar por dLocal, igual
        # necesita una fecha de referencia para el recordatorio de "completá
        # tu perfil" -- si no, nunca se dispara.
        if self.exento_de_pago and not self.fecha_pago_confirmado:
            from django.utils import timezone
            self.fecha_pago_confirmado = timezone.now()
        # La fecha de publicación acompaña al casillero: se anota al marcarlo y se borra al desmarcarlo.
        cambio_fecha = False
        if self.publicado_por_usuario and not self.fecha_publicado:
            from django.utils import timezone
            self.fecha_publicado, cambio_fecha = timezone.now(), True
        elif not self.publicado_por_usuario and self.fecha_publicado:
            self.fecha_publicado, cambio_fecha = None, True
        campos = kwargs.get('update_fields')
        if cambio_fecha and campos is not None:
            kwargs['update_fields'] = list(campos) + ['fecha_publicado']
        super().save(*args, **kwargs)

    def activar_suscripcion(self, dlocal_subscription_id='', plan=''):
        """Llamado por el webhook de dLocal cuando confirma el primer pago
        (y, mientras esa integración no esté lista, por el checkout
        simulado). Idempotente: si ya estaba activa no pisa
        fecha_pago_confirmado de nuevo."""
        from django.utils import timezone
        if not self.suscripcion_activa:
            self.suscripcion_activa = True
            self.fecha_pago_confirmado = timezone.now()
        if dlocal_subscription_id:
            self.dlocal_subscription_id = dlocal_subscription_id
        if plan in dict(self.PLAN_CHOICES):
            self.plan = plan
        self.save()

    def canjear_codigo_fundador(self, codigo):
        """Le da el período gratis del código (desde ahora). No valida: eso lo
        hace CodigoFundador.motivo_de_rechazo antes de llamar."""
        from dateutil.relativedelta import relativedelta
        ahora = timezone.now()
        self.codigo_fundador = codigo
        self.gratis_hasta = ahora + relativedelta(months=codigo.meses_gratis)
        # Mismo criterio que exento_de_pago: sin esta fecha no se dispara el
        # recordatorio de "completá tu perfil".
        if not self.fecha_pago_confirmado:
            self.fecha_pago_confirmado = ahora
        self.save()

    @property
    def en_periodo_fundador(self):
        return bool(self.gratis_hasta and self.gratis_hasta > timezone.now())

    @property
    def tiene_acceso(self):
        """Pagó, está exenta o está dentro de su período gratis de fundador."""
        return self.suscripcion_activa or self.exento_de_pago or self.en_periodo_fundador

    @property
    def puede_publicar(self):
        """Cumple los requisitos para publicar (tiene acceso y completó el
        perfil) -- todavía no significa que esté visible: falta que el
        profesional toque "Publicar". Al vencer el período de fundador esto
        pasa a False solo y el perfil se despublica."""
        return self.tiene_acceso and self.perfil_completo

    @property
    def publicado(self):
        """Visible en el buscador público. Se apaga solo si deja de cumplir
        los requisitos (por ejemplo, se le corta la suscripción), aunque en
        su momento haya tocado "Publicar"."""
        return self.publicado_por_usuario and self.puede_publicar

    def resenas_publicas(self):
        """Las opiniones que el profesional aprobó (lo único que ve el público), de la más nueva a la más vieja."""
        return list(self.resenas.filter(estado='aprobada'))

    @property
    def resenas_pendientes(self):
        """Cuántas opiniones esperan que el profesional las apruebe o rechace (el aviso del portal)."""
        return self.resenas.filter(estado='pendiente').count()

    @property
    def es_centro(self):
        return self.tipo == 'centro'

    @property
    def documento(self):
        """El número que identifica a quien atiende: la matrícula de un profesional o el RUC de un centro."""
        return self.ruc if self.es_centro else self.matricula

    @property
    def etiqueta_documento(self):
        return 'RUC' if self.es_centro else self.pais.etiqueta_matricula

    @property
    def perfil_completo(self):
        campos_obligatorios = [self.nombre, self.documento, self.whatsapp, self.foto, self.bio]
        return all(campos_obligatorios) and self.orientaciones.exists()

    @property
    def faltantes_perfil(self):
        """Qué le falta al perfil para estar completo, en palabras para mostrarle al
        profesional. Mismas reglas que `perfil_completo` (hay un test que las compara)."""
        faltan = []
        centro = self.es_centro
        if not self.nombre:
            faltan.append('el nombre del centro' if centro else 'tu nombre')
        if not self.documento:
            faltan.append(self.etiqueta_documento)
        if not self.whatsapp:
            faltan.append('tu WhatsApp')
        if not self.foto:
            faltan.append('el logo o una foto del centro' if centro else 'tu foto')
        if not self.bio:
            faltan.append('la presentación del centro' if centro else 'tu descripción')
        if not self.orientaciones.exists():
            faltan.append('al menos una orientación')
        return faltan

    # ── Lo que ve el público ──────────────────────────────────────────────
    # Orientaciones, públicos y ciudad que el profesional escribió a mano
    # quedan pendientes hasta que la dueña los apruebe -- mientras tanto solo
    # los ve él (en su portal). Todo lo público (tarjetas, perfil, filtros,
    # imágenes de Instagram) tiene que pasar por estas propiedades en vez de
    # leer las relaciones directo. Se filtran en Python, no con .filter(), a
    # propósito: así reusan el prefetch_related que ya hacen las vistas.

    @property
    def orientaciones_publicas(self):
        return [o for o in self.orientaciones.all() if o.aprobado]

    @property
    def especialidades_publicas(self):
        return [e for e in self.especialidades.all() if e.aprobado]

    @property
    def nombre_corto(self):
        """Primer nombre sin el título ("Lic. María Gonzales" -> "María"), para saludar."""
        sin_titulo = re.sub(r'^\s*((lic|licda|mg|mag|dr|dra|ps|psic|psi|mgtr|mtro|mtra)\.?\s+)+', '', self.nombre or '', flags=re.I).strip()
        partes = sin_titulo.split() or (self.nombre or '').split()
        return partes[0] if partes else ''

    @property
    def slug_url(self):
        """Nombre sin el título ("Lic.", "Mg.", "Dr."...) + id, para una URL con
        el nombre adentro (/peru/psicologo/maria-gonzales-3/). El id del final
        es lo que identifica al perfil: si el nombre cambia, la URL vieja
        redirige a la nueva en vez de dar 404."""
        sin_titulo = re.sub(r'^\s*((lic|licda|mg|mag|dr|dra|ps|psic|psi|mgtr|mtro|mtra)\.?\s+)+', '', self.nombre or '', flags=re.I)
        return f'{slugify(sin_titulo) or "psicologo"}-{self.pk}'

    @property
    def url_publica(self):
        return reverse('perfil_psicologo', args=[self.pais.slug, self.slug_url])

    @property
    def es_premium(self):
        return self.plan == 'premium'

    @property
    def agenda_externa(self):
        """Link a su agenda externa, solo si es Premium (si baja de plan, el link queda guardado
        pero deja de mostrarse)."""
        return self.link_agenda_externa if self.es_premium else ''

    def renovar_token_calendario(self):
        """Crea (o reemplaza) la clave de su calendario personal. Al reemplazarla, el link anterior
        deja de funcionar."""
        self.token_calendario = secrets.token_urlsafe(32)
        self.save(update_fields=['token_calendario'])
        return self.token_calendario

    def asegurar_token_calendario(self):
        return self.token_calendario or self.renovar_token_calendario()

    @property
    def publicos_publicos(self):
        return [pu for pu in self.publicos.all() if pu.aprobado]

    @property
    def ciudad_publica(self):
        """La ciudad solo se oculta si hay una Ciudad pendiente con ese nombre
        en el país -- un valor que no está en la tabla (cargado antes de que
        existiera, o a mano desde el admin) se muestra como siempre."""
        if not self.ciudad:
            return ''
        if not hasattr(self, '_ciudad_publica_cache'):
            pendiente = Ciudad.objects.filter(
                pais_id=self.pais_id, nombre__iexact=self.ciudad, aprobado=False,
            ).exists()
            self._ciudad_publica_cache = '' if pendiente else self.ciudad
        return self._ciudad_publica_cache


class Formacion(models.Model):
    """Un renglón de la lista de formación del perfil (título, posgrado,
    curso, workshop, etc.) -- el profesional carga los que quiera, en el
    orden que quiera, mismo patrón que se ve en perfiles de la competencia
    en Perú (título, profesorado, posgrado, cursos sueltos, todo mezclado
    en una sola lista numerada)."""
    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name='formaciones')
    descripcion = models.CharField(max_length=300, help_text='Ej: "Licenciada en Psicología. Universidad X"')
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Formación'
        verbose_name_plural = 'Formaciones'
        ordering = ['orden', 'id']

    def __str__(self):
        return self.descripcion[:60]


class PlanDLocal(models.Model):
    """Un plan de suscripción creado en dLocal Go: uno por país y por nivel
    (Básico/Premium), en la moneda local de ese país. Se crean una sola vez
    con `manage.py crear_planes_dlocal --apply` y de acá sale el link de pago
    (subscribe_url) al que se manda al profesional desde el checkout."""
    pais = models.ForeignKey(Pais, on_delete=models.CASCADE, related_name='planes_dlocal')
    plan = models.CharField(max_length=10, choices=Psicologo.PLAN_CHOICES)
    dlocal_plan_id = models.PositiveIntegerField('ID del plan en dLocal Go')
    plan_token = models.CharField(max_length=100)
    subscribe_url = models.URLField(max_length=300)
    monto = models.PositiveIntegerField(help_text='Monto mensual con el que se creó, en moneda local')
    moneda = models.CharField(max_length=3)
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Plan en dLocal Go'
        verbose_name_plural = 'Planes en dLocal Go'
        constraints = [models.UniqueConstraint(fields=['pais', 'plan'], name='plan_dlocal_unico_por_pais')]

    def __str__(self):
        return f'{self.get_plan_display()} {self.pais.codigo_iso} ({self.moneda} {self.monto})'


class Visita(models.Model):
    """Visitas reales por página y por día (sin robots). Ver directorio/middleware.py."""
    fecha = models.DateField()
    pagina = models.CharField(max_length=200)
    cantidad = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['fecha', 'pagina'], name='visita_unica_por_dia_y_pagina')]
        ordering = ['-fecha', '-cantidad']
        verbose_name = 'Visita por página'
        verbose_name_plural = 'Visitas por página'

    def __str__(self):
        return f'{self.fecha} | {self.pagina} ({self.cantidad})'


class VisitaPerfil(models.Model):
    """Visitas reales al perfil público de cada profesional, por día (sin robots, sin las del
    propio profesional ni las de quien administra el sitio)."""
    fecha = models.DateField()
    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name='visitas_perfil')
    cantidad = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['fecha', 'psicologo'], name='visita_perfil_unica_por_dia')]
        ordering = ['-fecha']
        verbose_name = 'Visita a un perfil'
        verbose_name_plural = 'Visitas a perfiles'

    def __str__(self):
        return f'{self.fecha} | {self.psicologo.nombre} ({self.cantidad})'


class ClickWhatsApp(models.Model):
    """Clicks reales en el botón de WhatsApp de un profesional, por día y por lugar del sitio (sin
    robots, sin los del propio profesional ni los de quien administra el sitio). Ver
    directorio/views.py::ir_a_whatsapp."""
    ORIGEN_CHOICES = [
        ('perfil', 'Perfil'),
        ('buscador', 'Buscador / tarjeta'),
    ]
    fecha = models.DateField()
    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name='clicks_whatsapp')
    origen = models.CharField(max_length=10, choices=ORIGEN_CHOICES, default='buscador')
    cantidad = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['fecha', 'psicologo', 'origen'], name='click_whatsapp_unico_por_dia')]
        ordering = ['-fecha']
        verbose_name = 'Click en WhatsApp'
        verbose_name_plural = 'Clicks en WhatsApp'

    def __str__(self):
        return f'{self.fecha} | {self.psicologo.nombre} · {self.get_origen_display()} ({self.cantidad})'


class Resena(models.Model):
    """Opinión de un paciente sobre un profesional. Nace PENDIENTE y solo se ve en el perfil público cuando
    el propio profesional la aprueba desde su portal (Opiniones): así nadie aparece con comentarios que no
    quiso mostrar. Las puede dejar el paciente desde el perfil o cargarlas la dueña (por ejemplo las que ya
    tenía el profesional en otra plataforma, con su permiso: ver el comando `importar_resenas`)."""
    PENDIENTE, APROBADA, RECHAZADA = 'pendiente', 'aprobada', 'rechazada'
    ESTADOS = [(PENDIENTE, 'Pendiente de aprobar'), (APROBADA, 'Aprobada (se ve)'), (RECHAZADA, 'Rechazada (no se ve)')]

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name='resenas')
    autor = models.CharField(
        'Nombre de quien opina', max_length=60,
        help_text='Se muestra tal cual en el perfil. Conviene solo el nombre de pila o una inicial.',
    )
    puntaje = models.PositiveSmallIntegerField(
        'Puntaje (1 a 5)', null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text='Opcional (las opiniones importadas a veces no lo traen). Solo cuentan para el promedio las que lo tienen.',
    )
    texto = models.TextField('Opinión', max_length=800)
    fecha = models.DateField('Fecha de la opinión', default=timezone.localdate)
    origen = models.CharField(
        'Dónde se dejó', max_length=80, blank=True,
        help_text='Vacío si la dejó el paciente en Atención Psi. Si se trajo de otro lado, ej: "Doctoralia, 2025": se muestra en el perfil.',
    )
    estado = models.CharField(max_length=10, choices=ESTADOS, default=PENDIENTE, db_index=True)
    decidida_en = models.DateTimeField('Cuándo se aprobó o rechazó', null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Opinión'
        verbose_name_plural = 'Opiniones'

    def __str__(self):
        return f'{self.autor} sobre {self.psicologo.nombre} ({self.get_estado_display()})'

    @property
    def estrellas(self):
        return '★' * (self.puntaje or 0) + '☆' * (5 - (self.puntaje or 0))

    def decidir(self, estado):
        self.estado = estado
        self.decidida_en = timezone.now()
        self.save(update_fields=['estado', 'decidida_en'])

