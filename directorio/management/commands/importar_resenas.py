"""Importa opiniones que un profesional ya tenía en otra plataforma, desde un CSV.

Por defecto NO escribe nada: muestra qué importaría (modo prueba). Con `--apply` las guarda.

Columnas del CSV (con encabezado, UTF-8, separadas por coma o punto y coma):
    email      el email con el que el profesional se registró (o `id`, el número de su perfil)
    autor      cómo se muestra quien opinó (conviene solo el nombre de pila o una inicial)
    texto      la opinión
    puntaje    1 a 5 (opcional)
    fecha      AAAA-MM-DD o DD/MM/AAAA (opcional: si falta, hoy)
    origen     dónde se dejó, ej. "Doctoralia, 2025" (opcional; se muestra en el perfil)

Las opiniones entran PENDIENTES: el profesional las aprueba desde su portal (Opiniones), que es su permiso para
mostrarlas. Solo si ya tenés su autorización por escrito usá `--aprobadas` para que se vean de entrada.
Las que ya existen (mismo profesional, autor y texto) se saltean, así se puede volver a correr sin duplicar.
"""
import csv
import datetime
import io

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from directorio.models import Psicologo, Resena


def _fecha(texto):
    texto = (texto or '').strip()
    if not texto:
        return None
    for formato in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.datetime.strptime(texto, formato).date()
        except ValueError:
            pass
    raise ValueError(f'fecha no entendida: "{texto}"')


class Command(BaseCommand):
    help = 'Importa opiniones de pacientes desde un CSV (modo prueba salvo --apply).'

    def add_arguments(self, parser):
        parser.add_argument('archivo')
        parser.add_argument('--apply', action='store_true', help='Guarda de verdad (sin esto solo muestra).')
        parser.add_argument('--aprobadas', action='store_true',
                            help='Entran ya aprobadas (solo si el profesional te dio permiso por escrito).')

    def handle(self, *args, **opciones):
        try:
            with open(opciones['archivo'], encoding='utf-8-sig', newline='') as f:
                contenido = f.read()
        except OSError as e:
            raise CommandError(f'No pude abrir el archivo: {e}')
        separador = ';' if contenido.split('\n', 1)[0].count(';') > contenido.split('\n', 1)[0].count(',') else ','
        filas = list(csv.DictReader(io.StringIO(contenido), delimiter=separador))
        if not filas:
            raise CommandError('El archivo no tiene filas.')

        estado = Resena.APROBADA if opciones['aprobadas'] else Resena.PENDIENTE
        nuevas, repetidas, errores = [], 0, []
        for n, fila in enumerate(filas, start=2):   # la fila 1 es el encabezado
            fila = {(k or '').strip().lower(): (v or '').strip() for k, v in fila.items()}
            try:
                psicologo = self._psicologo(fila)
                autor, texto = fila.get('autor', ''), fila.get('texto', '')
                if not autor or not texto:
                    raise ValueError('faltan autor o texto')
                puntaje = int(fila['puntaje']) if fila.get('puntaje') else None
                if puntaje is not None and not 1 <= puntaje <= 5:
                    raise ValueError('el puntaje tiene que ser de 1 a 5')
                fecha = _fecha(fila.get('fecha'))
            except (ValueError, Psicologo.DoesNotExist) as e:
                errores.append(f'  fila {n}: {e}')
                continue
            if psicologo.resenas.filter(autor=autor, texto=texto).exists() or any(
                    x['psicologo'] == psicologo and x['autor'] == autor and x['texto'] == texto for x in nuevas):
                repetidas += 1
                continue
            datos = dict(psicologo=psicologo, autor=autor[:60], texto=texto[:800], puntaje=puntaje,
                         origen=fila.get('origen', '')[:80], estado=estado)
            if fecha:
                datos['fecha'] = fecha
            nuevas.append(datos)

        for x in nuevas:
            self.stdout.write(f'  {x["psicologo"].nombre}: {x["autor"]} ({x["puntaje"] or "sin puntaje"}) - {x["texto"][:60]}')
        if errores:
            self.stdout.write(self.style.ERROR('Filas con problemas (no se importan):'))
            for e in errores:
                self.stdout.write(e)
        resumen = f'{len(nuevas)} para importar, {repetidas} ya estaban, {len(errores)} con problemas.'
        if not opciones['apply']:
            self.stdout.write(f'{resumen} Es una prueba: no se guardó nada. Para guardar, agregá --apply.')
            return
        if errores:
            raise CommandError(f'{resumen} Corregí las filas con problemas y volvé a correrlo (no se guardó nada).')
        with transaction.atomic():
            for x in nuevas:
                resena = Resena.objects.create(**x)
                if estado == Resena.APROBADA:
                    resena.decidir(Resena.APROBADA)
        self.stdout.write(self.style.SUCCESS(
            f'{len(nuevas)} opiniones importadas ({"aprobadas" if opciones["aprobadas"] else "pendientes de que el profesional las apruebe"}).'))

    @staticmethod
    def _psicologo(fila):
        if fila.get('id'):
            return Psicologo.objects.get(pk=int(fila['id']))
        email = fila.get('email', '').lower()
        if not email:
            raise ValueError('falta el email (o el id) del profesional')
        try:
            return Psicologo.objects.get(usuario__email__iexact=email)
        except Psicologo.DoesNotExist:
            raise ValueError(f'no hay ningún profesional con el email {email}')
