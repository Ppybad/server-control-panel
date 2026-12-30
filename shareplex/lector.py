"""Lector de salidas de sp_ctrl (show, qstatus y show log). No se conecta a nada."""
import re
from dataclasses import dataclass, field, replace
from datetime import datetime

PROCESOS = ('Capture', 'Read', 'Export', 'Import', 'Post')

_PROMPT = re.compile(r'^\s*sp_ctrl \(([^:)\s]+)(?::\d+)?\)>\s*(.*?)\s*$')
_REMOTO = re.compile(r'\s+on\s+(?:\S+@)?([\w.-]+)(?::\d+)?\s*$', re.I)
_COLA = re.compile(r'^\s*Name:\s+(\S+)(?:\s+\((\S+)\))?\s+\((Capture|Export|Post) queue\)\s*$')
_MENSAJES = re.compile(r'^\s*Number of messages:\s+(\d+)\s+\(Age\s+(\d+) min; Size\s+(\d+ \w+)\)\s*$')
_PENDIENTES = re.compile(r'^\s*Backlog \(messages\):\s+(\d+)\s+\(Age\s+(\d+) min\)\s*$')
_EVENTO = re.compile(r'^(\w+)\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{1,6})?)\s+(\d+)\s+\d+\s+(.*\S)\s*$')
_ESTADO_PID = re.compile(r'^(.*?)\s*(\d+)?$')
# Títulos, cabeceras y paginador ("event_log (15/60)"): no aportan datos
_RUIDO = re.compile(r'^(Queues Statistics for .*|Process\s+Source\s+Target\s+State.*|\w+ \(\d+/\d+\))\s*$')


@dataclass(frozen=True)
class Proceso:
    servidor: str
    tipo: str
    origen: str
    destino: str
    estado: str
    pid: int | None


@dataclass(frozen=True)
class Cola:
    servidor: str
    nombre: str
    tipo: str
    ruta: str
    mensajes: int | None = None
    edad_min: int | None = None
    tamano: str = ''
    pendientes: int | None = None
    pendientes_edad_min: int | None = None
    minutos_sin_bajar: int = 0  # estos dos salen del historial, no de qstatus
    creciendo: bool = False

    @property
    def completa(self) -> bool:
        return self.mensajes is not None and self.pendientes is not None


@dataclass(frozen=True)
class Evento:
    servidor: str
    nivel: str
    fecha: datetime
    pid: int
    texto: str


@dataclass
class Lectura:
    procesos: list[Proceso] = field(default_factory=list)
    colas: list[Cola] = field(default_factory=list)
    eventos: list[Evento] = field(default_factory=list)
    no_reconocidas: list[tuple[int, str]] = field(default_factory=list)

    @property
    def vacia(self) -> bool:
        return not (self.procesos or self.colas or self.eventos)

    @property
    def colas_incompletas(self) -> list[Cola]:
        return [c for c in self.colas if not c.completa]


def _leer_proceso(linea: str, columnas: list[int], servidor: str) -> Proceso | None:
    """Corta por la línea de guiones: origen y destino pueden venir vacíos."""
    if any(linea[c - 1:c].strip() for c in columnas[1:4]):
        return None  # un nombre invade la columna siguiente: mejor avisar que adivinar
    limites = [*columnas[:4], None]
    tipo, origen, destino, resto = (
        linea[a:b].strip() for a, b in zip(limites, limites[1:]))
    estado, pid = _ESTADO_PID.match(resto).groups()
    if tipo not in PROCESOS or not estado:
        return None
    return Proceso(servidor, tipo, origen, destino, estado, int(pid) if pid else None)


def leer(texto: str) -> Lectura:
    """Lee una o varias salidas seguidas; cada una debe incluir su prompt de sp_ctrl."""
    lectura = Lectura()
    servidor = comando = ''
    columnas: list[int] = []

    for numero, linea in enumerate(texto.expandtabs().splitlines(), 1):
        if m := _PROMPT.match(linea):
            servidor, comando = m[1], m[2].lower()
            columnas = []
            # Con "on" el prompt y el título siguen nombrando al servidor local
            if remoto := _REMOTO.search(m[2]):
                servidor = remoto[1]
                comando = comando[:remoto.start()]
            continue
        if not linea.strip() or _RUIDO.match(linea):
            continue

        if comando == 'show':
            if re.fullmatch(r'[-\s]+', linea):
                columnas = [m.start() for m in re.finditer('-+', linea)]
                continue
            if len(columnas) == 5 and (proceso := _leer_proceso(linea, columnas, servidor)):
                lectura.procesos.append(proceso)
                continue
        elif comando == 'qstatus':
            if m := _COLA.match(linea):
                lectura.colas.append(Cola(servidor, nombre=m[1], tipo=m[3], ruta=m[2] or ''))
                continue
            if lectura.colas and lectura.colas[-1].servidor == servidor:
                if m := _MENSAJES.match(linea):
                    lectura.colas[-1] = replace(
                        lectura.colas[-1], mensajes=int(m[1]), edad_min=int(m[2]), tamano=m[3])
                    continue
                if m := _PENDIENTES.match(linea):
                    lectura.colas[-1] = replace(
                        lectura.colas[-1], pendientes=int(m[1]), pendientes_edad_min=int(m[2]))
                    continue
        elif comando.startswith('show log'):
            if m := _EVENTO.match(linea):
                lectura.eventos.append(
                    Evento(servidor, m[1], datetime.fromisoformat(m[2]), int(m[3]), m[4]))
                continue
        lectura.no_reconocidas.append((numero, linea.strip()))
    return lectura
