"""Sesiones abiertas con otros servidores.

Las contraseñas viven solo en la memoria del proceso web: no llegan a la base de datos, a
los registros ni a la cookie, que guarda únicamente un código al azar. Se olvidan al cerrar
la sesión, tras 15 minutos sin uso o al reiniciar el panel.
"""
import secrets
import threading
import time
from dataclasses import dataclass, field

SEGUNDOS_SIN_USO = 15 * 60
_CLAVE_SESION = 'shareplex_accesos'


@dataclass
class Acceso:
    usuario: str
    clave: str = field(repr=False)
    vence: float


_abiertos: dict[str, Acceso] = {}
_candado = threading.Lock()


def _nombre(central_id: int, destino: str) -> str:
    return f'{central_id}/{destino}'


def abrir(sesion, central_id: int, destino: str, usuario: str, clave: str) -> None:
    cerrar(sesion, central_id, destino)
    codigo = secrets.token_urlsafe(32)
    with _candado:
        _abiertos[codigo] = Acceso(usuario, clave, time.monotonic() + SEGUNDOS_SIN_USO)
    sesion[_CLAVE_SESION] = {**sesion.get(_CLAVE_SESION, {}), _nombre(central_id, destino): codigo}


def obtener(sesion, central_id: int, destino: str, *, usar: bool = False) -> Acceso | None:
    """Con usar=True renueva los 15 minutos."""
    codigo = sesion.get(_CLAVE_SESION, {}).get(_nombre(central_id, destino))
    ahora = time.monotonic()
    with _candado:
        for vencido in [c for c, a in _abiertos.items() if a.vence <= ahora]:
            del _abiertos[vencido]
        acceso = _abiertos.get(codigo)
        if acceso and usar:
            acceso.vence = ahora + SEGUNDOS_SIN_USO
    return acceso


def cerrar(sesion, central_id: int, destino: str) -> None:
    codigos = dict(sesion.get(_CLAVE_SESION, {}))
    codigo = codigos.pop(_nombre(central_id, destino), None)
    if codigo:
        with _candado:
            _abiertos.pop(codigo, None)
        sesion[_CLAVE_SESION] = codigos


def conectados(sesion, central_id: int) -> list[str]:
    """Servidores de esta central con la sesión todavía abierta en este navegador."""
    destinos = [n.partition('/')[2] for n in sesion.get(_CLAVE_SESION, {}) if n.startswith(f'{central_id}/')]
    return sorted(d for d in destinos if obtener(sesion, central_id, d))
