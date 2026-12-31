"""Prepara procesos, colas y eventos para leerlos de un vistazo: lo grave primero y sin repetidos."""
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from .conexiones import Nivel, destino_de, nivel_cola, nivel_proceso
from .lector import PROCESOS, Cola, Evento, Proceso

# Mensajes frecuentes de SharePlex, en claro. El original siempre se muestra debajo.
_TITULOS = [(re.compile(patron, re.I), titulo) for patron, titulo in (
    (r'Table "([^"]+)"\."([^"]+)" out of sync', r'Tabla desincronizada: \1.\2'),
    (r'is blocked on "([^"]+)"\."([^"]+)"', r'Espera a que otra sesión libere la tabla \1.\2'),
    (r'is blocked by session', 'Una sesión espera a otra'),
    (r'waiting \d+ seconds for session', 'Espera a que otra sesión termine'),
    (r'cannot read object cache|objcache', 'Falta un archivo interno que Post necesita (object cache)'),
    (r'killed due to', 'El proceso se cerró de golpe'),
    (r'stopped: internal error', 'El proceso se detuvo por un error interno'),
    (r'cannot connect to', 'No se pudo conectar'),
    (r"timed out|couldn't read socket", 'Se cortó la conexión'),
)]
_COLETILLA = re.compile(r'\s*\((?:posting from|exporting to|importing from)[^)]*\)|\s*\[module \w+\]')
_VARIABLE = re.compile(r'rowid \S+|0x[0-9a-f]+|\d+', re.I)
GRAVEDAD = {'error': 0, 'warning': 1}


@dataclass
class GrupoEventos:
    nivel: str
    destino: str
    titulo: str
    texto: str
    ultima: datetime
    primera: datetime
    veces: int = 1

    @property
    def importante(self) -> bool:
        return self.nivel.lower() in GRAVEDAD


def titulo_evento(texto: str) -> str:
    for patron, titulo in _TITULOS:
        if m := patron.search(texto):
            return m.expand(titulo)
    return ''


def agrupar_eventos(eventos: Iterable[Evento], central: str) -> list[GrupoEventos]:
    """Junta los que solo cambian en números. Errores primero y, dentro, lo más reciente."""
    grupos: dict[tuple[str, str, str], GrupoEventos] = {}
    for e in sorted(eventos, key=lambda e: e.fecha, reverse=True):
        texto = _COLETILLA.sub('', e.texto)
        destino = destino_de(e, central)
        clave = (e.nivel, destino, _VARIABLE.sub('#', texto))
        if grupo := grupos.get(clave):
            grupo.veces += 1
            grupo.primera = e.fecha
        else:
            grupos[clave] = GrupoEventos(e.nivel, destino, titulo_evento(texto), texto, e.fecha, e.fecha)
    return sorted(grupos.values(), key=lambda g: GRAVEDAD.get(g.nivel.lower(), 2))


@dataclass(frozen=True)
class Fila:
    """Un proceso o una cola, con el servidor al que atiende y para qué sirve."""
    nivel: Nivel
    dato: Proceso | Cola
    servidor: str
    explicacion: str

    @property
    def paso(self) -> int:
        """Posición en el recorrido de un cambio: Capture, Read, Export, Import, Post."""
        return PROCESOS.index(self.dato.tipo)


def _ordenar(filas: Iterable[Fila]) -> list[Fila]:
    """Problemas primero; después por servidor y en el orden en que viajan los datos."""
    return sorted(filas, key=lambda f: (-f.nivel, f.servidor.lower(), f.paso))


def filas_procesos(procesos: Iterable[Proceso]) -> list[Fila]:
    filas = []
    for p in procesos:
        servidor = {'Export': p.destino, 'Import': p.origen, 'Post': p.origen.partition('-')[2]}.get(p.tipo, '')
        explicacion = {
            'Capture': 'Detecta los cambios de la base',
            'Read': 'Prepara los cambios para enviarlos',
            'Export': f'Envía los cambios a {servidor}',
            'Import': f'Recibe los cambios de {servidor}',
            'Post': f'Guarda en la base los cambios de {servidor or "otro servidor"}',
        }[p.tipo]
        filas.append(Fila(nivel_proceso(p), p, servidor, explicacion))
    return _ordenar(filas)


def filas_colas(colas: Iterable[Cola], procesos: Iterable[Proceso]) -> list[Fila]:
    """El nombre de una cola Export no siempre es el del servidor: lo dice su proceso."""
    destinos = {p.origen: p.destino for p in procesos if p.tipo == 'Export'}
    filas = []
    for c in colas:
        servidor = {'Export': destinos.get(c.nombre, ''), 'Post': c.nombre}.get(c.tipo, '')
        explicacion = {
            'Capture': 'Cambios por preparar',
            'Export': f'Cambios por enviar a {servidor or c.nombre}',
            'Post': f'Cambios de {servidor} por guardar en la base',
        }[c.tipo]
        filas.append(Fila(nivel_cola(c), c, servidor, explicacion))
    return _ordenar(filas)
