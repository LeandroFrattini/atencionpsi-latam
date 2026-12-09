"""Líneas adicionales de WhatsApp (Argentina): bienvenida + PDF solo a chats nuevos, cada número con su respuesta."""
import json
import os
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from .models import ConfiguracionWhatsApp, ContactoLinea, ContactoWhatsApp, EventoWebhook, LineaWhatsApp
from .tests_webhook import _Base, _ok
from .views import PHONE_NUMBER_ID

ARG = '555000111'      # ID del número de Argentina (inventado para las pruebas)
CLIENTE = '5491155550000'
MEDIA = tempfile.mkdtemp(prefix='wa-lineas-')


def _mensaje(numero, telefono=CLIENTE, wa_id='wamid.1', tipo='text'):
    return {'entry': [{'changes': [{'field': 'messages', 'value': {
        'metadata': {'phone_number_id': numero},
        'messages': [{'from': telefono, 'id': wa_id, 'type': tipo, 'text': {'body': 'hola'}}],
    }}]}]}


def _cambio(campo, numero, **valor):
    return {'entry': [{'changes': [{'field': campo, 'value': {'metadata': {'phone_number_id': numero}, **valor}}]}]}


class _BaseLineas(_Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, MEDIA, ignore_errors=True)
        self.linea = LineaWhatsApp.objects.create(
            nombre='Argentina', phone_number_id=ARG, activa=True, texto_bienvenida='Hola, gracias por escribir (AR).',
            texto_archivo='Acá tenés la guía.',
        )
        with override_settings(MEDIA_ROOT=MEDIA):
            self.linea.archivo.save('guia.pdf', SimpleUploadedFile('guia.pdf', b'%PDF-1.4'))

    def enviados(self, pedidos):
        return [(c.args[0], c.kwargs['json']) for c in pedidos.post.call_args_list]


class EnrutadoPorNumeroTests(_BaseLineas):
    @mock.patch('wa_coexistencia.webhook.requests')
    def test_un_mensaje_al_numero_de_argentina_responde_la_bienvenida_y_el_pdf_desde_ese_numero(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje(ARG))
        envios = self.enviados(pedidos)
        self.assertEqual(len(envios), 2)
        self.assertTrue(all(url.endswith(f'/{ARG}/messages') for url, _ in envios))   # sale desde el de Argentina
        self.assertEqual(envios[0][1]['text']['body'], 'Hola, gracias por escribir (AR).')
        self.assertEqual(envios[1][1]['type'], 'document')
        self.assertEqual(envios[1][1]['document']['caption'], 'Acá tenés la guía.')
        self.assertTrue(envios[1][1]['document']['filename'].endswith('.pdf'))
        self.assertTrue(envios[1][1]['to'] == CLIENTE)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_lo_que_llega_a_un_numero_no_dispara_la_respuesta_del_otro(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje(ARG, telefono='5491155550001'))   # una argentina le escribe al de Argentina
        self.assertFalse(ContactoWhatsApp.objects.exists())          # no pasó por la automatización de LATAM
        self.assertTrue(all(f'/{ARG}/' in url for url, _ in self.enviados(pedidos)))
        pedidos.post.reset_mock()
        self.enviar_aviso(_mensaje(PHONE_NUMBER_ID, telefono='5491155550001', wa_id='wamid.2'))   # y ahora al de LATAM
        envios = self.enviados(pedidos)
        self.assertEqual(envios[0][1]['text']['body'], 'Hola, gracias por escribir.')   # la bienvenida de LATAM
        self.assertTrue(all(f'/{PHONE_NUMBER_ID}/' in url for url, _ in envios))
        self.assertEqual(ContactoLinea.objects.count(), 1)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_la_linea_de_argentina_solo_responde_a_numeros_de_argentina(self, pedidos):
        pedidos.post.return_value = _ok()
        for i, telefono in enumerate(['51999111222', '5215512345678', '56912345678', '59899123456', '34600111222']):
            self.enviar_aviso(_mensaje(ARG, telefono=telefono, wa_id=f'x{i}'))
        pedidos.post.assert_not_called()   # peruana, mexicana, chilena, uruguaya y española: ninguna recibe nada
        self.assertEqual(ContactoLinea.objects.count(), 5)   # igual queda registrado quién escribió
        self.assertFalse(ContactoLinea.objects.filter(ultima_respuesta__isnull=False).exists())
        self.enviar_aviso(_mensaje(ARG, telefono='5491155550001', wa_id='ok1'))   # una argentina (+54 9 ...)
        self.enviar_aviso(_mensaje(ARG, telefono='541155550002', wa_id='ok2'))    # y un fijo (+54 11 ...)
        self.assertEqual(len(self.enviados(pedidos)), 4)   # bienvenida + PDF a cada una

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_un_numero_sin_linea_no_recibe_respuesta_ni_desde_el_de_latam(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje('999000999'))
        pedidos.post.assert_not_called()
        self.assertFalse(ContactoWhatsApp.objects.exists())
        self.assertIn('NO es el configurado', EventoWebhook.objects.first().detalle)
        self.assertIn('no se respondió', EventoWebhook.objects.first().detalle)


class SoloChatsNuevosTests(_BaseLineas):
    @mock.patch('wa_coexistencia.webhook.requests')
    def test_se_responde_una_sola_vez_a_cada_persona(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje(ARG, wa_id='a'))
        self.assertEqual(pedidos.post.call_count, 2)
        self.enviar_aviso(_mensaje(ARG, wa_id='b'))
        self.enviar_aviso(_mensaje(ARG, wa_id='c'))
        self.assertEqual(pedidos.post.call_count, 2)   # nunca más, ni pasadas las 24 h
        ContactoLinea.objects.update(ultima_respuesta=ContactoLinea.objects.get().ultima_respuesta.replace(year=2020))
        self.enviar_aviso(_mensaje(ARG, wa_id='d'))
        self.assertEqual(pedidos.post.call_count, 2)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_cada_persona_es_un_chat_nuevo_por_separado(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje(ARG, telefono='5491100000001', wa_id='a'))
        self.enviar_aviso(_mensaje(ARG, telefono='5491100000002', wa_id='b'))
        self.assertEqual(pedidos.post.call_count, 4)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_a_quien_ya_le_escribiste_vos_desde_el_celular_no_se_le_responde(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_cambio('smb_message_echoes', ARG, message_echoes=[{'from': '5492915379798', 'to': CLIENTE, 'id': 'e1'}]))
        self.assertTrue(ContactoLinea.objects.get(telefono=CLIENTE).existente)
        self.enviar_aviso(_mensaje(ARG))
        pedidos.post.assert_not_called()

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_el_historial_y_los_contactos_de_la_app_cuentan_como_chats_existentes(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_cambio('history', ARG, history=[{'metadata': {'phase': 0}, 'threads': [{'id': '5491100000010', 'messages': []}]}]))
        self.enviar_aviso(_cambio('smb_app_state_sync', ARG, state_sync=[
            {'type': 'contact', 'action': 'add', 'contact': {'full_name': 'Ana', 'phone_number': '+54 9 11 0000-0011'}},
            {'type': 'contact', 'action': 'remove', 'contact': {'phone_number': '5491100000012'}},
        ]))
        existentes = set(ContactoLinea.objects.filter(existente=True).values_list('telefono', flat=True))
        self.assertEqual(existentes, {'5491100000010', '5491100000011'})   # el "remove" no cuenta
        self.enviar_aviso(_mensaje(ARG, telefono='5491100000010'))
        pedidos.post.assert_not_called()

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_formatos_raros_del_historial_no_rompen_nada(self, pedidos):
        for valor in ({'history': 'x'}, {'history': [None, 3, {'threads': [None, {'id': None}]}]},
                      {'state_sync': [None, {'type': 'contact', 'contact': None}]}, {'message_echoes': [{'to': 'abc'}]}):
            for campo in ('history', 'smb_app_state_sync', 'smb_message_echoes'):
                self.assertEqual(self.enviar_aviso(_cambio(campo, ARG, **valor)).status_code, 200)
        self.assertFalse(ContactoLinea.objects.exists())

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_con_la_linea_apagada_anota_el_contacto_pero_no_responde(self, pedidos):
        LineaWhatsApp.objects.update(activa=False)
        self.enviar_aviso(_mensaje(ARG))
        pedidos.post.assert_not_called()
        contacto = ContactoLinea.objects.get()
        self.assertIsNotNone(contacto.ultimo_mensaje)
        self.assertIsNone(contacto.ultima_respuesta)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_si_falla_el_pdf_no_se_repite_la_bienvenida_y_queda_el_error(self, pedidos):
        pedidos.post.side_effect = [_ok(), mock.Mock(ok=False, status_code=400, text='{"error":"archivo"}')]
        with self.assertLogs('wa_coexistencia.webhook', level='ERROR'):
            self.enviar_aviso(_mensaje(ARG, wa_id='a'))
        contacto = ContactoLinea.objects.get()
        self.assertIsNotNone(contacto.ultima_respuesta)
        self.assertIn('400', contacto.ultimo_error)
        pedidos.post.side_effect = None
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje(ARG, wa_id='b'))
        self.assertEqual(pedidos.post.call_count, 2)   # no vuelve a salir nada

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_sin_el_modo_solo_nuevos_se_repite_pasadas_las_horas(self, pedidos):
        pedidos.post.return_value = _ok()
        LineaWhatsApp.objects.update(solo_chats_nuevos=False, horas_entre_respuestas=24)
        self.enviar_aviso(_mensaje(ARG, wa_id='a'))
        self.enviar_aviso(_mensaje(ARG, wa_id='b'))
        self.assertEqual(pedidos.post.call_count, 2)
        from datetime import timedelta
        from django.utils import timezone
        ContactoLinea.objects.update(ultima_respuesta=timezone.now() - timedelta(hours=25))
        self.enviar_aviso(_mensaje(ARG, wa_id='c'))
        self.assertEqual(pedidos.post.call_count, 4)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_los_mensajes_reintentados_por_meta_y_las_reacciones_no_cuentan(self, pedidos):
        pedidos.post.return_value = _ok()
        self.enviar_aviso(_mensaje(ARG, wa_id='r', tipo='reaction'))
        pedidos.post.assert_not_called()
        self.enviar_aviso(_mensaje(ARG, wa_id='igual'))
        ContactoLinea.objects.update(ultima_respuesta=None)
        self.enviar_aviso(_mensaje(ARG, wa_id='igual'))
        self.assertEqual(pedidos.post.call_count, 2)


class SinArchivoYSinTokenTests(_BaseLineas):
    @mock.patch('wa_coexistencia.webhook.requests')
    def test_sin_archivo_solo_sale_la_bienvenida(self, pedidos):
        pedidos.post.return_value = _ok()
        LineaWhatsApp.objects.update(archivo='')
        self.enviar_aviso(_mensaje(ARG))
        self.assertEqual(pedidos.post.call_count, 1)

    @mock.patch('wa_coexistencia.webhook.requests')
    def test_sin_token_queda_anotado_el_motivo(self, pedidos):
        with mock.patch.dict(os.environ, {'WHATSAPP_TOKEN': ''}):
            with self.assertLogs('wa_coexistencia.webhook', level='ERROR'):
                self.enviar_aviso(_mensaje(ARG))
        pedidos.post.assert_not_called()
        self.assertIn('WHATSAPP_TOKEN', ContactoLinea.objects.get().ultimo_error)


class AdminLineasTests(_BaseLineas):
    def setUp(self):
        super().setUp()
        self.client.force_login(User.objects.create_superuser('a@example.com', 'a@example.com', 'ClaveSegura123'))

    def test_la_pantalla_de_lineas_carga_y_trae_el_id_del_numero(self):
        resp = self.client.get(reverse('admin:wa_coexistencia_lineawhatsapp_changelist'))
        self.assertContains(resp, 'Argentina')
        self.assertContains(resp, ARG)
        self.assertEqual(self.client.get(reverse('admin:wa_coexistencia_lineawhatsapp_change', args=[self.linea.pk])).status_code, 200)

    def test_se_pueden_pegar_telefonos_de_chats_existentes(self):
        url = reverse('admin:wa_coexistencia_lineawhatsapp_existentes', args=[self.linea.pk])
        self.assertContains(self.client.get(url), 'ya tenían chat con vos')
        resp = self.client.post(url, {'telefonos': '5491100000001, +54 9 11 0000-0002\n5491100000003;abc\n123'}, follow=True)
        self.assertContains(resp, 'Se cargaron 3 chat(s) existente(s)')
        self.assertEqual(set(ContactoLinea.objects.filter(existente=True).values_list('telefono', flat=True)),
                         {'5491100000001', '5491100000002', '5491100000003'})

    def test_la_accion_lleva_a_esa_pantalla_con_una_sola_linea(self):
        resp = self.client.post(reverse('admin:wa_coexistencia_lineawhatsapp_changelist'),
                                {'action': 'cargar_existentes_action', '_selected_action': [self.linea.pk]})
        self.assertRedirects(resp, reverse('admin:wa_coexistencia_lineawhatsapp_existentes', args=[self.linea.pk]),
                             fetch_redirect_response=False)

    def test_marcar_y_volver_a_considerar_nuevo_desde_los_contactos(self):
        c = ContactoLinea.objects.create(linea=self.linea, telefono=CLIENTE)
        lista = reverse('admin:wa_coexistencia_contactolinea_changelist')
        self.client.post(lista, {'action': 'marcar_existentes_action', '_selected_action': [c.pk]})
        c.refresh_from_db()
        self.assertTrue(c.existente)
        self.client.post(lista, {'action': 'considerar_nuevos_action', '_selected_action': [c.pk]})
        c.refresh_from_db()
        self.assertFalse(c.existente)
        self.assertIsNone(c.ultima_respuesta)


class NombreDeArchivoTests(_Base):
    """Supabase rechaza con 400 los nombres con acentos, espacios o paréntesis: el nombre se limpia al guardar."""

    def test_el_nombre_se_limpia(self):
        from .models import ruta_archivo
        casos = {
            'Guía Atención (1).pdf': 'whatsapp/guia-atencion-1.pdf',
            'MI GUÍA   FINAL.PDF': 'whatsapp/mi-guia-final.pdf',
            'a/b/../c ñandú.jpg': 'whatsapp/c-nandu.jpg',
            '---.pdf': 'whatsapp/archivo.pdf',
            'sin_extension': 'whatsapp/sin_extension',
        }
        for original, esperado in casos.items():
            self.assertEqual(ruta_archivo(None, original), esperado, original)

    def test_un_nombre_largo_se_acorta(self):
        from .models import ruta_archivo
        self.assertLessEqual(len(ruta_archivo(None, 'x' * 300 + '.pdf')), len('whatsapp/') + 60 + 4)

    def test_al_guardar_la_linea_el_archivo_queda_con_el_nombre_limpio(self):
        linea = LineaWhatsApp.objects.create(nombre='Prueba', phone_number_id='777000999')
        with override_settings(MEDIA_ROOT=MEDIA):
            linea.archivo.save('Guía Atención (1).pdf', SimpleUploadedFile('x.pdf', b'%PDF-1.4'))
        self.assertEqual(linea.archivo.name, 'whatsapp/guia-atencion-1.pdf')
        self.addCleanup(shutil.rmtree, MEDIA, ignore_errors=True)
