"""Une procesos, colas y eventos en las conexiones de la estrella y les da un color."""
import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from enum import IntEnum

from .lector import Cola, Evento, Lectura, Proceso

MINUTOS_AMARILLO = 5
MINUTOS_ROJO = 10
PENDIENTES_ROJO = 100  # una cola pequeña que no baja solo merece atención

_DESTINO_EVENTO = re.compile(r'(?:exporting to|importing from|(?:import|export|host) on) ([\w.-]+)'
                             r'|posting from [^,]+, queue ([\w.-]+)')


class Nivel(IntEnum):
    """Ordenado por gravedad: el nivel de una conexión es el peor de sus partes."""
    VERDE = 0
    AMARILLO = 1
    GRIS = 2
    ROJO = 3

    @property
    def clase(self) -> str:
        return ('status-ok', 'status-warning', 'status-unknown', 'status-error')[self]

    @property
    def etiqueta(self) -> str:
        return ('Normal', 'Atención', 'Sin datos', 'Problema')[self]

    @property
    def gravedad(self) -> int:
        """0 es lo más grave, para ordenar."""
        return Nivel.ROJO - self

    @property
    def marca(self) -> str:
        """Distingue los niveles sin depender del color."""
        return ('✓', '!', '?', '✕')[self]


def nivel_proceso(proceso: Proceso | None) -> Nivel:
    if proceso is None:
        return Nivel.GRIS
    return nivel_estado(proceso.estado)


def nivel_estado(estado: str) -> Nivel:
    estado = estado.lower()
    if 'error' in estado or 'core dumped' in estado or 'killed' in estado:
        return Nivel.ROJO
    if estado in ('running', 'idle'):
        return Nivel.VERDE
    return Nivel.AMARILLO


def nivel_cola(cola: Cola | None) -> Nivel:
    """Usa los pendientes; "Number of messages" incluye los ya leídos y daría falsas alarmas."""
    if cola is None or not cola.completa:
        return Nivel.GRIS
    if not cola.pendientes:
        return Nivel.VERDE
    estancada = cola.minutos_sin_bajar >= MINUTOS_ROJO
    if cola.pendientes_edad_min >= MINUTOS_ROJO or (estancada and cola.pendientes >= PENDIENTES_ROJO):
        return Nivel.ROJO
    if cola.pendientes_edad_min >= MINUTOS_AMARILLO or estancada or cola.creciendo:
        return Nivel.AMARILLO
    return Nivel.VERDE


@dataclass(frozen=True)
class Etapa:
    nombre: str
    servidor: str
    proceso: Proceso | None
    cola: Cola | None = None
    con_cola: bool = True
    caducada: bool = False

    @property
    def nivel(self) -> Nivel:
        if self.caducada:
            return Nivel.GRIS
        nivel = nivel_proceso(self.proceso)
        return max(nivel, nivel_cola(self.cola)) if self.con_cola else nivel


@dataclass
class Conexion:
    destino: str
    ida: list[Etapa]
    vuelta: list[Etapa]
    eventos: list[Evento] = field(default_factory=list)

    @property
    def etapas(self) -> list[Etapa]:
        return [*self.ida, *self.vuelta]

    @property
    def nivel(self) -> Nivel:
        return max((e.nivel for e in self.etapas), default=Nivel.GRIS)

    @property
    def pendientes(self) -> int:
        return sum(e.cola.pendientes or 0 for e in self.etapas if e.cola)

    @property
    def errores(self) -> int:
        return sum(e.nivel.lower() == 'error' for e in self.eventos)


@dataclass
class Estrella:
    central: str
    propias: list[Etapa]
    conexiones: list[Conexion]
    eventos_generales: list[Evento]


def destino_de(evento: Evento, central: str) -> str:
    """Con qué servidor tiene que ver un evento, o '' si no lo dice."""
    m = _DESTINO_EVENTO.search(evento.texto)
    nombre = (m[1] or m[2]) if m else ''
    return evento.servidor if nombre == central else nombre  # visto desde el otro extremo


def _sufijo(origen: str) -> str:
    """'o.BASE-cola' -> 'cola' (la cola puede llevar guiones)."""
    return origen.partition('-')[2]


def armar_estrella(lectura: Lectura, *, central: str = '', sin_respuesta: Collection[str] = (),
                   caducada: bool = False) -> Estrella | None:
    """Si no se indica la central, es el servidor con más Export; sin ninguno devuelve None.

    Los servidores "sin_respuesta" y las lecturas caducadas salen en gris, nunca en verde.
    """
    exports = Counter(p.servidor for p in lectura.procesos if p.tipo == 'Export')
    if not exports:
        return None
    central = central or exports.most_common(1)[0][0]

    # Si una salida aparece dos veces, gana la última
    colas = {(c.servidor, c.tipo, c.nombre): c for c in lectura.colas}
    procesos: dict[tuple[str, str, str], Proceso] = {}
    for p in lectura.procesos:
        clave = {'Export': p.destino, 'Import': p.origen, 'Post': _sufijo(p.origen)}.get(p.tipo, p.origen)
        procesos[p.servidor, p.tipo, clave] = p
    con_datos = {p.servidor for p in lectura.procesos} | set(sin_respuesta)

    def fechar(etapas: list[Etapa]) -> list[Etapa]:
        return [replace(e, caducada=caducada) for e in etapas]

    def conexion(destino: str) -> Conexion:
        ida, vuelta = [], []
        export = procesos.get((central, 'Export', destino))
        if export:
            cola = export.origen
            ida.append(Etapa('Export', central, export, colas.get((central, 'Export', cola))))
            if destino in con_datos:
                ida += [
                    Etapa('Import', destino,
                          procesos.get((destino, 'Import', f'{central}-{cola}'))
                          or procesos.get((destino, 'Import', central)), con_cola=False),
                    Etapa('Post', destino, procesos.get((destino, 'Post', cola)),
                          colas.get((destino, 'Post', cola))),
                ]
        entrada = procesos.get((central, 'Import', destino))
        post = procesos.get((central, 'Post', destino))
        if entrada or post:
            if destino in con_datos:
                remoto = procesos.get((destino, 'Export', central))
                vuelta.append(Etapa('Export', destino, remoto,
                                    colas.get((destino, 'Export', remoto.origen)) if remoto else None))
            vuelta += [
                Etapa('Import', central, entrada, con_cola=False),
                Etapa('Post', central, post, colas.get((central, 'Post', destino))),
            ]
        return Conexion(destino, fechar(ida), fechar(vuelta))

    destinos = {clave for servidor, tipo, clave in procesos
                if servidor == central and tipo in ('Export', 'Import')}
    conexiones = {d: conexion(d) for d in destinos}

    generales = []
    for evento in lectura.eventos:
        conocida = conexiones.get(destino_de(evento, central))
        (conocida.eventos if conocida else generales).append(evento)

    propias = [
        Etapa(p.tipo, central, p, colas.get((central, 'Capture', p.origen)), p.tipo == 'Capture')
        for (servidor, tipo, _), p in procesos.items()
        if servidor == central and tipo in ('Capture', 'Read')
    ]
    return Estrella(
        central, fechar(propias),
        sorted(conexiones.values(), key=lambda c: (-c.nivel, c.destino.lower())), generales)
