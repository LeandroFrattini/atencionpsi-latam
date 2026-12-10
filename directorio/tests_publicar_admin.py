"""Publicar / despublicar perfiles desde el admin (para los que arma la dueña y el profesional no publica)."""
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Orientacion, Pais, Psicologo


class PublicarDesdeElAdminTests(TestCase):
    def setUp(self):
        Pais.objects.all().delete()
        self.pais = Pais.objects.create(
            nombre='Perú', slug='peru', codigo_iso='PE', bandera_emoji='🇵🇪',
            moneda='PEN', codigo_telefono='51', activo=True,
        )
        self.orientacion = Orientacion.objects.create(nombre='Cognitivo-conductual (test publicar)')
        self.client.force_login(User.objects.create_superuser('admin@example.com', 'admin@example.com', 'ClaveSegura123'))
        self.lista = reverse('admin:directorio_psicologo_changelist')

    def _psi(self, email, completo=True, acceso=True):
        psi = Psicologo.objects.create(
            usuario=User.objects.create_user(email, email, 'ClaveSegura123'), pais=self.pais,
            nombre=f'Lic. {email.split("@")[0]}', matricula='123' if completo else '',
            whatsapp='51987654321', foto='psicologos/x.jpg' if completo else '', bio='Hola' if completo else '',
            exento_de_pago=acceso,
        )
        if completo:
            psi.orientaciones.add(self.orientacion)
        return psi

    def _accion(self, nombre, *psis):
        return self.client.post(
            self.lista, {'action': nombre, '_selected_action': [p.pk for p in psis]}, follow=True,
        )

    def test_publicar_deja_visible_un_perfil_completo_con_acceso(self):
        psi = self._psi('ana@example.com')
        self.assertFalse(psi.publicado)
        resp = self._accion('publicar_perfil_action', psi)
        psi.refresh_from_db()
        self.assertTrue(psi.publicado)
        self.assertContains(resp, 'Quedaron visibles en el buscador: 1')

    def test_publicar_avisa_que_falta_si_el_perfil_esta_incompleto(self):
        psi = self._psi('incompleto@example.com', completo=False)
        resp = self._accion('publicar_perfil_action', psi)
        psi.refresh_from_db()
        self.assertTrue(psi.publicado_por_usuario)   # queda marcado: sale solo al completarse
        self.assertFalse(psi.publicado)
        self.assertContains(resp, 'todavía NO se ven')
        self.assertContains(resp, 'tu foto')

    def test_publicar_avisa_que_falta_el_acceso(self):
        psi = self._psi('sinacceso@example.com', acceso=False)
        resp = self._accion('publicar_perfil_action', psi)
        psi.refresh_from_db()
        self.assertFalse(psi.publicado)
        self.assertContains(resp, 'darle acceso')

    def test_despublicar_lo_oculta(self):
        psi = self._psi('baja@example.com')
        self._accion('publicar_perfil_action', psi)
        self._accion('despublicar_perfil_action', psi)
        psi.refresh_from_db()
        self.assertFalse(psi.publicado_por_usuario)
        self.assertFalse(psi.publicado)

    def test_la_ficha_tiene_el_casillero_de_publicado(self):
        psi = self._psi('ficha@example.com')
        resp = self.client.get(reverse('admin:directorio_psicologo_change', args=[psi.pk]))
        self.assertContains(resp, 'name="publicado_por_usuario"')


class FechaDePublicacionTests(PublicarDesdeElAdminTests):  # noqa
    """La lista del admin se ordena por cuándo se publicó cada perfil (los más nuevos arriba, los no publicados al final)."""

    def test_publicar_anota_la_fecha_y_despublicar_la_borra(self):
        psi = self._psi('fecha@example.com')
        self.assertIsNone(psi.fecha_publicado)
        self._accion('publicar_perfil_action', psi)
        psi.refresh_from_db()
        self.assertIsNotNone(psi.fecha_publicado)
        self._accion('despublicar_perfil_action', psi)
        psi.refresh_from_db()
        self.assertIsNone(psi.fecha_publicado)

    def test_la_fecha_no_se_pisa_al_guardar_de_nuevo(self):
        psi = self._psi('fija@example.com')
        antes = timezone.now() - timezone.timedelta(days=5)
        Psicologo.objects.filter(pk=psi.pk).update(publicado_por_usuario=True, fecha_publicado=antes)
        psi.refresh_from_db()
        psi.ciudad = 'Lima'
        psi.save()
        psi.refresh_from_db()
        self.assertEqual(psi.fecha_publicado, antes)

    def test_desde_el_portal_tambien_se_anota(self):
        psi = self._psi('portal@example.com')
        psi.publicado_por_usuario = True
        psi.save(update_fields=['publicado_por_usuario'])   # así lo guarda la acción del admin
        psi.refresh_from_db()
        self.assertIsNotNone(psi.fecha_publicado)

    def test_la_lista_va_de_la_publicacion_mas_reciente_a_la_mas_vieja_y_los_no_publicados_al_final(self):
        vieja, nueva, nunca = self._psi('vieja@example.com'), self._psi('nueva@example.com'), self._psi('nunca@example.com')
        ahora = timezone.now()
        Psicologo.objects.filter(pk=vieja.pk).update(publicado_por_usuario=True, fecha_publicado=ahora - timezone.timedelta(days=20))
        Psicologo.objects.filter(pk=nueva.pk).update(publicado_por_usuario=True, fecha_publicado=ahora - timezone.timedelta(days=2))
        resp = self.client.get(self.lista)
        nombres = [p.nombre for p in resp.context['cl'].result_list]
        self.assertEqual(nombres, [nueva.nombre, vieja.nombre, nunca.nombre])

    def test_la_lista_muestra_la_columna_con_la_fecha(self):
        psi = self._psi('col@example.com')
        Psicologo.objects.filter(pk=psi.pk).update(publicado_por_usuario=True, fecha_publicado=timezone.now())
        resp = self.client.get(self.lista)
        self.assertContains(resp, 'Publicado el')
        self.assertContains(resp, timezone.localtime(timezone.now()).strftime('%d/%m/%y'))
