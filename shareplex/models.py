from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from servidores.models import Host

# Estos valores acabarán en un comando remoto: solo se admiten rutas simples.
validar_ruta_sp_ctrl = RegexValidator(
    r'\A(?:/[\w.-]+)*/?sp_ctrl\Z',
    'Debe ser "sp_ctrl" o su ruta completa, por ejemplo /opt/shareplex/bin/sp_ctrl.',
)
validar_directorio = RegexValidator(
    r'\A(?:/[\w.-]+)+/?\Z',
    'Debe ser una ruta completa de Linux, sin espacios, por ejemplo /opt/shareplex/vardir.',
)


class CentralSharePlex(models.Model):
    """Servidor central de la estrella; desde él se consulta a los demás con "on".

    Los usuarios de los demás servidores se piden en cada consulta y no se guardan.
    """

    nombre = models.CharField(max_length=100, unique=True)
    host = models.ForeignKey(Host, on_delete=models.CASCADE, related_name='centrales_shareplex')
    puerto = models.PositiveIntegerField(
        default=5100, validators=[MinValueValidator(1), MaxValueValidator(65535)])
    ruta_sp_ctrl = models.CharField(
        max_length=200, default='sp_ctrl', validators=[validar_ruta_sp_ctrl])
    vardir = models.CharField(max_length=200, blank=True, validators=[validar_directorio])
    notas = models.TextField(blank=True)
    # "Marcar como revisados" oculta los eventos hasta esta hora (la del servidor); en SharePlex no se borra nada
    eventos_ocultos_hasta = models.DateTimeField(null=True, editable=False)
    ocupada_desde = models.DateTimeField(null=True, editable=False)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']
        verbose_name = 'central SharePlex'
        verbose_name_plural = 'centrales SharePlex'

    def __str__(self) -> str:
        return f'{self.nombre} ({self.host.ip_host}:{self.puerto})'


class LecturaServidor(models.Model):
    """Última salida de cada servidor. Si falla, conserva la anterior junto al error."""

    central = models.ForeignKey(CentralSharePlex, on_delete=models.CASCADE, related_name='lecturas')
    servidor = models.CharField(max_length=100)
    es_central = models.BooleanField(default=False)
    salida = models.TextField(blank=True)
    fechas = models.JSONField(default=dict)  # cuándo se ejecutó cada comando de la salida
    # Para separar los eventos nuevos: cuándo se leyó el registro la vez anterior y cuál era el último
    log_previo = models.DateTimeField(null=True)
    ultimo_evento_previo = models.DateTimeField(null=True)
    error = models.TextField(blank=True)
    fecha_ok = models.DateTimeField(null=True)
    fecha_intento = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['central', 'es_central', 'servidor'], name='lectura_por_servidor'),
        ]


class ResultadoExtra(models.Model):
    """Última respuesta de cada consulta complementaria, de la central o de otro servidor."""

    central = models.ForeignKey(CentralSharePlex, on_delete=models.CASCADE, related_name='extras')
    servidor = models.CharField(max_length=100, blank=True, default='')  # vacío: la central
    clave = models.CharField(max_length=20)
    orden = models.CharField(max_length=150)
    salida = models.TextField(blank=True)
    fecha = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['central', 'servidor', 'clave'], name='extra_por_servidor')]


class MuestraCola(models.Model):
    """Historial de pendientes de cada cola, para ver si sube o baja."""

    central = models.ForeignKey(CentralSharePlex, on_delete=models.CASCADE, related_name='muestras')
    servidor = models.CharField(max_length=100)
    tipo = models.CharField(max_length=10)
    cola = models.CharField(max_length=100)
    pendientes = models.PositiveBigIntegerField()
    mensajes = models.PositiveBigIntegerField()
    fecha = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=['central', 'fecha'], name='muestra_central_fecha')]
