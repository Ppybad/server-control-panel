"""Piezas con las que se arma cualquier informe: celdas, cuadros y lectura de columnas."""
import re
from dataclasses import dataclass, field
from datetime import datetime

from .conexiones import Nivel

FECHA = r'\d\d-[A-Za-z]{3}-(?:\d{4}|\d\d) \d\d:\d\d(?::\d\d)?'
_MESES = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')


@dataclass(frozen=True)
class Celda:
    texto: str
    orden: str | int = ''
    estilo: str = ''  # 'numero', 'estado', 'fuerte', 'tenue' o 'lista'
    nivel: Nivel = Nivel.VERDE


@dataclass(frozen=True)
class Cuadro:
    columnas: list[str]
    filas: list[list[Celda]]
    titulo: str = ''


@dataclass(frozen=True)
class Informe:
    cuadros: list[Cuadro]
    notas: list[str] = field(default_factory=list)
    problemas: int = 0
    cuenta: int = 0  # se muestra en la pestaña sin alarmar


def leer_fecha(texto: str) -> datetime:
    """"29-Dec-26 13:35:20", con o sin segundos o siglo, sin depender del idioma del sistema."""
    dia, mes, resto = texto.split('-', 2)
    anio, hora = resto.split(' ')
    formato = f"%d-%m-{'%Y' if len(anio) == 4 else '%y'} {'%H:%M:%S' if hora.count(':') == 2 else '%H:%M'}"
    return datetime.strptime(f'{dia}-{_MESES.index(mes.lower()) + 1}-{resto}', formato)


def numero(texto: str) -> Celda:
    return Celda(f'{int(texto):,}', int(texto), 'numero')


def momento(texto: str | None) -> Celda:
    if not texto:
        return Celda('—', '', 'tenue')
    fecha = leer_fecha(texto)
    return Celda(f'{fecha:%d/%m/%Y %H:%M}', fecha.isoformat(), 'tenue')


def inicio_columnas(guiones: str) -> list[int]:
    return [m.start() for m in re.finditer('-+', guiones)]


def cortar(linea: str, columnas: list[int]) -> list[str]:
    """Corta por la línea de guiones. Falla si un valor invade la columna siguiente."""
    if any(linea[c - 1:c].strip() for c in columnas[1:]):
        raise ValueError(f'columnas desalineadas: {linea!r}')
    return [linea[a:b].strip() for a, b in zip(columnas, [*columnas[1:], None])]
