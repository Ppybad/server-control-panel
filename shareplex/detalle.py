"""Convierte en filas las respuestas de show capture, read, export, import, post y statusdb.

Si una respuesta no tiene la forma conocida se devuelve None y la pantalla enseña el texto
original: es preferible a mostrar una tabla incompleta.
"""
import re
from dataclasses import dataclass, replace
from datetime import datetime

from .conexiones import Nivel, nivel_estado
from .cuadros import leer_fecha
from .resumen import GRAVEDAD, titulo_evento

_CONTADORES = {
    'Captured': 'Cambios detectados', 'Forwarded': 'Cambios preparados', 'Exported': 'Enviado',
    'Imported': 'Recibido', 'Posted': 'Cambios guardados',
}
_FILA = re.compile(r'^\s*(\S+)\s+([A-Za-z].*?)\s+(\d+)\s+(\d\d-[A-Za-z]{3}-\d\d \d\d:\d\d:\d\d)(?:\s+(\d+)\s+(\d+))?\s*$')
_COLA = re.compile(r'^Source\s*:.*\bQueue\s*:\s*(\S+)\s*$')
_OPERACION = re.compile(r'^(INSERT|UPDATE|DELETE)\s+\w+\s+"([^"]+)"\."([^"]+)"\s+at\s+(\d\d/\d\d/\d\d \d\d:\d\d:\d\d)$')
_VERBOS = {'INSERT': 'Insertó en', 'UPDATE': 'Actualizó', 'DELETE': 'Borró de'}
_GUIONES = re.compile(r'^\s*-+(?:\s+-+)*\s*$')
_AVISO = re.compile(r'^(Info|Warning|Error)\s+(\S.*?)\s*$', re.I)


@dataclass(frozen=True)
class FilaDetalle:
    nombre: str
    estado: str
    contador: int
    desde: datetime
    pendientes: int | None
    ultimo: str = ''
    ultima_fecha: datetime | None = None

    @property
    def nivel(self) -> Nivel:
        return nivel_estado(self.estado)


@dataclass(frozen=True)
class TablaDetalle:
    contador: str
    filas: list[FilaDetalle]
    con_pendientes: bool
    con_ultimo: bool

    @property
    def problemas(self) -> int:
        return sum(f.nivel != Nivel.VERDE for f in self.filas)


@dataclass(frozen=True)
class Aviso:
    nivel: str
    titulo: str
    texto: str

    @property
    def gravedad(self) -> int:
        return GRAVEDAD.get(self.nivel.lower(), 2)


def _leer_filas(texto: str) -> TablaDetalle:
    """Lanza ValueError ante cualquier cabecera o fila desconocida."""
    filas: list[FilaDetalle] = []
    contador = cola = anterior = previa = ''
    columnas: list[str] = []
    en_tabla = en_operacion = con_ultimo = False
    for linea in texto.expandtabs().splitlines():
        limpia = linea.strip()
        if m := _COLA.match(limpia):
            cola, en_tabla = m[1], False
        elif _GUIONES.match(linea):
            columnas = anterior.split()
            if (len(columnas) not in (4, 6) or columnas[0] not in ('Source', 'Target') or columnas[1] != 'Status'
                    or columnas[2] not in _CONTADORES or columnas[3:] not in (['Since'], ['Since', 'Total', 'Backlog'])):
                raise ValueError(f'cabecera desconocida: {anterior!r}')
            nombre = _CONTADORES[columnas[2]] + (' (KB)' if previa.strip() == 'KBytes' else '')
            if contador not in ('', nombre):
                raise ValueError('mezcla tablas distintas')
            contador, en_tabla, en_operacion = nombre, True, False
        elif not limpia or limpia.startswith('Host'):
            en_tabla = en_operacion = False
        elif en_tabla:
            m = _FILA.match(linea)
            if not m or (m[6] is None) != (len(columnas) == 4):
                raise ValueError(f'fila desconocida: {limpia!r}')
            filas.append(FilaDetalle(cola or m[1], m[2], int(m[3]), leer_fecha(m[4]), int(m[6]) if m[6] else None))
        elif limpia == 'Last operation posted:':
            en_operacion = con_ultimo = True
        elif en_operacion and filas and not limpia.startswith('Redo log'):
            if m := _OPERACION.match(limpia):
                cambio = {'ultimo': f'{_VERBOS[m[1]]} {m[2]}.{m[3]}',
                          'ultima_fecha': datetime.strptime(m[4], '%m/%d/%y %H:%M:%S')}
            else:
                cambio = {'ultimo': 'Operación interna' if limpia == 'INTERNAL OPERATION' else limpia}
            filas[-1] = replace(filas[-1], **cambio)
        if limpia:
            previa, anterior = anterior, linea
    if not filas:
        raise ValueError('sin filas')
    filas.sort(key=lambda f: (-f.nivel, -(f.pendientes or 0), f.nombre.lower()))
    return TablaDetalle(contador, filas, len(columnas) == 6, con_ultimo)


def leer_tabla(texto: str) -> TablaDetalle | None:
    try:
        return _leer_filas(texto)
    except ValueError:
        return None


def leer_avisos(texto: str) -> list[Aviso] | None:
    """Lo que SharePlex guarda en su base de estado, lo grave primero."""
    lineas = [l for l in texto.expandtabs().splitlines() if l.strip()]
    inicio = next((i for i, l in enumerate(lineas) if _GUIONES.match(l)), None)
    if inicio is None:
        return None
    partes = [_AVISO.match(l) for l in lineas[inicio + 1:]]
    if not all(partes):
        return None
    return sorted((Aviso(m[1], titulo_evento(m[2]), m[2]) for m in partes), key=lambda a: a.gravedad)
