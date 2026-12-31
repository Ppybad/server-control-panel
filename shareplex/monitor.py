"""Pide las lecturas, las guarda y prepara el estado que muestran las pantallas."""
import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .conexiones import Estrella, armar_estrella
from .consulta import (CONSULTAS, LOG, POST, QSTATUS, SHOW, ErrorConsulta, ErrorInicioSesion, Remoto, Sesion,
                       construir_orden, orden_extra, rotular)
from .extras import Extra
from .lector import Lectura, leer
from .models import CentralSharePlex, LecturaServidor, MuestraCola, ResultadoExtra

logger = logging.getLogger('servidores.shareplex')

CADUCIDAD_CENTRAL = timedelta(minutes=5)
CADUCIDAD_DESTINO = timedelta(minutes=15)
BLOQUEO_MAXIMO = timedelta(minutes=10)
HISTORIAL = timedelta(days=7)
VENTANA_TENDENCIA = timedelta(hours=1)
HUECO_MAXIMO = timedelta(minutes=15)

_BLOQUE = re.compile(r'^sp_ctrl \([^)\n]*:0\)> (' + '|'.join(map(re.escape, CONSULTAS)) + r')\n', re.M)


class ConsultaEnCurso(ErrorConsulta):
    """Ya hay otra consulta a la misma central."""


@dataclass(frozen=True)
class Estado:
    estrella: Estrella | None
    central: LecturaServidor | None
    caducada: bool
    errores_destino: dict[str, str]


def separar(salida: str) -> dict[str, str]:
    """Deshace "rotular": texto de cada comando guardado."""
    partes = _BLOQUE.split(salida)
    return {consulta: texto.removesuffix('\n') for consulta, texto in zip(partes[1::2], partes[2::2])}


def _guardar(central: CentralSharePlex, servidor: str, es_central: bool, nuevas: dict[str, str]) -> None:
    """Sustituye solo los comandos ejecutados; los demás conservan su texto y su fecha."""
    ahora = timezone.now()
    filtro = {'es_central': True} if es_central else {'es_central': False, 'servidor': servidor}
    with transaction.atomic():
        anterior = central.lecturas.filter(**filtro).first()
        textos = separar(anterior.salida) if anterior else {}
        fechas = {c: (anterior.fechas.get(c) or anterior.fecha_ok.isoformat()) for c in textos}
        previo = {}
        if LOG in nuevas and LOG in textos:
            ultimo = max((e.fecha for e in leer(rotular(servidor, LOG, textos[LOG])).eventos), default=None)
            previo = {'log_previo': datetime.fromisoformat(fechas[LOG]),
                      'ultimo_evento_previo': ultimo and timezone.make_aware(ultimo)}
        textos |= nuevas
        fechas |= dict.fromkeys(nuevas, ahora.isoformat())
        # La estrella es tan reciente como el más antiguo de los dos comandos que la forman
        base = [datetime.fromisoformat(fechas[c]) for c in (SHOW, QSTATUS) if c in fechas]
        LecturaServidor.objects.update_or_create(
            central=central, **filtro,
            defaults={**previo, 'servidor': servidor, 'fechas': fechas, 'fecha_ok': min(base, default=ahora),
                      'fecha_intento': ahora, 'error': '',
                      'salida': ''.join(rotular(servidor, c, textos[c]) for c in CONSULTAS if c in textos)})
        if QSTATUS in nuevas:
            MuestraCola.objects.bulk_create(
                MuestraCola(central=central, servidor=c.servidor, tipo=c.tipo, cola=c.nombre,
                            pendientes=c.pendientes, mensajes=c.mensajes, fecha=ahora)
                for c in leer(rotular(servidor, QSTATUS, nuevas[QSTATUS])).colas if c.completa)
    MuestraCola.objects.filter(central=central, fecha__lt=ahora - HISTORIAL).delete()


def _guardar_error(central: CentralSharePlex, servidor: str, es_central: bool, error: ErrorConsulta) -> None:
    """Conserva la última salida buena; las pantallas la muestran como caducada."""
    filtro = {'es_central': True} if es_central else {'es_central': False, 'servidor': servidor}
    LecturaServidor.objects.update_or_create(
        central=central, **filtro,
        defaults={'error': str(error), 'fecha_intento': timezone.now()},
        create_defaults={'servidor': servidor, 'error': str(error), 'fecha_intento': timezone.now()})


def _nombre_central(central: CentralSharePlex, nuevas: dict[str, str]) -> str:
    """Solo qstatus dice cómo se llama; hasta entonces se usa la IP."""
    if m := re.search(r'Queues Statistics for (\S+)', nuevas.get(QSTATUS, '')):
        return m[1]
    anterior = central.lecturas.filter(es_central=True).first()
    return anterior.servidor if anterior else central.host.ip_host


@contextmanager
def _en_exclusiva(central: CentralSharePlex) -> Iterator[None]:
    """Una consulta a la vez por central, aunque varias personas pulsen el botón."""
    ahora = timezone.now()
    fila = CentralSharePlex.objects.filter(pk=central.pk)
    libre = Q(ocupada_desde=None) | Q(ocupada_desde__lt=ahora - BLOQUEO_MAXIMO)
    if not fila.filter(libre).update(ocupada_desde=ahora):
        raise ConsultaEnCurso('Ya hay una consulta en curso. Espera unos segundos.')
    try:
        yield
    finally:
        fila.update(ocupada_desde=None)


def consultar(central: CentralSharePlex, consulta: str) -> None:
    """Ejecuta un solo comando en la central."""
    with _en_exclusiva(central):
        try:
            with Sesion(central) as sesion:
                nuevas = {consulta: sesion.consultar(consulta)}
        except ErrorConsulta as err:
            _guardar_error(central, central.host.ip_host, True, err)
            raise
        _guardar(central, _nombre_central(central, nuevas), True, nuevas)


def consultar_extra(central: CentralSharePlex, extra: Extra, nombre: str = '') -> None:
    """Se guarda aparte: si falla, ni la estrella ni la respuesta anterior cambian."""
    orden = orden_extra(extra, nombre)
    with _en_exclusiva(central):
        with Sesion(central) as sesion:
            salida = sesion.consultar_extra(extra, nombre)
        _guardar_extra(central, '', extra.clave, orden, salida)


def consultar_post(central: CentralSharePlex, remoto: Remoto) -> None:
    """"show post" de otro servidor. Tampoco cambia la estrella si falla."""
    with _en_exclusiva(central):
        with Sesion(central) as sesion:
            salida = sesion.consultar_post(remoto)
        _guardar_extra(central, remoto.servidor, 'post', construir_orden(POST, central.puerto, remoto.servidor), salida)


def _guardar_extra(central: CentralSharePlex, servidor: str, clave: str, orden: str, salida: str) -> None:
    ResultadoExtra.objects.update_or_create(
        central=central, servidor=servidor, clave=clave,
        defaults={'orden': orden, 'salida': salida, 'fecha': timezone.now()})


def consultar_remoto(central: CentralSharePlex, remoto: Remoto, consultas: Iterable[str]) -> None:
    """Lee otro servidor desde la central. Se detiene en el primer fallo."""
    with _en_exclusiva(central):
        try:
            with Sesion(central) as sesion:
                for consulta in consultas:
                    salida = sesion.consultar_remoto(consulta, remoto)
                    _guardar(central, remoto.servidor, False, {consulta: salida})
        except ErrorInicioSesion:
            raise  # no dice nada del estado del servidor
        except ErrorConsulta as err:
            _guardar_error(central, remoto.servidor, False, err)
            raise


def tendencia(muestras: Iterable[tuple[datetime, int]]) -> tuple[int, bool]:
    """(minutos que lleva sin bajar, si creció en las 3 últimas lecturas). Orden cronológico."""
    lista = list(muestras)
    if not lista or not lista[-1][1]:
        return 0, False
    inicio = lista[-1][0]
    for (fecha, valor), (siguiente, posterior) in zip(reversed(lista[:-1]), reversed(lista)):
        if not valor or valor > posterior or siguiente - fecha > HUECO_MAXIMO:
            break
        inicio = fecha
    ultimos = [valor for _, valor in lista[-3:]]
    creciendo = len(ultimos) == 3 and ultimos[0] < ultimos[1] < ultimos[2]
    return int((lista[-1][0] - inicio).total_seconds() // 60), creciendo


def interpretar(central: CentralSharePlex, lecturas: Iterable[LecturaServidor]) -> Lectura:
    """Lee las salidas guardadas, añade la tendencia de las colas y quita los eventos ya revisados."""
    lectura = leer(''.join(l.salida for l in lecturas))

    muestras = defaultdict(list)
    recientes = central.muestras.filter(fecha__gte=timezone.now() - VENTANA_TENDENCIA).order_by('fecha')
    for servidor, tipo, cola, fecha, pendientes in recientes.values_list(
            'servidor', 'tipo', 'cola', 'fecha', 'pendientes'):
        muestras[servidor, tipo, cola].append((fecha, pendientes))
    for i, cola in enumerate(lectura.colas):
        minutos, creciendo = tendencia(muestras[cola.servidor, cola.tipo, cola.nombre])
        lectura.colas[i] = replace(cola, minutos_sin_bajar=minutos, creciendo=creciendo)
    if central.eventos_ocultos_hasta:
        hasta = timezone.make_naive(central.eventos_ocultos_hasta)
        lectura.eventos = [e for e in lectura.eventos if e.fecha > hasta]
    return lectura


def limpiar_eventos(central: CentralSharePlex) -> int:
    """Oculta los eventos ya leídos. Usa la hora del último, por si los relojes no coinciden."""
    eventos = interpretar(central, central.lecturas.all()).eventos
    if eventos:
        central.eventos_ocultos_hasta = timezone.make_aware(max(e.fecha for e in eventos))
        central.save(update_fields=['eventos_ocultos_hasta'])
    return len(eventos)


def estado(central: CentralSharePlex) -> Estado:
    lecturas = list(central.lecturas.all())
    propia = next((l for l in lecturas if l.es_central), None)
    if propia is None or not propia.fecha_ok:
        return Estado(None, propia, True, {})
    ahora = timezone.now()
    destinos = [l for l in lecturas if not l.es_central]
    vigentes = [l for l in destinos if l.fecha_ok and not l.error and ahora - l.fecha_ok <= CADUCIDAD_DESTINO]
    lectura = interpretar(central, [propia, *vigentes])
    caducada = ahora - propia.fecha_ok > CADUCIDAD_CENTRAL
    # Como solo se consultan a mano, una lectura vieja se ignora; un fallo reciente sí es señal
    fallos = {l.servidor: l.error for l in destinos if l.error and ahora - l.fecha_intento <= CADUCIDAD_DESTINO}
    return Estado(
        armar_estrella(lectura, central=propia.servidor, sin_respuesta=fallos.keys(), caducada=caducada),
        propia, caducada, fallos)
