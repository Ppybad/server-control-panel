import math
import re
from datetime import datetime, timedelta

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from servidores.models import Host

from . import accesos
from .conexiones import Conexion, Nivel
from .consulta import LOG, POST, QSTATUS, SHOW, ErrorConsulta, ErrorInicioSesion, Remoto, rotular
from .detalle import leer_avisos, leer_tabla
from .extras import EXTRAS, SECCIONES, VER_CONFIG
from .forms import AccesoForm, CentralForm
from .informes import leer_informe
from .lector import Evento, leer
from .models import CentralSharePlex, LecturaServidor
from .monitor import (consultar, consultar_extra, consultar_post, consultar_remoto, estado, interpretar, limpiar_eventos,
                      separar)
from .resumen import agrupar_eventos, filas_colas, filas_procesos

ANCHO, ALTO = 1000, 600
HORAS_GRAFICA = 24
PUNTOS_GRAFICA = 300
# Un botón por comando: clave en la dirección -> (comando, texto, icono)
BOTONES = {
    'procesos': (SHOW, 'Ver procesos', 'fa-cogs'),
    'colas': (QSTATUS, 'Ver colas', 'fa-layer-group'),
    'eventos': (LOG, 'Ver eventos', 'fa-list'),
}


def inicio(request, pk=None):
    """Lista las centrales y sirve el mismo formulario para registrar o editar."""
    central = get_object_or_404(CentralSharePlex, pk=pk) if pk else None
    form = CentralForm(request.POST if request.method == 'POST' else None, instance=central)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Central SharePlex guardada correctamente.')
        return redirect('shareplex_inicio')
    return render(request, 'shareplex/inicio.html', {
        'form': form,
        'editando': central,
        'centrales': CentralSharePlex.objects.select_related('host'),
        'hay_hosts_ssh': Host.objects.filter(tipo_conexion='ssh').exists(),
    })


@require_POST
def eliminar_central(request, pk):
    central = get_object_or_404(CentralSharePlex, pk=pk)
    nombre = central.nombre
    central.delete()
    messages.success(request, f'Central "{nombre}" eliminada. El host no se ha tocado.')
    return redirect('shareplex_inicio')


def _tarjetas(central: CentralSharePlex, lectura: LecturaServidor | None, abierta: str) -> list[dict]:
    """Un resumen por comando ejecutado, con su hora y el texto original."""
    if not lectura or not lectura.fecha_ok:
        return []
    datos, textos = interpretar(central, [lectura]), separar(lectura.salida)
    tarjetas = []
    for clave, (comando, _, icono) in BOTONES.items():
        if comando not in textos:
            continue
        if clave == 'eventos':
            filas = agrupar_eventos(datos.eventos, lectura.servidor)
            problemas = sum(g.importante for g in filas)
        else:
            filas = filas_procesos(datos.procesos) if clave == 'procesos' else filas_colas(datos.colas, datos.procesos)
            problemas = sum(f.nivel != Nivel.VERDE for f in filas)
        tarjetas.append({
            'clave': clave, 'comando': comando, 'icono': icono, 'filas': filas, 'problemas': problemas,
            'texto': textos[comando].strip('\n'), 'abierta': clave == abierta,
            'fecha': datetime.fromisoformat(lectura.fechas[comando]) if comando in lectura.fechas else lectura.fecha_ok,
            **(_novedades(lectura, datos.eventos, textos[LOG]) if clave == 'eventos' else {})})
    return tarjetas


def _novedades(lectura: LecturaServidor, visibles: list[Evento], texto: str) -> dict:
    """Separa lo que apareció desde la consulta anterior y cuenta lo que se marcó como revisado."""
    todos = leer(rotular(lectura.servidor, LOG, texto)).eventos
    corte = lectura.ultimo_evento_previo and timezone.make_naive(lectura.ultimo_evento_previo)

    def es_nuevo(evento: Evento) -> bool:
        return bool(lectura.log_previo) and (corte is None or evento.fecha > corte)
    nuevos = agrupar_eventos((e for e in visibles if es_nuevo(e)), lectura.servidor)
    ocultos = agrupar_eventos((e for e in todos if e not in visibles), lectura.servidor)
    return {
        'previa': lectura.log_previo, 'nuevos': nuevos, 'nuevos_importantes': sum(g.importante for g in nuevos),
        'nuevos_revisados': not nuevos and any(es_nuevo(e) for e in todos),
        'anteriores': agrupar_eventos((e for e in visibles if not es_nuevo(e)), lectura.servidor),
        'ocultos': len(ocultos), 'ocultos_importantes': sum(g.importante for g in ocultos),
        'ultimo_evento': max((e.fecha for e in todos), default=None)}


def _extras(central: CentralSharePlex, abierto: str) -> dict[str, list[dict]]:
    """Por sección: cada consulta complementaria con su última respuesta, si la hay."""
    respuestas = {r.clave: r for r in central.extras.filter(servidor='')}
    secciones = {seccion: [{'extra': e, 'respuesta': respuestas.get(e.clave), 'abierto': e.clave == abierto,
                            'pide_nombre': e == VER_CONFIG} for e in extras]
                 for seccion, extras in SECCIONES.items()}
    for seccion, forma, lector in (('procesos', 'tabla', leer_tabla), ('eventos', 'avisos', leer_avisos)):
        for x in secciones[seccion]:
            x[forma] = lector(x['respuesta'].salida) if x['respuesta'] else None
    for seccion in ('tablas', 'sistema'):
        for x in secciones[seccion]:
            x['informe'] = leer_informe(x['extra'].clave, x['respuesta'].salida) if x['respuesta'] else None
            if x['pide_nombre']:  # propone la última que se vio o, si no, la que está activa
                activa = respuestas.get('config-activa')
                nombre = re.search(r'^File Name\s*:\s*(\S+)', activa.salida, re.M) if activa else None
                x['nombre'] = (x['respuesta'].orden.removeprefix(VER_CONFIG.orden).strip() if x['respuesta']
                               else nombre[1] if nombre else '')
        if not any(x['abierto'] for x in secciones[seccion]):
            secciones[seccion][0]['abierto'] = True
    return secciones


def _poner_pestanas(tarjetas: list[dict], extras: dict[str, list[dict]]) -> None:
    for tarjeta in tarjetas:
        tarjeta['pestanas'] = extras.get(tarjeta['clave'], [])
        tarjeta['en_pestana'] = any(x['abierto'] for x in tarjeta['pestanas'])


def _nodos(conexiones: list[Conexion]) -> list[dict]:
    """Reparte las conexiones en una elipse, por nombre para que no cambien de sitio."""
    ordenadas = sorted(conexiones, key=lambda c: c.destino.lower())
    nodos = []
    for i, conexion in enumerate(ordenadas):
        angulo = 2 * math.pi * i / len(ordenadas) - math.pi / 2
        nodos.append({'conexion': conexion,
                      'x': round(ANCHO / 2 + 420 * math.cos(angulo)),
                      'y': round(ALTO / 2 - 10 + 245 * math.sin(angulo))})
    return nodos


@require_GET
def ver_central(request, pk):
    central = get_object_or_404(CentralSharePlex.objects.select_related('host'), pk=pk)
    actual = estado(central)
    contexto = {'central': central, 'estado': actual, 'botones': BOTONES,
                'tarjetas': _tarjetas(central, actual.central, request.GET.get('ver', '')),
                'extras': _extras(central, request.GET.get('extra', '')), 'ver': request.GET.get('ver', ''),
                'conectados': accesos.conectados(request.session, pk)}
    _poner_pestanas(contexto['tarjetas'], contexto['extras'])
    if actual.estrella:
        conexiones = actual.estrella.conexiones
        contexto.update(
            hay_colas=any(s['clave'] == 'colas' for s in contexto['tarjetas']),
            nodos=_nodos(conexiones),
            resumen=[(nivel, sum(c.nivel == nivel for c in conexiones))
                     for nivel in sorted({c.nivel for c in conexiones}, reverse=True)])
    return render(request, 'shareplex/central.html', contexto)


@require_GET
def ver_conexion(request, pk, destino):
    central = get_object_or_404(CentralSharePlex.objects.select_related('host'), pk=pk)
    actual = estado(central)
    conexion = next((c for c in actual.estrella.conexiones if c.destino == destino), None) if actual.estrella else None
    if conexion is None:
        raise Http404('Conexión desconocida')
    desde = timezone.now() - timedelta(hours=HORAS_GRAFICA)
    graficas = []
    for i, etapa in enumerate(e for e in conexion.etapas if e.cola):
        muestras = central.muestras.filter(
            servidor=etapa.cola.servidor, tipo=etapa.cola.tipo, cola=etapa.cola.nombre, fecha__gte=desde)
        puntos = [[timezone.localtime(fecha).strftime('%d/%m %H:%M'), pendientes]
                  for fecha, pendientes in muestras.order_by('fecha').values_list('fecha', 'pendientes')]
        # En cada tramo se conserva el pico, que es lo que interesa ver
        paso = math.ceil(len(puntos) / PUNTOS_GRAFICA) or 1
        puntos = [max(puntos[j:j + paso], key=lambda p: p[1]) for j in range(0, len(puntos), paso)]
        graficas.append({'id': f'datos-{i}', 'etapa': etapa, 'puntos': puntos, 'ultimos': puntos[:-11:-1]})
    tarjetas = _tarjetas(central, central.lecturas.filter(es_central=False, servidor=destino).first(),
                         request.GET.get('ver', ''))
    respuesta = central.extras.filter(servidor=destino, clave='post').first()
    post = {'extra': EXTRAS['post'][1], 'abierto': request.GET.get('extra') == 'post', 'respuesta': respuesta,
            'tabla': leer_tabla(respuesta.salida) if respuesta else None}
    _poner_pestanas(tarjetas, {'procesos': [post]})
    return render(request, 'shareplex/conexion.html', {
        'central': central, 'estado': actual, 'conexion': conexion, 'graficas': graficas,
        'error_destino': actual.errores_destino.get(destino), 'horas': HORAS_GRAFICA, 'acceso': AccesoForm(),
        'tarjetas': tarjetas,
        'conectado': accesos.obtener(request.session, pk, destino), 'botones': BOTONES,
        'eventos': agrupar_eventos(conexion.eventos, actual.estrella.central),
    })


@require_POST
def consultar_ahora(request, pk):
    """Ejecuta en la central el comando del botón pulsado, y ninguno más."""
    central = get_object_or_404(CentralSharePlex.objects.select_related('host'), pk=pk)
    clave = request.POST.get('ver', '')
    if clave not in BOTONES:
        raise Http404('Consulta desconocida')
    url = reverse('shareplex_central', args=[pk])
    try:
        consultar(central, BOTONES[clave][0])
    except ErrorConsulta as err:
        messages.warning(request, str(err))
        return redirect(url)
    messages.success(request, f'Comando ejecutado: {BOTONES[clave][0]}')
    return redirect(f'{url}?ver={clave}#{clave}')


@require_POST
def consultar_complemento(request, pk):
    """Ejecuta una de las consultas complementarias en la central."""
    central = get_object_or_404(CentralSharePlex.objects.select_related('host'), pk=pk)
    if request.POST.get('extra') not in EXTRAS:
        raise Http404('Consulta desconocida')
    seccion, extra = EXTRAS[request.POST['extra']]
    try:
        consultar_extra(central, extra, request.POST.get('nombre', '').strip())
        messages.success(request, f'Comando ejecutado: {extra.orden}')
        ancla = f'#{seccion}'
    except ErrorConsulta as err:
        messages.warning(request, str(err))
        ancla = ''  # el aviso sale arriba: bajar a la sección lo escondería
    return redirect(f"{reverse('shareplex_central', args=[pk])}?ver={seccion}&extra={extra.clave}{ancla}")


@sensitive_post_parameters('clave')
@require_POST
def consultar_otro(request, pk, destino):
    """Abre o cierra la sesión con otro servidor de la estrella, o ejecuta en él un comando."""
    central = get_object_or_404(CentralSharePlex.objects.select_related('host'), pk=pk)
    estrella = estado(central).estrella
    if not estrella or all(c.destino != destino for c in estrella.conexiones):
        raise Http404('Conexión desconocida')
    url = reverse('shareplex_conexion', args=[pk, destino])
    accion = request.POST.get('accion', '')
    if accion == 'cerrar':
        accesos.cerrar(request.session, pk, destino)
        messages.success(request, f'Sesión con {destino} cerrada. La contraseña se ha olvidado.')
        return redirect(url)
    if accion == 'conectar':
        form = AccesoForm(request.POST)
        if not form.is_valid():
            messages.warning(request, 'Escribe el usuario y la contraseña, sin caracteres especiales de control.')
            return redirect(url)
        usuario, clave = form.cleaned_data['usuario'], form.cleaned_data['clave']
        consultas, seccion = (SHOW, QSTATUS), 'procesos'
    elif accion in BOTONES or accion == 'post':
        acceso = accesos.obtener(request.session, pk, destino, usar=True)
        if not acceso:
            messages.warning(request, f'La sesión con {destino} ya se cerró. Vuelve a conectarte.')
            return redirect(url)
        usuario, clave = acceso.usuario, acceso.clave
        consultas, seccion = ((POST,), 'procesos') if accion == 'post' else ((BOTONES[accion][0],), accion)
    else:
        raise Http404('Acción desconocida')
    try:
        remoto = Remoto(destino, usuario, clave)
        if accion == 'post':
            consultar_post(central, remoto)
        else:
            consultar_remoto(central, remoto, consultas)
    except ErrorInicioSesion as err:
        accesos.cerrar(request.session, pk, destino)
        messages.warning(request, str(err))
        return redirect(url)
    except ErrorConsulta as err:
        messages.warning(request, f'{destino}: {err}')
        return redirect(f'{url}?ver=procesos&extra=post' if accion == 'post' else url)
    if accion == 'conectar':
        accesos.abrir(request.session, pk, destino, usuario, clave)
        messages.success(request, f'Conectado a {destino}.')
    else:
        messages.success(request, f'Comando ejecutado en {destino}: {consultas[0]}')
    abierto = '&extra=post' if accion == 'post' else ''
    return redirect(f'{url}?ver={seccion}{abierto}#{seccion}')


@require_POST
def eventos_visibles(request, pk):
    """Limpia la lista de eventos o vuelve a mostrarlos. Solo afecta al panel."""
    central = get_object_or_404(CentralSharePlex, pk=pk)
    if request.POST.get('accion') == 'mostrar':
        central.eventos_ocultos_hasta = None
        central.save(update_fields=['eventos_ocultos_hasta'])
    else:
        limpiar_eventos(central)
        messages.success(request, 'Eventos marcados como revisados para todos los que usan el panel. En SharePlex siguen intactos.')
    return redirect(f"{reverse('shareplex_central', args=[pk])}?ver=eventos#eventos")
