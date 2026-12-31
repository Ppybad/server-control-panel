"""Convierte en cuadros las respuestas de las secciones Tablas replicadas e Información del sistema.

Igual que en "detalle.py", ante una línea desconocida se devuelve None y se enseña el original.
"""
import re
from collections.abc import Callable
from datetime import datetime

from .conexiones import Nivel, nivel_estado
from .configuracion import leer_archivos, leer_contenido, leer_parametros
from .cuadros import FECHA, Celda, Cuadro, Informe, cortar, inicio_columnas, leer_fecha, momento, numero
from .lector import PROCESOS

_SYNC = re.compile(rf'^\s*(\d+)\s+Table "([^"]+)"\."([^"]+)" out of sync for queue (\S+) since ({FECHA})\s*$')
_PID_DESDE = re.compile(rf'^\s*(\d*)\s*({FECHA})?\s*$')
_ATRIBUTO = re.compile(r'^\s+(Data/Host|Queue Name|DataSrc-DataDst|Number of failures):\s*(.*?)\s*$')
_COLA = re.compile(rf'^(Capture|Export|Post)\s+(\d+)\s+(\d+)\s+(\d+)(?:\s+({FECHA})\s+({FECHA}))?\s*$')
_DATO = re.compile(r'^([^:]+?)\s*:\s*(.*?)\s*$')
_DATOS_CONFIG = {
    'File Name': 'Archivo', 'Datasource': 'Base', 'Activated': 'Activada', 'Actid': 'Número de activación',
    'Total Objects': 'Tablas en la configuración', 'Total Objects Replicating': 'Tablas replicándose',
    'Total Objects Not Replicating': 'Tablas sin replicar',
}
_NOTAS = {
    'System is used as a source machine': 'Este servidor se usa como origen: envía sus cambios a otros.',
    'There is 1 active configuration file': 'Hay 1 configuración activa.',
}


def _sync(lineas: list[str]) -> Informe:
    inicio = next(i for i, l in enumerate(lineas) if l.startswith('-----'))
    partes = [_SYNC.match(l) for l in lineas[inicio + 1:] if l.strip()]
    if not partes or not all(partes):
        raise ValueError('fila desconocida')
    partes.sort(key=lambda m: leer_fecha(m[5]), reverse=True)
    filas = [[Celda(f'{m[2]}.{m[3]}', estilo='fuerte'), Celda(m[4]), numero(m[1]), momento(m[5])] for m in partes]
    ultima = partes[0]
    return Informe([Cuadro(['Tabla', 'Servidor', 'Diferencias', 'Desde'], filas)], [
        f'{len(filas)} avisos de tablas con diferencias. El más reciente: {ultima[2]}.{ultima[3]}, en {ultima[4]}, '
        f'el {leer_fecha(ultima[5]):%d/%m/%Y a las %H:%M}.'], cuenta=len(filas))


def _config(lineas: list[str]) -> Informe:
    filas, notas, problemas = [], [], 0
    for linea in filter(str.strip, lineas):
        if not (m := _DATO.match(linea)):
            notas.append(linea.strip())
            continue
        malo = m[1] == 'Total Objects Not Replicating' and m[2] != '0'
        problemas += malo
        valor = momento(m[2]).texto if re.fullmatch(FECHA, m[2]) else m[2]
        filas.append([Celda(_DATOS_CONFIG.get(m[1], m[1])),
                      Celda(valor, estilo='estado' if malo else 'fuerte', nivel=Nivel.ROJO if malo else Nivel.VERDE)])
    if lineas[0].split(':')[0].strip() != 'File Name':
        raise ValueError('cabecera desconocida')
    return Informe([Cuadro(['Dato', 'Valor'], filas)], notas, problemas)


def _estado(lineas: list[str]) -> Informe:
    """Sirve para "status" y "lstatus", que añade detalles bajo cada proceso y la lista de colas."""
    if lineas[1].split() != ['Process', 'State', 'PID', 'Running', 'Since']:
        raise ValueError('cabecera desconocida')
    cortes = inicio_columnas(lineas[2])
    if len(cortes) != 4:
        raise ValueError('columnas desconocidas')
    procesos: list[dict[str, str]] = []
    colas: list[dict[str, str]] = []
    notas: list[str] = []
    actual, en_notas = procesos, False
    for i, linea in enumerate(lineas[3:], 3):
        if not linea.strip():
            en_notas = True
        elif en_notas:
            notas.append(_NOTAS.get(linea.strip(), linea.strip()))
        elif linea.strip() == 'Queues:':
            if lineas[i + 1].split()[:3] != ['Type', '#', 'Msgs']:
                raise ValueError('cabecera de colas desconocida')
            actual = colas
        elif actual is colas and (linea.startswith('---') or linea.split()[:3] == ['Type', '#', 'Msgs']):
            continue
        elif (m := _ATRIBUTO.match(linea)) and actual:
            actual[-1][m[1]] = m[2]
        elif actual is colas and (m := _COLA.match(linea)):
            colas.append(dict(zip(('tipo', 'mensajes', 'mb', 'edad', 'antiguo', 'reciente'), m.groups())))
        elif (actual is procesos and not any(linea[c - 1:c].strip() for c in cortes[1:3])
              and (m := _PID_DESDE.match(linea[cortes[2]:])) and linea[cortes[1]:cortes[2]].strip()):
            procesos.append({'tipo': linea[:cortes[1]].strip(), 'estado': linea[cortes[1]:cortes[2]].strip(),
                             'pid': m[1], 'desde': m[2]})
        else:
            raise ValueError(f'línea desconocida: {linea!r}')
    if not procesos:
        raise ValueError('sin procesos')

    def paso(tipo: str) -> int:
        return PROCESOS.index(tipo) if tipo in PROCESOS else len(PROCESOS)
    detallado = any('Data/Host' in p for p in procesos)
    procesos.sort(key=lambda p: (-nivel_estado(p['estado']), paso(p['tipo']), p.get('Queue Name', '').lower()))
    filas = []
    for p in procesos:
        nivel = nivel_estado(p['estado'])
        fila = [Celda(p['tipo'], paso(p['tipo']), 'fuerte'), Celda(p['estado'], f'{nivel.gravedad}{p["estado"]}', 'estado', nivel)]
        if detallado:
            fila += [Celda(p.get('Data/Host', '')), Celda(p.get('Queue Name', '')),
                     numero(p['Number of failures']) if 'Number of failures' in p else Celda('0', 0, 'numero')]
        filas.append([*fila, momento(p['desde']), Celda(p['pid'], int(p['pid'] or 0), 'tenue')])
    columnas = ['Proceso', 'Estado', *(['Servidor o base', 'Cola', 'Fallos'] if detallado else []), 'En marcha desde', 'PID']
    cuadros = [Cuadro(columnas, filas, 'Procesos' if colas else '')]
    if colas:
        colas.sort(key=lambda c: (paso(c['tipo']), c.get('Queue Name', '').lower()))
        cuadros.append(Cuadro(
            ['Cola', 'Tipo', 'Mensajes', 'Tamaño (MB)', 'Antigüedad (min)', 'Mensaje más reciente'],
            [[Celda(c.get('Queue Name', ''), estilo='fuerte'), Celda(c['tipo'], paso(c['tipo'])), numero(c['mensajes']),
              numero(c['mb']), numero(c['edad']), momento(c['reciente'])] for c in colas], 'Colas'))
        notas.append('Mensajes incluye los ya leídos. Para saber cuántos faltan, usa «Ver colas».')
    return Informe(cuadros, notas, sum(nivel_estado(p['estado']) != Nivel.VERDE for p in procesos))


def _trabajos(lineas: list[str]) -> Informe:
    trabajos: list[dict] = []
    columnas: list[int] = []
    for linea in filter(str.strip, lineas):
        if m := re.match(r'^(Job ID|PID|Host|Started|Job Type|Status)\s*:\s*(.*?)\s*$', linea):
            if m[1] == 'Job ID':
                trabajos.append({'tablas': []})
                columnas = []
            trabajos[-1][m[1]] = m[2]
        elif linea.split()[:2] == ['ID', 'Tablename']:
            continue
        elif linea.startswith('---'):
            columnas = inicio_columnas(linea)
        elif len(columnas) == 7:
            trabajos[-1]['tablas'].append(cortar(linea, columnas))
        else:
            raise ValueError(f'línea desconocida: {linea!r}')
    if not trabajos:
        raise ValueError('sin trabajos')
    filas, cuadros, notas, problemas = [], [], [], 0
    for t in reversed(trabajos):  # el más reciente primero
        estado = t['Status']
        dias = (datetime.now() - leer_fecha(t['Started'])).days
        nivel = nivel_estado(estado)
        if estado.startswith('Done'):
            nivel = Nivel.VERDE
        elif nivel != Nivel.ROJO:
            nivel = Nivel.AMARILLO if dias else Nivel.VERDE
        if nivel == Nivel.AMARILLO:
            notas.append(f'El trabajo {t["Job ID"]} empezó hace {dias} días y no ha terminado.')
        problemas += nivel != Nivel.VERDE
        filas.append([Celda(t['Job ID'], int(t['Job ID']), 'fuerte'), Celda(t.get('Job Type', '')),
                      Celda(estado, nivel.gravedad, 'estado', nivel), momento(t['Started']), Celda(t.get('PID', ''), estilo='tenue')])
        if t['tablas']:
            cuadros.append(Cuadro(
                ['Tabla', 'Estado', 'Filas', '% completado', 'Tiempo'],
                [[Celda(tabla.replace('"', ''), estilo='fuerte'), Celda(e), numero(n) if n.isdigit() else Celda(n),
                  Celda(avance or '—'), Celda(total)] for _, tabla, e, _, n, avance, total in t['tablas']],
                f'Tablas del trabajo {t["Job ID"]}'))
    return Informe([Cuadro(['Trabajo', 'Tipo', 'Estado', 'Empezó', 'PID'], filas), *cuadros], notas, problemas)


def _oracle(lineas: list[str]) -> Informe:
    if ' '.join(lineas).strip() != 'Oracle information is not available':
        raise ValueError('formato desconocido')
    return Informe([], ['SharePlex respondió que no tiene información de Oracle disponible.'])


_LECTORES: dict[str, Callable[[list[str]], Informe]] = {
    'sync': _sync, 'config-activa': _config, 'status': _estado, 'lstatus': _estado,
    'configs': leer_archivos, 'ver-config': leer_contenido, 'parametros': leer_parametros,
    'trabajos': _trabajos, 'orainfo': _oracle}


def leer_informe(clave: str, texto: str) -> Informe | None:
    lector = _LECTORES.get(clave)
    if not lector or not texto.strip():
        return None
    try:
        return lector(texto.expandtabs().splitlines())
    except (ValueError, IndexError, KeyError, StopIteration):
        return None
