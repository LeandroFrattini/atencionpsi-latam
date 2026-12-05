import datetime
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Formacion, Orientacion, Pais, Psicologo


class PsicologoPublicacionTests(TestCase):
    def setUp(self):
        # La migración 0006 siembra los países reales (incluido 'peru') para
        # que producción no arranque vacía -- acá se pisan para que cada test
        # arme su propio fixture aislado, sin depender de ese dato sembrado.
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪', moneda='PEN', activo=True)
        self.orientacion, _ = Orientacion.objects.get_or_create(nombre='Cognitivo Conductual (TCC)')
        self.usuario = User.objects.create_user('ana@example.com', password='ClaveSegura123')

    def _psicologo_completo(self, **overrides):
        datos = dict(
            usuario=self.usuario, pais=self.pais, nombre='Ana Test',
            matricula='12345', whatsapp='51999999999', bio='Trabajo con adultos.',
            foto='psicologos/test.jpg',
        )
        datos.update(overrides)
        p = Psicologo.objects.create(**datos)
        p.orientaciones.add(self.orientacion)
        return p

    def test_perfil_incompleto_sin_bio_no_puede_publicar(self):
        p = Psicologo.objects.create(usuario=self.usuario, pais=self.pais, nombre='Ana', matricula='1', whatsapp='51999999999')
        self.assertFalse(p.perfil_completo)
        self.assertFalse(p.puede_publicar)

    def test_perfil_completo_sin_pago_no_puede_publicar(self):
        p = self._psicologo_completo()
        self.assertTrue(p.perfil_completo)
        self.assertFalse(p.puede_publicar)

    def test_completo_y_pago_pero_sin_click_publicar_no_esta_publicado(self):
        p = self._psicologo_completo()
        p.activar_suscripcion()
        self.assertTrue(p.puede_publicar)
        self.assertFalse(p.publicado)

    def test_publicado_por_usuario_mas_requisitos_publica(self):
        p = self._psicologo_completo()
        p.activar_suscripcion()
        p.publicado_por_usuario = True
        p.save()
        self.assertTrue(p.publicado)

    def test_si_se_corta_la_suscripcion_se_despublica_solo(self):
        p = self._psicologo_completo()
        p.activar_suscripcion()
        p.publicado_por_usuario = True
        p.save()
        self.assertTrue(p.publicado)

        p.suscripcion_activa = False
        p.save()
        self.assertFalse(p.publicado)

    def test_exenta_de_pago_no_necesita_suscripcion(self):
        p = self._psicologo_completo(exento_de_pago=True)
        self.assertTrue(p.puede_publicar)
        self.assertIsNotNone(p.fecha_pago_confirmado)


class BuscadorYDetalleTests(TestCase):
    def setUp(self):
        # Ídem PsicologoPublicacionTests: aislar del país sembrado por la
        # migración 0006 para no chocar con el slug 'peru'.
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(
            nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪', moneda='PEN',
            activo=True, etiqueta_matricula='N° de Colegiatura (CPsP)',
        )
        self.orientacion, _ = Orientacion.objects.get_or_create(nombre='Sistémica')
        self.usuario_publicado = User.objects.create_user('pub@example.com', password='ClaveSegura123')
        self.usuario_sin_publicar = User.objects.create_user('nopub@example.com', password='ClaveSegura123')

        self.publicado = Psicologo.objects.create(
            usuario=self.usuario_publicado, pais=self.pais, nombre='Publicada Test',
            matricula='999', whatsapp='51999999999', bio='Bio', foto='psicologos/test.jpg',
            suscripcion_activa=True, publicado_por_usuario=True,
        )
        self.publicado.orientaciones.add(self.orientacion)
        Formacion.objects.create(psicologo=self.publicado, descripcion='Licenciada en Psicología. UNC', orden=0)

        self.sin_publicar = Psicologo.objects.create(
            usuario=self.usuario_sin_publicar, pais=self.pais, nombre='Sin Publicar Test',
            matricula='888', whatsapp='51999999998',
        )

    def test_buscador_solo_muestra_publicados(self):
        resp = self.client.get(reverse('buscador_pais', args=['peru']))
        self.assertContains(resp, 'Publicada Test')
        self.assertNotContains(resp, 'Sin Publicar Test')

    def test_pais_inactivo_da_404(self):
        Pais.objects.create(nombre='Chile', slug='chile', codigo_iso='CL', bandera_emoji='🇨🇱', moneda='CLP', activo=False)
        resp = self.client.get(reverse('buscador_pais', args=['chile']))
        self.assertEqual(resp.status_code, 404)

    def test_detalle_de_publicado_muestra_formacion_y_etiqueta_correcta(self):
        resp = self.client.get(self.publicado.url_publica)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Licenciada en Psicología. UNC')
        self.assertContains(resp, 'N° de Colegiatura (CPsP)')

    def test_detalle_de_no_publicado_da_404(self):
        resp = self.client.get(reverse('detalle_psicologo', args=['peru', self.sin_publicar.pk]))
        self.assertEqual(resp.status_code, 404)

    def test_pais_externo_redirige_afuera_en_vez_de_mostrar_buscador_vacio(self):
        Pais.objects.create(
            nombre='Argentina', slug='argentina', codigo_iso='AR', bandera_emoji='🇦🇷', moneda='ARS',
            activo=True, es_externo=True, url_externa='https://atencionpsi.com.ar',
        )
        resp = self.client.get(reverse('buscador_pais', args=['argentina']))
        self.assertRedirects(resp, 'https://atencionpsi.com.ar', fetch_redirect_response=False)

    def test_buscador_incluye_hreflang_de_todos_los_paises_activos(self):
        # El buscador de un país tiene que avisarle a los buscadores que hay
        # una versión equivalente por cada otro país activo -- incluyendo
        # Argentina (externa, apunta directo a atencionpsi.com.ar) -- para
        # que a alguien en Uruguay no le aparezca el resultado de Perú.
        Pais.objects.create(
            nombre='Uruguay', slug='uruguay', codigo_iso='UY', bandera_emoji='🇺🇾', moneda='UYU', activo=True,
        )
        Pais.objects.create(
            nombre='Argentina', slug='argentina', codigo_iso='AR', bandera_emoji='🇦🇷', moneda='ARS',
            activo=True, es_externo=True, url_externa='https://atencionpsi.com.ar',
        )
        resp = self.client.get(reverse('buscador_pais', args=['peru']))
        self.assertContains(resp, '<link rel="alternate" hreflang="es-PE" href="http://testserver/peru/">')
        self.assertContains(resp, '<link rel="alternate" hreflang="es-UY" href="http://testserver/uruguay/">')
        self.assertContains(resp, '<link rel="alternate" hreflang="es-AR" href="https://atencionpsi.com.ar">')
        self.assertContains(resp, '<link rel="alternate" hreflang="x-default" href="http://testserver/">')

    def test_html_lang_usa_el_codigo_de_pais_en_el_buscador(self):
        resp = self.client.get(reverse('buscador_pais', args=['peru']))
        self.assertContains(resp, '<html lang="es-PE">')

    def test_ningun_comentario_de_django_se_filtra_al_html(self):
        # {# ... #} de una sola línea se recorta bien, pero si por error
        # alguien escribe uno que ocupe varias líneas, Django deja de
        # reconocerlo como comentario y lo manda tal cual al HTML -- eso
        # ya pasó una vez acá y le rompía el <head> entero al navegador
        # (cerraba <head> antes de tiempo al toparse con texto suelto),
        # tirando abajo el CSS, el canonical y los meta OG de esa página.
        # Usar siempre {% comment %}...{% endcomment %} para multilínea.
        for url in [reverse('hub'), reverse('buscador_pais', args=['peru']),
                    self.publicado.url_publica]:
            resp = self.client.get(url)
            self.assertNotIn(b'{#', resp.content)

    def test_seo_completo_en_el_perfil_no_se_corta_el_head(self):
        resp = self.client.get(self.publicado.url_publica)
        contenido = resp.content.decode()
        self.assertIn('<meta name="description"', contenido)
        self.assertIn('<link rel="canonical"', contenido)
        self.assertIn('<meta property="og:image" content="http://testserver/media/psicologos/test.jpg">', contenido)
        self.assertIn('application/ld+json', contenido)
        # Todo eso tiene que estar realmente adentro de <head>, no después
        # de que el navegador ya lo haya cerrado por error.
        self.assertLess(contenido.index('og:image'), contenido.index('</head>'))

    def test_html_lang_generico_fuera_de_un_pais(self):
        resp = self.client.get(reverse('hub'))
        self.assertContains(resp, '<html lang="es">')


class PaisHomeTests(TestCase):
    """Home por país (2026-09-09): /<pais>/ ya no es el buscador directo,
    es una landing con destacados + CTA al buscador (que se mudó a
    /<pais>/buscar/, mismo nombre de URL 'buscador_pais' de siempre)."""

    def setUp(self):
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(
            nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪', moneda='PEN', activo=True,
        )
        self.usuario1 = User.objects.create_user('destacada@example.com', password='ClaveSegura123')
        self.usuario2 = User.objects.create_user('comun@example.com', password='ClaveSegura123')
        self.usuario3 = User.objects.create_user('nopub@example.com', password='ClaveSegura123')
        self.orientacion, _ = Orientacion.objects.get_or_create(nombre='Sistémica')

        self.destacada = Psicologo.objects.create(
            usuario=self.usuario1, pais=self.pais, nombre='Destacada Test', matricula='1',
            whatsapp='51999999991', bio='Bio', foto='psicologos/test.jpg',
            suscripcion_activa=True, publicado_por_usuario=True, destacado=True,
        )
        self.destacada.orientaciones.add(self.orientacion)
        self.comun = Psicologo.objects.create(
            usuario=self.usuario2, pais=self.pais, nombre='Común Test', matricula='2',
            whatsapp='51999999992', bio='Bio', foto='psicologos/test.jpg',
            suscripcion_activa=True, publicado_por_usuario=True, destacado=False,
        )
        self.comun.orientaciones.add(self.orientacion)
        self.sin_publicar = Psicologo.objects.create(
            usuario=self.usuario3, pais=self.pais, nombre='Sin Publicar Test', matricula='3',
            whatsapp='51999999993', destacado=True,
        )

    def test_home_pais_muestra_destacados_publicados_pero_no_los_no_publicados(self):
        resp = self.client.get(reverse('pais_home', args=['peru']))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Destacada Test')
        self.assertNotContains(resp, 'Sin Publicar Test')

    def test_home_pais_completa_con_publicados_comunes_si_faltan_destacados(self):
        # Solo hay 1 destacado publicado -- el resto del cupo de 6 se
        # completa con publicados comunes, no se queda con una sola tarjeta.
        resp = self.client.get(reverse('pais_home', args=['peru']))
        self.assertContains(resp, 'Común Test')

    def test_home_pais_tiene_cta_al_buscador_completo(self):
        resp = self.client.get(reverse('pais_home', args=['peru']))
        self.assertContains(resp, reverse('buscador_pais', args=['peru']))

    def test_home_pais_inactivo_da_404(self):
        Pais.objects.create(nombre='Chile', slug='chile', codigo_iso='CL', bandera_emoji='🇨🇱', moneda='CLP', activo=False)
        resp = self.client.get(reverse('pais_home', args=['chile']))
        self.assertEqual(resp.status_code, 404)

    def test_home_pais_externo_redirige_afuera(self):
        Pais.objects.create(
            nombre='Argentina', slug='argentina', codigo_iso='AR', bandera_emoji='🇦🇷', moneda='ARS',
            activo=True, es_externo=True, url_externa='https://atencionpsi.com.ar',
        )
        resp = self.client.get(reverse('pais_home', args=['argentina']))
        self.assertRedirects(resp, 'https://atencionpsi.com.ar', fetch_redirect_response=False)

    def test_hub_y_switcher_apuntan_al_home_no_al_buscador(self):
        resp = self.client.get(reverse('hub'))
        self.assertContains(resp, reverse('pais_home', args=['peru']))


class SEOTecnicoTests(TestCase):
    def setUp(self):
        # Ídem PsicologoPublicacionTests: aislar del país sembrado por la
        # migración 0006 para no chocar con el slug 'peru'.
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪', moneda='PEN', activo=True)
        self.usuario_publicado = User.objects.create_user('pub2@example.com', password='ClaveSegura123')
        self.usuario_sin_publicar = User.objects.create_user('nopub2@example.com', password='ClaveSegura123')
        self.orientacion, _ = Orientacion.objects.get_or_create(nombre='Sistémica')

        self.publicado = Psicologo.objects.create(
            usuario=self.usuario_publicado, pais=self.pais, nombre='Publicada SEO',
            matricula='1', whatsapp='51999999999', bio='Bio', foto='psicologos/test.jpg',
            suscripcion_activa=True, publicado_por_usuario=True, sesiones_atendidas=1000,
        )
        self.publicado.orientaciones.add(self.orientacion)

        self.sin_publicar = Psicologo.objects.create(
            usuario=self.usuario_sin_publicar, pais=self.pais, nombre='Sin Publicar SEO',
            matricula='2', whatsapp='51999999998', sesiones_atendidas=2000,
        )

    def test_robots_txt_bloquea_lo_privado_y_apunta_al_sitemap(self):
        resp = self.client.get('/robots.txt')
        contenido = resp.content.decode()
        self.assertIn('Disallow: /admin/', contenido)
        self.assertIn('Disallow: /portal/', contenido)
        self.assertIn('Sitemap: http://testserver/sitemap.xml', contenido)

    def test_sitemap_solo_lista_publicados(self):
        resp = self.client.get('/sitemap.xml')
        contenido = resp.content.decode()
        self.assertIn(self.publicado.url_publica, contenido)
        self.assertNotIn(self.sin_publicar.url_publica, contenido)
        # El hub y el buscador de cada país activo también tienen que estar.
        self.assertIn('<loc>http://testserver/</loc>', contenido)
        self.assertIn('<loc>http://testserver/peru/</loc>', contenido)

    def test_total_de_sesiones_solo_suma_publicados(self):
        # El sin publicar declaró 2000 pero no debería contar -- todavía no
        # pagó ni completó el perfil, no es un profesional real y visible.
        resp = self.client.get(reverse('buscador_pais', args=['peru']))
        self.assertContains(resp, 'Más de 1000 sesiones atendidas en Latinoamérica')


@override_settings(CONTACTO_EMAIL='hola@atencionpsi.lat')
class ContactoTests(TestCase):
    def test_formulario_valido_manda_el_mail(self):
        resp = self.client.post(reverse('contacto'), {
            'nombre': 'Ana', 'email': 'ana@example.com', 'mensaje': 'Hola, tengo una consulta.',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        enviado = mail.outbox[0]
        self.assertEqual(enviado.to, ['hola@atencionpsi.lat'])
        self.assertEqual(enviado.reply_to, ['ana@example.com'])
        self.assertIn('Ana', enviado.subject)
        self.assertIn('Hola, tengo una consulta.', enviado.body)

    def test_formulario_invalido_no_manda_nada(self):
        resp = self.client.post(reverse('contacto'), {'nombre': '', 'email': 'no-es-un-mail', 'mensaje': ''})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_honeypot_completo_descarta_como_spam(self):
        resp = self.client.post(reverse('contacto'), {
            'nombre': 'Bot', 'email': 'bot@example.com', 'mensaje': 'spam',
            'sitio_web': 'http://spam.example',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_si_falla_el_envio_no_tira_500(self):
        # Reproduce lo que pasó en producción 2026-10-01: Brevo sin
        # credenciales válidas hacía que el envío tirara una excepción y
        # el formulario de contacto (y el registro) devolvían un 500.
        with mock.patch('directorio.views.EmailMessage.send', side_effect=Exception('SMTP caído')):
            resp = self.client.post(reverse('contacto'), {
                'nombre': 'Ana', 'email': 'ana@example.com', 'mensaje': 'Hola.',
            })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Hubo un problema enviando tu mensaje')


class PrivacidadTests(TestCase):
    def test_pagina_de_privacidad_carga_y_linkea_desde_el_footer(self):
        resp = self.client.get(reverse('privacidad'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Política de Privacidad')

    def test_footer_linkea_a_privacidad(self):
        resp = self.client.get(reverse('hub'))
        self.assertContains(resp, reverse('privacidad'))


class TerminosYFooterTests(TestCase):
    def test_terminos_muestra_el_dato_legal_real(self):
        resp = self.client.get(reverse('terminos'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'CUIL')
        self.assertNotContains(resp, 'Completar')

    def test_terminos_aclara_que_no_es_una_red_de_derivaciones(self):
        # Pedido explícito 2026-09-09: dejar claro que el servicio es
        # publicidad/marketing digital, no una red que asigna pacientes.
        resp = self.client.get(reverse('terminos'))
        self.assertContains(resp, 'no es una red de derivaciones')

    def test_terminos_muestra_los_dos_planes_de_cada_pais_activo(self):
        # Los países sembrados por las migraciones (Perú, Uruguay, Chile y,
        # desde 0023, México: activos y con precio) tienen que aparecer cada
        # uno con sus dos planes -- Argentina (externa) y los inactivos, no.
        resp = self.client.get(reverse('terminos'))
        contenido = resp.content.decode()
        self.assertIn('Plan Básico', contenido)
        self.assertIn('Plan Premium', contenido)
        for nombre in ['Perú', 'Uruguay', 'Chile', 'México']:
            self.assertIn(nombre, contenido)
        self.assertIn('$ 249', contenido)   # México: Plan Básico
        self.assertIn('$ 399', contenido)   # México: Plan Premium
        self.assertNotIn('Colombia', contenido)

    def test_footer_tiene_los_links_legales_en_cualquier_pagina(self):
        resp = self.client.get(reverse('hub'))
        self.assertContains(resp, reverse('terminos'))
        self.assertContains(resp, reverse('faq'))
        self.assertContains(resp, reverse('contacto'))

    @override_settings(INSTAGRAM_URL='', FACEBOOK_URL='')
    def test_sin_redes_configuradas_no_muestra_iconos_genericos(self):
        resp = self.client.get(reverse('hub'))
        self.assertNotContains(resp, 'footer-redes')

    @override_settings(INSTAGRAM_URL='https://instagram.com/atencionpsi')
    def test_con_instagram_configurado_muestra_el_link_real(self):
        resp = self.client.get(reverse('hub'))
        self.assertContains(resp, 'https://instagram.com/atencionpsi')


class GeneradorImagenesTests(TestCase):
    """Generador de historias/posts de Instagram para el admin -- portado de
    atencionpsi.com.ar (ver directorio/generador_imagenes.py)."""

    def setUp(self):
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(
            nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪',
            moneda='PEN', codigo_telefono='51', activo=True,
        )
        self.usuario = User.objects.create_user('psico@example.com', password='ClaveSegura123')
        self.orientacion, _ = Orientacion.objects.get_or_create(nombre='TCC')
        self.psicologo = Psicologo.objects.create(
            usuario=self.usuario, pais=self.pais, nombre='Ana Test', matricula='1',
            whatsapp='51987654321', ciudad='Lima', modalidad='ambas',
        )
        self.psicologo.orientaciones.add(self.orientacion)

    def test_genera_historia_del_tamano_correcto(self):
        from directorio.generador_imagenes import generar_imagen_story
        img = generar_imagen_story(self.psicologo)
        self.assertEqual(img.size, (1080, 1920))

    def test_genera_feed_del_tamano_correcto(self):
        from directorio.generador_imagenes import generar_imagen_feed
        img = generar_imagen_feed(self.psicologo)
        self.assertEqual(img.size, (1080, 1350))

    def test_sin_foto_whatsapp_ni_publicos_no_rompe(self):
        from directorio.generador_imagenes import generar_imagen_feed, generar_imagen_story
        pelado = Psicologo.objects.create(
            usuario=User.objects.create_user('pelado@example.com', password='ClaveSegura123'),
            pais=self.pais, nombre='Sin Datos', matricula='2', whatsapp='',
        )
        self.assertEqual(generar_imagen_story(pelado).size, (1080, 1920))
        self.assertEqual(generar_imagen_feed(pelado).size, (1080, 1350))

    def _dibujo(self):
        from PIL import Image, ImageDraw
        return ImageDraw.Draw(Image.new('RGB', (1080, 400)))

    def test_lista_corta_entra_con_la_letra_grande_y_sin_recortar(self):
        from directorio.generador_imagenes import _ajustar_lista
        fnt, lineas, recortado = _ajustar_lista(
            self._dibujo(), ['Adultos', 'Jóvenes'], (52, 46, 40, 34), 'playfair', 600, 920, lambda l, f: len(l) <= 2,
        )
        self.assertFalse(recortado)
        self.assertEqual(lineas, ['Adultos, Jóvenes'])

    def test_lista_larga_achica_la_letra_antes_de_sacar_elementos(self):
        from directorio.generador_imagenes import _ajustar_lista
        items = ['Adolescentes', 'Adultos', 'Adultos mayores', 'Comunidad LGBTIQ+', 'Deportistas', 'Familias', 'Jóvenes']
        _, lineas, recortado = _ajustar_lista(
            self._dibujo(), items, (52, 46, 40, 34), 'playfair', 600, 920, lambda l, f: len(l) <= 3,
        )
        self.assertFalse(recortado)
        self.assertEqual(' '.join(lineas).replace(', ', ',').split(','), items)

    def test_si_no_entra_saca_elementos_enteros_y_dice_cuantos_faltan(self):
        from directorio.generador_imagenes import _ajustar_lista
        items = ['Público número %d con nombre largo' % i for i in range(1, 25)]
        _, lineas, recortado = _ajustar_lista(
            self._dibujo(), items, (52, 46, 40, 34), 'playfair', 600, 920, lambda l, f: len(l) <= 2,
        )
        self.assertTrue(recortado)
        self.assertLessEqual(len(lineas), 2)
        texto = ' '.join(lineas)
        self.assertRegex(texto, r' y \d+ más$')          # nunca queda cortado a mitad de la lista
        self.assertFalse(texto.endswith(','))
        mostrados = texto.count('Público número')
        self.assertIn(' y %d más' % (24 - mostrados), texto)  # la cuenta cierra

    def test_feed_con_listas_enormes_sigue_teniendo_el_tamano_y_no_rompe(self):
        from types import SimpleNamespace as NS
        from directorio.generador_imagenes import generar_imagen_feed
        largo = NS(
            nombre='María de los Ángeles Fernández de la Cruz', foto=None, modalidad='online', ciudad_publica='Lima',
            pais=NS(codigo_iso='PE'), get_modalidad_display=lambda: 'Online',
            orientaciones_publicas=[NS(nombre='Orientación %d con nombre largo' % i) for i in range(14)],
            publicos_publicos=[NS(nombre='Público %d con nombre largo' % i) for i in range(24)],
        )
        self.assertEqual(generar_imagen_feed(largo).size, (1080, 1350))

    def test_telefono_manual_pisa_el_whatsapp_guardado(self):
        from directorio.generador_imagenes import _formatear_telefono
        # El propio psicólogo (whatsapp 51987654321) vs un número a mano --
        # la vista le pasa el manual a generar_imagen_story cuando se completa
        # el campo del admin, acá se valida el formateo en sí.
        self.assertEqual(_formatear_telefono('987654321', '51'), '+51 9 98765-4321')
        # Mismo número, pero ya con el código de país y el 9 cargados de
        # entrada (como lo necesita el link de wa.me) -- no se tienen que
        # duplicar en el texto final.
        self.assertEqual(_formatear_telefono('51987654321', '51'), '+51 9 98765-4321')

    @override_settings(INSTAGRAM_URL='')
    def test_sin_instagram_configurado_no_lo_dibuja(self):
        from directorio.generador_imagenes import _instagram_handle
        self.assertEqual(_instagram_handle(), '')

    @override_settings(INSTAGRAM_URL='https://instagram.com/atencionpsi')
    def test_con_instagram_configurado_arma_el_handle(self):
        from directorio.generador_imagenes import _instagram_handle
        self.assertEqual(_instagram_handle(), '@atencionpsi')


class GeneradorImagenesAdminActionTests(TestCase):
    def setUp(self):
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(
            nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪',
            moneda='PEN', codigo_telefono='51', activo=True,
        )
        self.psicologo = Psicologo.objects.create(
            usuario=User.objects.create_user('psico@example.com', password='ClaveSegura123'),
            pais=self.pais, nombre='Ana Test', matricula='1', whatsapp='51987654321',
        )
        self.admin = User.objects.create_superuser('admin@example.com', 'admin@example.com', 'ClaveSegura123')
        self.client.force_login(self.admin)
        self.changelist_url = reverse('admin:directorio_psicologo_changelist')

    def test_generar_historia_muestra_pantalla_intermedia(self):
        resp = self.client.post(self.changelist_url, {
            'action': 'generar_imagenes_action',
            '_selected_action': [self.psicologo.pk],
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Generar historias de Instagram')
        self.assertContains(resp, 'Ana Test')

    def test_generar_historia_con_apply_descarga_zip(self):
        resp = self.client.post(self.changelist_url, {
            'action': 'generar_imagenes_action',
            '_selected_action': [self.psicologo.pk],
            'apply': '1',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/zip')
        self.assertIn('attachment', resp['Content-Disposition'])

    def test_generar_feed_con_apply_descarga_zip(self):
        resp = self.client.post(self.changelist_url, {
            'action': 'generar_imagen_feed_action',
            '_selected_action': [self.psicologo.pk],
            'apply': '1',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/zip')

    def test_historia_y_feed_muestra_pantalla_intermedia(self):
        resp = self.client.post(self.changelist_url, {
            'action': 'generar_historia_y_feed_action',
            '_selected_action': [self.psicologo.pk],
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Generar historia y feed de Instagram')
        self.assertContains(resp, 'Ana Test')

    def test_historia_y_feed_descarga_un_zip_con_las_dos_imagenes(self):
        import zipfile
        from io import BytesIO
        resp = self.client.post(self.changelist_url, {
            'action': 'generar_historia_y_feed_action',
            '_selected_action': [self.psicologo.pk],
            'apply': '1',
            'telefono_manual': '51912345678',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/zip')
        nombres = sorted(zipfile.ZipFile(BytesIO(resp.content)).namelist())
        self.assertEqual(nombres, ['ana-test_feed.jpg', 'ana-test_historia.jpg'])
