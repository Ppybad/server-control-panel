"""Cuadros de list config, view config y list param."""
import re

from .cuadros import FECHA, Celda, Cuadro, Informe, cortar, inicio_columnas, momento, numero

_ARCHIVO = re.compile(r'^(\S+)\s+(\S+)\s+(\S+)\s*$')
_MODIFICADO = re.compile(rf'^Last Modified At:\s+({FECHA})\s+Size:\s*(\d+)\s*(?:Internal Name:.*)?$')
_RUTA = re.compile(r'^(?:[\w.-]+:[\w.-]+\*)?([\w.-]+)@([\w.]+)$')
_DEFECTO = re.compile(r'^\s+Default\s+Value:\s*(.*?)\s*$')
_APLICA = {'Live': 'Al momento', 'Restart Process': 'Al reiniciar el proceso',
           'Restart Cop': 'Al reiniciar SharePlex'}


def leer_archivos(lineas: list[str]) -> Informe:
    if lineas[0].split()[:4] != ['File', 'Name', 'State', 'Datasource'] or not lineas[1].startswith('---'):
        raise ValueError('cabecera desconocida')
    datos = [l for l in lineas[2:] if l.strip()]
    archivos = []
    for nombre, detalle in zip(datos[::2], datos[1::2], strict=True):
        a, d = _ARCHIVO.match(nombre), _MODIFICADO.match(detalle)
        if not a or not d:
            raise ValueError(f'archivo desconocido: {nombre!r}')
        archivos.append((a[2] == 'Active', a[1], a[2], a[3], momento(d[1]), numero(d[2])))
    archivos.sort(key=lambda a: (a[0], a[4].orden), reverse=True)
    filas = [[Celda(nombre, estilo='fuerte'),
              Celda('Activa', 0, 'estado') if activa else Celda('Inactiva' if estado == 'Inactive' else estado, 1, 'tenue'),
              Celda('—' if base == 'Unknown' else base), fecha, tamano]
             for activa, nombre, estado, base, fecha, tamano in archivos]
    activas = [a[1] for a in archivos if a[0]]
    return Informe([Cuadro(['Archivo', 'Estado', 'Base', 'Modificado', 'Tamaño (bytes)'], filas)],
                   [f'{len(filas)} archivos. En uso: {", ".join(activas) or "ninguno"}.'])


def leer_contenido(lineas: list[str]) -> Informe:
    if not (m := re.match(r'^\s*Datasource\s*:\s*(\S+)\s*$', lineas[0], re.I)):
        raise ValueError('cabecera desconocida')
    filas, servidores = [], set()
    for linea in filter(str.strip, lineas[1:]):
        if linea.lstrip().startswith('#'):
            continue  # comentario del archivo
        origen, destino, rutas = linea.split()
        partes = [_RUTA.match(r) for r in rutas.split('+')]
        if not all(partes):
            raise ValueError(f'ruta desconocida: {rutas[:80]!r}')
        nombres = sorted({p[1] for p in partes}, key=str.lower)
        servidores.update(nombres)
        filas.append([Celda(origen.upper(), estilo='fuerte'),
                      Celda('Igual' if origen.upper() == destino.upper() else destino.upper()),
                      Celda(str(len(nombres)), len(nombres), 'numero'), Celda(', '.join(nombres), estilo='lista')])
    if not filas:
        raise ValueError('sin tablas')
    return Informe([Cuadro(['Tabla', 'Nombre en el destino', 'Servidores', 'Se envía a'], filas)],
                   [f'{len(filas)} tablas de {m[1]} hacia {len(servidores)} servidores.'])


def leer_parametros(lineas: list[str]) -> Informe:
    parametros: list[dict[str, str]] = []
    grupo, columnas = '', []
    for linea in lineas:
        limpia = linea.strip()
        if not limpia or limpia.split()[:2] == ['Parameter', 'Name']:
            continue
        if limpia.endswith('parameters:'):
            grupo, columnas = limpia.removesuffix('parameters:').strip(), []
        elif limpia.startswith('---'):
            columnas = inicio_columnas(linea)
        elif (m := _DEFECTO.match(linea)) and parametros:
            parametros[-1]['defecto'] = m[1] or '(vacío)'
        elif len(columnas) == 4 and linea.startswith('SP_'):
            nombre, valor, unidad, aplica = cortar(linea, columnas)
            parametros.append({'grupo': grupo, 'nombre': nombre, 'valor': valor, 'unidad': unidad, 'aplica': aplica})
        else:
            raise ValueError(f'línea desconocida: {linea!r}')
    if not parametros:
        raise ValueError('sin parámetros')
    parametros.sort(key=lambda p: 'defecto' not in p)
    cambiados = sum('defecto' in p for p in parametros)
    filas = [[Celda(p['nombre'], estilo='fuerte'),
              Celda(f"{p['valor'] or '(vacío)'} {p['unidad']}".strip(), estilo='fuerte' if 'defecto' in p else ''),
              Celda(p.get('defecto', 'Sin cambios'), estilo='' if 'defecto' in p else 'tenue'),
              Celda(p['grupo'], estilo='tenue'), Celda(_APLICA.get(p['aplica'], p['aplica']), estilo='tenue')]
             for p in parametros]
    return Informe([Cuadro(['Parámetro', 'Valor actual', 'Valor original', 'Grupo', 'Un cambio se aplica'], filas)],
                   [f'{len(filas)} parámetros; {cambiados} tienen un valor distinto del original y salen primero.'])
