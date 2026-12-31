"""Consultas de solo lectura a sp_ctrl, con una única sesión SSH a la central."""
import logging
import re
import shlex
import socket
import time
from dataclasses import dataclass, field

import paramiko

from servidores.services import _connect_ssh

from .extras import EXTRAS, VER_CONFIG, Extra
from .lector import leer
from .models import CentralSharePlex

logger = logging.getLogger('servidores.shareplex')

# Lo único que el panel puede pedirle a SharePlex. Ninguna modifica nada.
SHOW, QSTATUS, LOG = 'show', 'qstatus', 'show log reverse'
CONSULTAS = (SHOW, QSTATUS, LOG)
POST = 'show post'  # en la central es una consulta complementaria

SEGUNDOS_POR_CONSULTA = 25
BYTES_MAXIMOS = 5 * 1024 * 1024
BYTES_LOG = 32 * 1024  # el log sale entero, del más reciente al más antiguo: basta el principio

_NOMBRE_SERVIDOR = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
_PROMPT = re.compile(r'sp_ctrl \([^)\n]*\)>[ \t]*')
# El log se muestra por páginas: ENTER pide otra y "q" sale. Sin la "q", sp_ctrl no termina
PAGINAS_LOG = 6
PAGINAS_EXTRA = 40
BYTES_EXTRA = 256 * 1024
_PIDE_USUARIO = re.compile(r'supply a login and password|^\s*login:|invalid (?:user|login|password)', re.I | re.M)
_DIALOGO_ACCESO = re.compile(r'^(?:Default port is now|Please supply a login|\s*login:|\s*password:).*\n?', re.I | re.M)
_PREGUNTA_ACCESO = re.compile(r'^Please supply a login and password', re.I | re.M)
_ACCESO_INVALIDO = re.compile(r'^(?:\s*(?:login|password):)*\s*invalid (?:user|login|password)', re.I | re.M)
_PORTADA = re.compile(r'\A\s*(?:\*.*\n)+')
# Con otros signos, SharePlex podría cortar mal "usuario/contraseña@servidor"
_SIN_SIGNOS_RAROS = re.compile(r'[\w.!#$%&*+=?^~-]+')
_RECHAZADO = '{} no aceptó el usuario o la contraseña. No se ha vuelto a intentar.'
LARGO_MAXIMO_ORDEN = 256  # límite de sp_ctrl según Quest
_PAGINADOR = re.compile(r'event_log \(\d+/\d+\)[ \t]*')
# Al pasar páginas de más, sp_ctrl pita y protesta, a veces en mitad de una línea del log
_PROTESTA = re.compile(r'\x07Invalid input\.\n')
_AVISO_PAGINA = re.compile(r'^(?:Press (?:ENTER|p) for .*|End of event log\.)\n?', re.M)
_NO_RECONOCIDA = re.compile(r'\A\s*(?:invalid|unknown|unrecognized)\b', re.I)
_ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')


class ErrorConsulta(Exception):
    """La consulta no dio un resultado utilizable; el mensaje es para el usuario."""


class ErrorInicioSesion(ErrorConsulta):
    """El otro servidor no aceptó el usuario o la contraseña. No se reintenta."""


def servidor_valido(nombre: str) -> bool:
    return bool(_NOMBRE_SERVIDOR.fullmatch(nombre))


def orden_extra(extra: Extra, nombre: str = '') -> str:
    if EXTRAS.get(extra.clave, ('', None))[1] != extra:
        raise ValueError(f'consulta no permitida: {extra.orden!r}')
    if extra != VER_CONFIG:
        return extra.orden
    if not servidor_valido(nombre):  # las configuraciones siguen las mismas reglas: un nombre simple
        raise ErrorConsulta('Escribe el nombre de la configuración tal como sale en «Configuraciones».')
    return f'{extra.orden} {nombre}'


def construir_orden(consulta: str, puerto: int, destino: str = '') -> str:
    if consulta not in CONSULTAS and not (destino and consulta == POST):
        raise ValueError(f'consulta no permitida: {consulta!r}')
    if not destino:
        return consulta
    if not servidor_valido(destino):
        raise ValueError(f'nombre de servidor no válido: {destino!r}')
    return f'{consulta} on {destino}:{int(puerto)}'


def construir_comando(central: CentralSharePlex) -> str:
    """Sesión de login para cargar el perfil del usuario, como al entrar a mano.

    Sin terminal: con ella, sp_ctrl se queda parado tras la portada.
    """
    variables = [f'SP_COP_TPORT={central.puerto}', f'SP_COP_UPORT={central.puerto}']
    if central.vardir:
        variables.append(f'SP_SYS_VARDIR={central.vardir}')
    interior = shlex.join(['exec', 'env', *variables, central.ruta_sp_ctrl])
    return shlex.join(['timeout', str(SEGUNDOS_POR_CONSULTA), 'bash', '-lc', interior])


def limpiar(salida: str, orden: str, *, paginada: bool | None = None) -> str:
    """Quita prompts y eco: sin terminal, sp_ctrl puede escribirlos o no."""
    texto = _ANSI.sub('', salida).replace('\r', '')
    if orden == LOG if paginada is None else paginada:
        texto = _AVISO_PAGINA.sub('', _PAGINADOR.sub('', _PROTESTA.sub('', texto)))
        texto = re.sub(r'\n{3,}', '\n', texto)  # el hueco que deja cada cambio de página
    texto = _PROMPT.sub('', texto.replace('\x07', ''))
    return '\n'.join(l for l in texto.split('\n') if l.strip().lower() not in (orden.lower(), 'exit'))


def _limpiar_extra(salida: str, orden: str) -> str:
    salida = _PORTADA.sub('', limpiar(salida, orden, paginada=True)).strip('\n')
    if _NO_RECONOCIDA.match(salida):
        raise ErrorConsulta(f'SharePlex no aceptó "{orden}": {_extracto(salida)}')
    return salida


def _extracto(salida: str) -> str:
    lineas = [l.strip() for l in salida.splitlines() if l.strip()]
    return ' / '.join(lineas[-4:])[:300] or 'sin respuesta'


def _validar(consulta: str, orden: str, salida: str) -> str:
    if consulta == SHOW:
        correcta = bool(leer(rotular('x', consulta, salida)).procesos)
    else:
        correcta = consulta != QSTATUS or 'Queues Statistics' in salida
    if not correcta:
        raise ErrorConsulta(f'Respuesta inesperada a "{orden}": {_extracto(salida)}')
    return salida


class _Paginada(Exception):
    """La salida viene por páginas y hay que repetir la orden pasando de página."""


@dataclass(frozen=True)
class Remoto:
    """Otro servidor al que se pregunta desde la central, con su usuario."""
    servidor: str
    usuario: str
    clave: str = field(repr=False)

    def entrada(self, consulta: str, puerto: int) -> str:
        """Lo que se escribe en sp_ctrl. Va por la entrada estándar: no se ve en la lista de procesos.

        Una sola orden cada vez: si el acceso falla, sp_ctrl leería la siguiente como otro usuario.
        """
        orden = construir_orden(consulta, puerto, self.servidor)
        if all(_SIN_SIGNOS_RAROS.fullmatch(v) for v in (self.usuario, self.clave)):
            orden = f'{consulta} on {self.usuario}/{self.clave}@{self.servidor}:{puerto}'
            if len(orden) > LARGO_MAXIMO_ORDEN:
                raise ErrorConsulta('El usuario y la contraseña son demasiado largos para SharePlex.')
            return orden
        return f'{orden}\n{self.usuario}\n{self.clave}'

    def rechazado(self, cruda: str) -> bool:
        """Con signos raros la primera pregunta es normal; otra significa que no aceptó la respuesta."""
        directa = all(_SIN_SIGNOS_RAROS.fullmatch(v) for v in (self.usuario, self.clave))
        return len(_PREGUNTA_ACCESO.findall(cruda)) > (0 if directa else 1) or bool(_ACCESO_INVALIDO.search(cruda))

    def ocultar(self, texto: str) -> str:
        """Quita las líneas donde SharePlex repitiera el acceso."""
        return '\n'.join(l for l in texto.split('\n')
                         if f'{self.usuario}/{self.clave}@' not in l and l.strip() != self.clave)


class Sesion:
    def __init__(self, central: CentralSharePlex):
        self.central = central
        self._cliente = paramiko.SSHClient()
        self._cliente.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    def __enter__(self) -> 'Sesion':
        host = self.central.host
        try:
            _connect_ssh(self._cliente, host.ip_host, host.puerto_conexion or 22, host.usuario, host.password)
        except paramiko.AuthenticationException as err:
            self._cliente.close()
            raise ErrorConsulta('El servidor rechazó el usuario o la contraseña del host.') from err
        except (paramiko.SSHException, OSError, EOFError) as err:
            self._cliente.close()
            raise ErrorConsulta(f'No se pudo conectar por SSH a {host.ip_host}: {err}') from err
        return self

    def __exit__(self, *_) -> None:
        self._cliente.close()

    def _ejecutar(self, orden: str, recortar_en: int | None = None, *, paginas: int = 0, entrada: str = '') -> str:
        """Con recortar_en deja de leer al llegar a ese tamaño y descarta la línea a medias.

        "entrada" es lo que se escribe de verdad si no debe aparecer en los mensajes.
        """
        limite = time.monotonic() + SEGUNDOS_POR_CONSULTA + 5
        datos = bytearray()
        try:
            with self._cliente.get_transport().open_session(timeout=10) as canal:
                canal.set_combine_stderr(True)
                canal.settimeout(SEGUNDOS_POR_CONSULTA + 5)
                canal.exec_command(construir_comando(self.central))
                pasar = '\n' * (paginas - 1) + 'q\n' if paginas else ''
                try:
                    canal.sendall(f'{entrada or orden}\n{pasar}exit\n'.encode())
                    canal.shutdown_write()
                except OSError:
                    pass  # el comando terminó antes de leer: su salida explica por qué
                while bloque := canal.recv(65536):
                    datos += bloque
                    if not paginas and b'Press ENTER for' in datos:
                        raise _Paginada  # sin una "q", sp_ctrl no terminaría
                    if recortar_en and len(datos) >= recortar_en:
                        return datos[:recortar_en].rpartition(b'\n')[0].decode('utf-8', errors='replace')
                    if len(datos) > BYTES_MAXIMOS or time.monotonic() > limite:
                        raise ErrorConsulta(f'"{orden}" devolvió demasiados datos o tardó demasiado.')
                codigo = canal.recv_exit_status()
        except socket.timeout as err:
            raise ErrorConsulta(f'"{orden}" no respondió a tiempo.') from err
        except (paramiko.SSHException, OSError, EOFError) as err:
            raise ErrorConsulta(f'Se cortó la conexión al ejecutar "{orden}": {err}') from err
        if codigo == 124:  # lo cortó "timeout"
            raise ErrorConsulta(f'"{orden}" no respondió en {SEGUNDOS_POR_CONSULTA} segundos.')
        return datos.decode('utf-8', errors='replace')

    def consultar(self, consulta: str) -> str:
        """Ejecuta una consulta en la central y devuelve la salida limpia."""
        orden = construir_orden(consulta, self.central.puerto)
        logger.info('SharePlex %s en %s', orden, self.central.host.ip_host)
        try:
            salida = limpiar(self._ejecutar(orden, **_opciones(consulta)), orden)
        except _Paginada as err:
            raise ErrorConsulta(f'"{orden}" devolvió una lista por páginas que no se esperaba.') from err
        return _validar(consulta, orden, salida)

    def consultar_extra(self, extra: Extra, nombre: str = '') -> str:
        orden = orden_extra(extra, nombre)
        logger.info('SharePlex %s en %s', orden, self.central.host.ip_host)
        try:
            salida = self._ejecutar(orden)
        except _Paginada:
            salida = self._ejecutar(orden, BYTES_EXTRA, paginas=PAGINAS_EXTRA)
        return _limpiar_extra(salida, orden)

    def consultar_post(self, remoto: Remoto) -> str:
        """"show post" de otro servidor. No tiene una forma conocida: se devuelve tal cual."""
        orden = construir_orden(POST, self.central.puerto, remoto.servidor)
        entrada = remoto.entrada(POST, self.central.puerto)
        logger.info('SharePlex %s desde %s', orden, self.central.host.ip_host)
        try:
            cruda = self._ejecutar(orden, entrada=entrada)
        except _Paginada:  # si hay páginas, el acceso ya se aceptó: repetirlo no suma intentos fallidos
            cruda = self._ejecutar(orden, BYTES_EXTRA, paginas=PAGINAS_EXTRA, entrada=entrada)
        cruda = _PROMPT.sub('', remoto.ocultar(cruda.replace('\r', '')))
        if remoto.rechazado(cruda):
            raise ErrorInicioSesion(_RECHAZADO.format(remoto.servidor))
        return _limpiar_extra(_DIALOGO_ACCESO.sub('', cruda), orden)

    def consultar_remoto(self, consulta: str, remoto: Remoto) -> str:
        """Ejecuta una consulta en otro servidor con un único intento de acceso."""
        orden = construir_orden(consulta, self.central.puerto, remoto.servidor)
        logger.info('SharePlex %s desde %s', orden, self.central.host.ip_host)
        try:
            cruda = self._ejecutar(orden, **_opciones(consulta), entrada=remoto.entrada(consulta, self.central.puerto))
        except _Paginada as err:
            raise ErrorConsulta(f'"{orden}" devolvió una lista por páginas que no se esperaba.') from err
        cruda = remoto.ocultar(cruda.replace('\r', ''))
        salida = _DIALOGO_ACCESO.sub('', limpiar(cruda, orden, paginada=consulta == LOG))
        try:
            _validar(consulta, orden, salida)
            if consulta == LOG and not leer(rotular('x', LOG, salida)).eventos and _PIDE_USUARIO.search(cruda):
                raise ErrorConsulta('sin eventos')
        except ErrorConsulta as err:
            if _PIDE_USUARIO.search(cruda):
                raise ErrorInicioSesion(_RECHAZADO.format(remoto.servidor)) from err
            raise
        return salida


def _opciones(consulta: str) -> dict[str, int]:
    return {'recortar_en': BYTES_LOG, 'paginas': PAGINAS_LOG} if consulta == LOG else {}


def rotular(servidor: str, consulta: str, salida: str) -> str:
    """Antepone el prompt que espera el lector, con el servidor al que se preguntó de verdad."""
    return f'sp_ctrl ({servidor}:0)> {consulta}\n{salida}\n'
