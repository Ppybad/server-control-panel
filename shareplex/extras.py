"""Consultas complementarias, agrupadas en la sección de la pantalla donde son útiles.

"show post" se muestra completo por decisión del responsable del panel: puede incluir la última
sentencia SQL, con datos personales, y el panel no tiene inicio de sesión.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Extra:
    clave: str
    orden: str
    titulo: str
    ayuda: str
    sin_datos: str = 'SharePlex no devolvió nada.'


VER_CONFIG = Extra('ver-config', 'view config', 'Ver tablas', 'Contenido de una configuración: qué tablas se replican y a dónde')

SECCIONES: dict[str, tuple[Extra, ...]] = {
    'procesos': (
        Extra('capture', 'show capture', 'Capture', 'Estado de la captura de cambios en la base'),
        Extra('read', 'show read', 'Read', 'Estado de la preparación de los cambios'),
        Extra('export', 'show export', 'Export', 'Estado de los envíos a otros servidores'),
        Extra('import', 'show import', 'Import', 'Estado de lo que se recibe de otros servidores'),
        Extra('post', 'show post', 'Post', 'Lo que se guarda en la base: cuánto falta y cuál fue el último cambio'),
    ),
    'eventos': (
        Extra('statusdb', 'show statusdb', 'Eventos importantes', 'Lo que SharePlex guarda en su base de estado'),
    ),
    'tablas': (
        Extra('sync', 'show sync', 'Tablas desincronizadas', 'Tablas donde SharePlex encontró diferencias al guardar cambios',
              'SharePlex no informó de ninguna tabla desincronizada.'),
        Extra('configs', 'list config', 'Configuraciones', 'Archivos de configuración y cuál está activo'),
        Extra('config-activa', 'show config', 'Configuración activa', 'Datos de la configuración en uso'),
        VER_CONFIG,
    ),
    'sistema': (
        Extra('status', 'status', 'Resumen', 'Resumen del estado de la replicación'),
        Extra('lstatus', 'lstatus', 'Estado completo', 'Procesos y colas con todo el detalle'),
        Extra('orainfo', 'orainfo', 'Oracle', 'Instancias de Oracle que usa SharePlex'),
        Extra('trabajos', 'job status', 'Trabajos', 'Trabajos de comparación, reparación y copia'),
        Extra('parametros', 'list param', 'Parámetros', 'Ajustes de SharePlex y su valor actual'),
    ),
}
EXTRAS = {e.clave: (seccion, e) for seccion, extras in SECCIONES.items() for e in extras}
