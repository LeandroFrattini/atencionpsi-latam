"""Opiniones de pacientes: las deja el paciente (o la dueña las importa), el profesional las aprueba en su portal
y solo las aprobadas se ven en el perfil público."""
import tempfile

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from io import StringIO

from .models import Orientacion, Pais, Psicologo, Resena

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36'


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(
            nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪', moneda='PEN', codigo_telefono='51', activo=True,
        )
        self.orientacion = Orientacion.objects.create(nombre='Cognitivo-conductual (test opiniones)')
        self.ana = self._psi('ana@example.com', 'Ana Test')
        self.beto = self._psi('beto@example.com', 'Beto Test')

    def _psi(self, email, nombre):
        psi = Psicologo.objects.create(
            usuario=User.objects.create_user(email, email, 'ClaveSegura123'), pais=self.pais, nombre=nombre,
            matricula='123', whatsapp='51987654321', foto='psicologos/x.jpg', bio='Hola', exento_de_pago=True,
            publicado_por_usuario=True,
        )
        psi.orientaciones.add(self.orientacion)
        return psi

    def _resena(self, psi, estado=Resena.PENDIENTE, **kw):
        datos = dict(psicologo=psi, autor='Lucía', texto='Muy buena atención, me ayudó muchísimo.', puntaje=5, estado=estado)
        datos.update(kw)
        return Resena.objects.create(**datos)


class PerfilPublicoTests(_Base):
    def _perfil(self, psi=None):
        return self.client.get((psi or self.ana).url_publica, HTTP_USER_AGENT=UA)

    def test_solo_se_ven_las_aprobadas(self):
        self._resena(self.ana, Resena.APROBADA, autor='Visible', texto='Esta opinión se ve en el perfil.')
        self._resena(self.ana, Resena.PENDIENTE, autor='Pendiente', texto='Esta todavía no se aprobó nunca.')
        self._resena(self.ana, Resena.RECHAZADA, autor='Rechazada', texto='Esta la rechazó el profesional.')
        resp = self._perfil()
        self.assertContains(resp, 'Esta opinión se ve en el perfil.')
        self.assertNotContains(resp, 'Esta todavía no se aprobó nunca.')
        self.assertNotContains(resp, 'Esta la rechazó el profesional.')

    def test_las_de_otro_profesional_no_aparecen(self):
        self._resena(self.beto, Resena.APROBADA, texto='Opinión que es de Beto, no de Ana.')
        self.assertNotContains(self._perfil(), 'Opinión que es de Beto')

    def test_promedio_solo_con_las_que_tienen_puntaje(self):
        self._resena(self.ana, Resena.APROBADA, puntaje=5, texto='Cinco estrellas, excelente atención.')
        self._resena(self.ana, Resena.APROBADA, puntaje=4, texto='Cuatro estrellas, muy buena atención.')
        self._resena(self.ana, Resena.APROBADA, puntaje=None, texto='Importada sin puntaje, buenísima atención.')
        resp = self._perfil()
        self.assertEqual(resp.context['resenas_promedio'], 4.5)
        self.assertEqual(resp.context['resenas_con_puntaje'], 2)

    def test_muestra_de_donde_viene_una_importada(self):
        self._resena(self.ana, Resena.APROBADA, origen='Doctoralia, 2025')
        self.assertContains(self._perfil(), 'Doctoralia, 2025')

    def test_el_perfil_ofrece_dejar_una_opinion(self):
        resp = self._perfil()
        self.assertContains(resp, 'Dejar una opinión')
        self.assertContains(resp, reverse('dejar_resena', args=['peru', self.ana.pk]))

    def test_el_texto_se_escapa(self):
        self._resena(self.ana, Resena.APROBADA, texto='<script>alert(1)</script> con más de diez letras')
        self.assertNotContains(self._perfil(), '<script>alert(1)</script>')


class DejarOpinionTests(_Base):
    def _enviar(self, psi=None, ua=UA, **datos):
        psi = psi or self.ana
        cuerpo = {'autor': 'Lucía', 'puntaje': '5', 'texto': 'Me sentí escuchada desde la primera sesión.'}
        cuerpo.update(datos)
        return self.client.post(reverse('dejar_resena', args=['peru', psi.pk]), cuerpo, HTTP_USER_AGENT=ua)

    def test_queda_pendiente_y_no_se_ve(self):
        resp = self._enviar()
        self.assertEqual(resp.status_code, 302)
        r = Resena.objects.get()
        self.assertEqual((r.psicologo, r.estado, r.puntaje, r.autor), (self.ana, Resena.PENDIENTE, 5, 'Lucía'))
        self.assertNotContains(self.client.get(self.ana.url_publica, HTTP_USER_AGENT=UA), 'Me sentí escuchada')

    def test_avisa_por_mail_al_profesional(self):
        self._enviar()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['ana@example.com'])
        self.assertIn(reverse('portal_resenas'), mail.outbox[0].body)

    def test_si_falla_el_mail_igual_se_guarda(self):
        from unittest import mock
        with mock.patch('directorio.views.EmailMessage.send', side_effect=RuntimeError('smtp caído')):
            resp = self._enviar()
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Resena.objects.count(), 1)

    def test_la_trampa_descarta_sin_guardar(self):
        self._enviar(sitio_web='http://spam.example')
        self.assertEqual(Resena.objects.count(), 0)

    def test_un_robot_no_deja_opiniones(self):
        self._enviar(ua='curl/8.0')
        self.assertEqual(Resena.objects.count(), 0)

    def test_datos_invalidos_vuelven_con_error(self):
        resp = self._enviar(texto='corto')
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, 'mínimo 10 caracteres', status_code=400)
        resp = self._enviar(puntaje='9')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Resena.objects.count(), 0)

    def test_una_sola_por_persona_y_por_hora(self):
        self._enviar(texto='La primera opinión sí entra, gracias.')
        resp = self._enviar(texto='La segunda no entra hasta dentro de una hora.')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Resena.objects.count(), 1)
        self.assertEqual(Resena.objects.get().texto, 'La primera opinión sí entra, gracias.')

    def test_pasada_la_hora_puede_dejar_otra(self):
        self._enviar(texto='La primera opinión sí entra, gracias.')
        cache.clear()   # equivale a que pasó la hora
        self._enviar(texto='La segunda entra porque ya pasó la hora.')
        self.assertEqual(Resena.objects.count(), 2)

    def test_tope_de_pendientes_por_profesional(self):
        for i in range(25):
            self._resena(self.ana, texto=f'Pendiente número {i} con texto suficiente.')
        self._enviar(texto='Esta no entra porque ya hay demasiadas.')
        self.assertEqual(self.ana.resenas.count(), 25)

    def test_no_se_puede_opinar_de_un_perfil_no_publicado(self):
        self.ana.publicado_por_usuario = False
        self.ana.save()
        self.assertEqual(self._enviar().status_code, 404)
        self.assertEqual(Resena.objects.count(), 0)

    def test_por_get_no_hace_nada(self):
        resp = self.client.get(reverse('dejar_resena', args=['peru', self.ana.pk]), HTTP_USER_AGENT=UA)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Resena.objects.count(), 0)


class PortalOpinionesTests(_Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.ana.usuario)
        self.url = reverse('portal_resenas')

    def _accion(self, resena, accion):
        return self.client.post(reverse('portal_resena_accion', args=[resena.pk]), {'accion': accion}, follow=True)

    def test_muestra_pendientes_y_el_aviso_en_el_menu(self):
        self._resena(self.ana, texto='Esperando que Ana la apruebe, gracias.')
        resp = self.client.get(self.url)
        self.assertContains(resp, 'Esperando que Ana la apruebe')
        self.assertContains(resp, 'Aprobar y mostrar')
        self.assertContains(resp, 'portal-nav-contador')

    def test_sin_pendientes_no_hay_contador(self):
        self.assertNotContains(self.client.get(self.url), 'portal-nav-contador')

    def test_aprobar_la_muestra_en_el_perfil(self):
        r = self._resena(self.ana, texto='Una opinión para aprobar desde el portal.')
        self._accion(r, 'aprobar')
        r.refresh_from_db()
        self.assertEqual(r.estado, Resena.APROBADA)
        self.assertIsNotNone(r.decidida_en)
        self.assertContains(self.client.get(self.ana.url_publica, HTTP_USER_AGENT=UA), 'Una opinión para aprobar desde el portal.')

    def test_rechazar_y_ocultar(self):
        r = self._resena(self.ana)
        self._accion(r, 'rechazar')
        r.refresh_from_db()
        self.assertEqual(r.estado, Resena.RECHAZADA)
        self._accion(r, 'aprobar')
        self._accion(r, 'ocultar')
        r.refresh_from_db()
        self.assertEqual(r.estado, Resena.RECHAZADA)

    def test_no_puede_tocar_las_de_otro_profesional(self):
        ajena = self._resena(self.beto)
        resp = self.client.post(reverse('portal_resena_accion', args=[ajena.pk]), {'accion': 'aprobar'})
        self.assertEqual(resp.status_code, 404)
        ajena.refresh_from_db()
        self.assertEqual(ajena.estado, Resena.PENDIENTE)

    def test_no_ve_las_de_otro_en_su_lista(self):
        self._resena(self.beto, texto='Esto es de Beto y Ana no lo tiene que ver.')
        self.assertNotContains(self.client.get(self.url), 'Esto es de Beto')

    def test_la_accion_exige_post_y_login(self):
        r = self._resena(self.ana)
        self.assertEqual(self.client.get(reverse('portal_resena_accion', args=[r.pk])).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(reverse('portal_resena_accion', args=[r.pk]), {'accion': 'aprobar'}).status_code, 302)
        r.refresh_from_db()
        self.assertEqual(r.estado, Resena.PENDIENTE)


class ImportarOpinionesTests(_Base):
    def _csv(self, texto):
        f = tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False, encoding='utf-8')
        f.write(texto)
        f.close()
        return f.name

    def _correr(self, archivo, *args):
        salida = StringIO()
        call_command('importar_resenas', archivo, *args, stdout=salida)
        return salida.getvalue()

    ENCABEZADO = 'email,autor,texto,puntaje,fecha,origen\n'

    def test_por_defecto_solo_muestra(self):
        archivo = self._csv(self.ENCABEZADO + 'ana@example.com,Marta,Excelente profesional y muy cálida,5,2025-03-02,Doctoralia\n')
        salida = self._correr(archivo)
        self.assertIn('1 para importar', salida)
        self.assertEqual(Resena.objects.count(), 0)

    def test_apply_las_guarda_pendientes_con_su_origen_y_fecha(self):
        archivo = self._csv(self.ENCABEZADO + 'ana@example.com,Marta,Excelente profesional y muy cálida,5,02/03/2025,Doctoralia\n')
        self._correr(archivo, '--apply')
        r = Resena.objects.get()
        self.assertEqual((r.psicologo, r.estado, r.origen, str(r.fecha), r.puntaje), (self.ana, Resena.PENDIENTE, 'Doctoralia', '2025-03-02', 5))

    def test_aprobadas_las_deja_visibles(self):
        archivo = self._csv(self.ENCABEZADO + 'ana@example.com,Marta,Excelente profesional y muy cálida,,,\n')
        self._correr(archivo, '--apply', '--aprobadas')
        r = Resena.objects.get()
        self.assertEqual((r.estado, r.puntaje), (Resena.APROBADA, None))

    def test_no_duplica_al_correrlo_dos_veces(self):
        archivo = self._csv(self.ENCABEZADO + 'ana@example.com,Marta,Excelente profesional y muy cálida,5,,\n')
        self._correr(archivo, '--apply')
        self._correr(archivo, '--apply')
        self.assertEqual(Resena.objects.count(), 1)

    def test_acepta_punto_y_coma_y_el_id_del_perfil(self):
        archivo = self._csv(f'id;autor;texto;puntaje\n{self.beto.pk};Juan;Muy recomendable, gran profesional;4\n')
        self._correr(archivo, '--apply')
        self.assertEqual(Resena.objects.get().psicologo, self.beto)

    def test_con_filas_malas_no_guarda_nada(self):
        archivo = self._csv(
            self.ENCABEZADO + 'ana@example.com,Marta,Excelente profesional y muy cálida,5,,\n'
            'nadie@example.com,Pepe,Texto de alguien que no existe aquí,5,,\n')
        with self.assertRaises(CommandError):
            self._correr(archivo, '--apply')
        self.assertEqual(Resena.objects.count(), 0)

    def test_puntaje_fuera_de_rango_es_error(self):
        archivo = self._csv(self.ENCABEZADO + 'ana@example.com,Marta,Excelente profesional y muy cálida,9,,\n')
        with self.assertRaises(CommandError):
            self._correr(archivo, '--apply')


class AdminOpinionesTests(_Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(User.objects.create_superuser('admin@example.com', 'admin@example.com', 'ClaveSegura123'))

    def test_aprobar_desde_el_admin(self):
        r = self._resena(self.ana)
        self.client.post(reverse('admin:directorio_resena_changelist'), {'action': 'aprobar_action', '_selected_action': [r.pk]})
        r.refresh_from_db()
        self.assertEqual(r.estado, Resena.APROBADA)

    def test_se_puede_cargar_una_a_mano(self):
        resp = self.client.get(reverse('admin:directorio_resena_add'))
        self.assertEqual(resp.status_code, 200)
