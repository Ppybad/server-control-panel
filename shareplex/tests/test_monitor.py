import re
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from shareplex import accesos, monitor
from shareplex.conexiones import Nivel
from shareplex.consulta import (LOG, POST, QSTATUS, SHOW as VER, ErrorConsulta, ErrorInicioSesion, Remoto, Sesion,
                                _Paginada, construir_comando, construir_orden, limpiar, orden_extra)
from shareplex.extras import EXTRAS
from shareplex.models import CentralSharePlex, LecturaServidor, MuestraCola

from .test_lector import SALIDA, SHOW, cola, fila
from .test_vistas import crear_host, crear_host_sin_guardar

_BLOQUES = re.split(r'(?m)^sp_ctrl \((\w+):5100\)> *', SALIDA)
BLOQUES = {(servidor, texto.split('\n')[0].strip()): texto.partition('\n')[2]
           for servidor, texto in zip(_BLOQUES[1::2], _BLOQUES[2::2]) if texto.strip()}
CENTRAL = 'centr1'
REMOTO = next(s for s, _ in BLOQUES if s != CENTRAL)


class ConsultaTests(SimpleTestCase):
    def test_solo_consultas_permitidas_y_nombres_validos(self):
        self.assertEqual(construir_orden('qstatus', 5100, 'sp-a.b'), 'qstatus on sp-a.b:5100')
        for orden, destino in (('stop post', ''), ('show', 'x\nstop post'), ('show', 'x; id'), ('show', '-x')):
            with self.subTest(orden=orden, destino=destino), self.assertRaises(ValueError):
                construir_orden(orden, 5100, destino)

    def test_comando(self):
        central = CentralSharePlex(puerto=5100, ruta_sp_ctrl='/a/bin/sp_ctrl', vardir='/a/var')
        self.assertEqual(
            construir_comando(central),
            "timeout 25 bash -lc 'exec env SP_COP_TPORT=5100 SP_COP_UPORT=5100 SP_SYS_VARDIR=/a/var /a/bin/sp_ctrl'")

    def test_limpiar_con_y_sin_prompt(self):
        for salida in ('sp_ctrl (c:5100)> show\r\n\r\nX\r\nsp_ctrl (c:5100)> exit\r\n',
                       'sp_ctrl (c:5100)> \nX\nsp_ctrl (c:5100)> ', '\x1b[0mX\n'):
            with self.subTest(salida):
                self.assertEqual(limpiar(salida, 'show').strip(), 'X')


    def test_log_sin_restos_del_paginador(self):
        uno, dos, tres = (f'Info     2026-01-01 10:00:0{i}.000001 {i} 9 Import launched, pid = {i}' for i in (3, 2, 1))
        salida = (f'sp_ctrl (c:5100)> \r\n{uno}\r\n\r\n\r\nevent_log (15/60) Press ENTER for next page, q to return to '
                  f'sp_ctrl command line.\r\nIn\x07Invalid input.\r\n\x07Invalid input.\r\n{dos[2:]}\r\n{tres}\r\n\r\n\r\n\r\n'
                  'End of event log.\r\nPress p for previous, q to return to sp_ctrl command line.\r\nsp_ctrl (c:5100)> ')
        self.assertEqual(limpiar(salida, LOG).split('\n'), ['', uno, dos, tres, ''])
        self.assertIn('Invalid input', limpiar('\x07Invalid input.\n', VER))  # en otra orden sí es un error

    def test_recorta_un_log_enorme(self):
        canal = MagicMock()
        canal.recv.return_value = b'linea completa\n' * 1000
        sesion = Sesion(CentralSharePlex(puerto=5100, ruta_sp_ctrl='sp_ctrl'))
        sesion._cliente = MagicMock()
        sesion._cliente.get_transport().open_session().__enter__.return_value = canal
        salida = sesion._ejecutar('show log reverse', 32 * 1024, paginas=6)
        self.assertEqual(set(salida.split('\n')), {'linea completa'})
        self.assertEqual(canal.recv.call_count, 3)
        self.assertEqual(canal.sendall.call_args[0][0], b'show log reverse\n\n\n\n\n\nq\nexit\n')


class RemotoTests(SimpleTestCase):
    PIDE = 'Default port is now set to 5100\nPlease supply a login and password for x:\n'

    def consultar(self, consulta, *respuestas, usuario='ana', clave='secreta'):
        self.entradas, pendientes = [], list(respuestas)

        def ejecutar(_, orden, recortar_en=None, *, paginas=0, entrada=''):
            self.entradas.append(entrada)
            self.orden = orden
            return pendientes.pop(0)
        sesion = Sesion(CentralSharePlex(puerto=5100, ruta_sp_ctrl='sp_ctrl', host=crear_host_sin_guardar()))
        with patch.object(Sesion, '_ejecutar', ejecutar):
            return sesion.consultar_remoto(consulta, Remoto('x', usuario, clave))

    def test_acceso_en_la_propia_orden_y_una_sola_vez(self):
        salida = self.consultar(VER, BLOQUES[REMOTO, VER])
        self.assertIn('Export', salida)
        self.assertEqual(self.entradas, ['show on ana/secreta@x:5100'])
        self.assertEqual(self.orden, 'show on x:5100')  # lo que sale en mensajes y registros

    def test_con_signos_raros_contesta_a_las_preguntas(self):
        salida = self.consultar(QSTATUS, self.PIDE + 'login: password: \n' + BLOQUES[REMOTO, QSTATUS], clave='a@b/c')
        self.assertEqual(self.entradas, ['qstatus on x:5100\nana\na@b/c'])
        self.assertNotIn('Please supply', salida)

    def test_rechazo_sin_segundo_intento_ni_clave_en_el_mensaje(self):
        for consulta in (VER, QSTATUS, LOG):
            with self.subTest(consulta), self.assertRaises(ErrorInicioSesion) as error:
                self.consultar(consulta, f'password:    Invalid user name passed\n{self.PIDE}login: ')
            self.assertEqual(len(self.entradas), 1)
            self.assertNotIn('secreta', str(error.exception))

    def consultar_post(self, *respuestas, clave='secreta'):
        self.llamadas, pendientes = [], list(respuestas)

        def ejecutar(_, orden, recortar_en=None, *, paginas=0, entrada=''):
            self.llamadas.append((orden, entrada, bool(paginas)))
            if pendientes[0] is _Paginada:
                raise pendientes.pop(0)
            return pendientes.pop(0)
        sesion = Sesion(CentralSharePlex(puerto=5100, ruta_sp_ctrl='sp_ctrl', host=crear_host_sin_guardar()))
        with patch.object(Sesion, '_ejecutar', ejecutar):
            return sesion.consultar_post(Remoto('x', 'ana', clave))

    def test_post_de_otro_servidor(self):
        sql = "Last operation:\n  insert into T values ('invalid user', 1)"
        portada = '\n****\n* SharePlex\n****\n'
        self.assertEqual(self.consultar_post(f'{portada}\n{sql}\n'), sql)
        self.assertEqual(self.llamadas, [('show post on x:5100', 'show post on ana/secreta@x:5100', False)])
        self.assertEqual(self.consultar_post(f'{portada}sp_ctrl (c:5100)> {self.PIDE}login: password: \n{sql}\n', clave='a@b/c'), sql)
        self.assertEqual(self.consultar_post(_Paginada, sql), sql)
        self.assertEqual([p for *_, p in self.llamadas], [False, True])
        self.assertNotIn('secreta', self.consultar_post(f'> show post on ana/secreta@x:5100\n{sql}'))

    def test_post_con_acceso_rechazado(self):
        directo = f'Invalid user name passed\n{self.PIDE}login: '
        por_preguntas = f'{self.PIDE}login: password:    Invalid user name passed\n{self.PIDE}login: '
        for clave, salida in (('secreta', directo), ('secreta', f'{self.PIDE}login: '), ('a@b/c', por_preguntas)):
            with self.subTest(salida), self.assertRaises(ErrorInicioSesion):
                self.consultar_post(salida, clave=clave)
            self.assertEqual(len(self.llamadas), 1)

    def test_nunca_devuelve_la_clave(self):
        eco = 'sp_ctrl (c:5100)> show on ana/secreta@x:5100\n'
        self.assertNotIn('secreta', self.consultar(VER, eco + BLOQUES[REMOTO, VER]))
        with self.assertRaises(ErrorConsulta) as error:
            self.consultar(VER, eco + 'Connection refused\n')
        self.assertNotIn('secreta', str(error.exception))
        self.assertIn('Connection refused', str(error.exception))
        self.assertNotIn('secreta', repr(Remoto('x', 'ana', 'secreta')))

    def test_acceso_demasiado_largo(self):
        with self.assertRaises(ErrorConsulta):
            self.consultar(VER, '', usuario='a' * 100, clave='b' * 100 + 'c' * 60)

    def test_una_lista_por_paginas_se_repite_pasandolas(self):
        llamadas = []

        def ejecutar(_, orden, recortar_en=None, *, paginas=0, entrada=''):
            llamadas.append(paginas)
            if not paginas:
                raise _Paginada
            return ('\n*****\n* SharePlex Command Utility\n*****\n\nA\n\nPress ENTER for next page, q to return\nB\n'
                    '\x07Invalid input.\n')
        sesion = Sesion(CentralSharePlex(puerto=5100, ruta_sp_ctrl='sp_ctrl', host=crear_host_sin_guardar()))
        with patch.object(Sesion, '_ejecutar', ejecutar):
            self.assertEqual(sesion.consultar_extra(EXTRAS['parametros'][1]).split(), ['A', 'B'])
        self.assertEqual([bool(p) for p in llamadas], [False, True])

    def test_deja_de_leer_si_hay_paginas(self):
        canal = MagicMock()
        canal.recv.return_value = b'x\nPress ENTER for next page\n'
        sesion = Sesion(CentralSharePlex(puerto=5100, ruta_sp_ctrl='sp_ctrl'))
        sesion._cliente = MagicMock()
        sesion._cliente.get_transport().open_session().__enter__.return_value = canal
        with self.assertRaises(_Paginada):
            sesion._ejecutar('list param')
        self.assertEqual(canal.recv.call_count, 1)


class AccesosTests(SimpleTestCase):
    def test_se_abre_se_cierra_y_vence(self):
        sesion, otra = {}, {}
        accesos.abrir(sesion, 1, 'x', 'ana', 'secreta')
        self.assertEqual(accesos.obtener(sesion, 1, 'x').clave, 'secreta')
        self.assertNotIn('secreta', str(sesion) + repr(accesos.obtener(sesion, 1, 'x')))
        self.assertIsNone(accesos.obtener(otra, 1, 'x'))
        self.assertIsNone(accesos.obtener(sesion, 2, 'x'))
        self.assertEqual(accesos.conectados(sesion, 1), ['x'])
        accesos.cerrar(sesion, 1, 'x')
        self.assertIsNone(accesos.obtener(sesion, 1, 'x'))
        accesos.abrir(sesion, 1, 'x', 'ana', 'secreta')
        with patch.object(accesos.time, 'monotonic', return_value=accesos.time.monotonic() + accesos.SEGUNDOS_SIN_USO + 1):
            self.assertIsNone(accesos.obtener(sesion, 1, 'x'))
        self.assertEqual(accesos._abiertos, {})


class TendenciaTests(SimpleTestCase):
    def calcular(self, *valores, cada=1):
        base = timezone.now()
        return monitor.tendencia([(base + timedelta(minutes=i * cada), v) for i, v in enumerate(valores)])

    def test_casos(self):
        for valores, esperado in (((), (0, False)), ((5, 0), (0, False)), ((9, 5, 5, 5), (2, False)),
                                  ((1, 2, 3), (2, True)), ((0, 4, 4), (1, False)), ((3, 2, 1), (0, False))):
            with self.subTest(valores):
                self.assertEqual(self.calcular(*valores), esperado)

    def test_un_hueco_largo_corta_la_racha(self):
        self.assertEqual(self.calcular(5, 5, cada=60), (0, False))


class MonitorTests(TestCase):
    def setUp(self):
        self.central = CentralSharePlex.objects.create(nombre='C', host=crear_host())
        self.ordenes = []
        self.fallan = set()
        self.accesos = []
        for parche in (patch.object(Sesion, '__enter__', lambda s: s),
                       patch.object(Sesion, '__exit__', lambda s, *_: None),
                       patch.object(Sesion, '_ejecutar', lambda s, orden, *_, **__: self.responder(orden)),
                       patch.object(Sesion, 'consultar_remoto',
                                    lambda s, consulta, remoto: self.responder_destino(consulta, remoto))):
            parche.start()
            self.addCleanup(parche.stop)

    def responder(self, orden):
        self.ordenes.append(orden)
        if orden in self.fallan:
            raise ErrorConsulta('no respondió')
        if CENTRAL in self.fallan:
            return 'sp_cop is not running\n'
        return f'sp_ctrl ({CENTRAL}:5100)> {BLOQUES.get((CENTRAL, orden), "")}\nsp_ctrl ({CENTRAL}:5100)> '

    def responder_destino(self, consulta, remoto):
        self.accesos.append((consulta, remoto.servidor, remoto.usuario, remoto.clave))
        if remoto.clave != 'buena':
            raise ErrorInicioSesion('rechazado')
        if remoto.servidor in self.fallan:
            raise ErrorConsulta('sp_cop is not running')
        return BLOQUES.get((REMOTO, consulta), '')

    def leer_remoto(self, clave):
        monitor.consultar_remoto(self.central, Remoto(REMOTO, 'ana', clave), (VER, QSTATUS))

    def leer_central(self):
        for consulta in (VER, QSTATUS):
            monitor.consultar(self.central, consulta)

    def conexion(self, destino):
        return next(c for c in monitor.estado(self.central).estrella.conexiones if c.destino == destino)

    def test_cada_boton_ejecuta_solo_su_comando(self):
        for consulta in (VER, QSTATUS, LOG):
            monitor.consultar(self.central, consulta)
        self.assertEqual((self.ordenes, self.accesos), ([VER, QSTATUS, LOG], []))
        estado = monitor.estado(self.central)
        self.assertEqual((estado.estrella.central, len(estado.estrella.conexiones)), (CENTRAL, 20))
        self.assertEqual([c.pendientes for c in estado.estrella.conexiones if c.nivel == Nivel.ROJO], [7586])
        self.assertTrue(any(c.eventos for c in estado.estrella.conexiones) or estado.estrella.eventos_generales)
        self.assertEqual(MuestraCola.objects.count(), 41)
        self.central.refresh_from_db()
        self.assertIsNone(self.central.ocupada_desde)

    def test_el_orden_de_los_botones_no_importa(self):
        for consulta in (LOG, QSTATUS, VER):
            monitor.consultar(self.central, consulta)
        self.assertEqual(len(monitor.estado(self.central).estrella.conexiones), 20)

    def test_la_estrella_es_tan_vieja_como_su_comando_mas_antiguo(self):
        self.leer_central()
        lectura = LecturaServidor.objects.get()
        vieja = timezone.now() - timedelta(minutes=6)
        lectura.fechas[VER] = vieja.isoformat()
        lectura.save()
        monitor.consultar(self.central, QSTATUS)
        lectura.refresh_from_db()
        self.assertEqual(lectura.fecha_ok, vieja)
        self.assertTrue(monitor.estado(self.central).caducada)

    def test_conserva_lecturas_guardadas_antes_de_tener_fechas(self):
        self.leer_central()
        LecturaServidor.objects.update(fechas={})
        monitor.consultar(self.central, LOG)
        self.assertEqual(set(LecturaServidor.objects.get().fechas), {VER, QSTATUS, LOG})

    def test_otro_servidor_con_su_usuario(self):
        self.leer_central()
        antes = len(self.conexion(REMOTO).etapas)
        self.leer_remoto('buena')
        self.assertEqual(self.accesos, [(VER, REMOTO, 'ana', 'buena'), (QSTATUS, REMOTO, 'ana', 'buena')])
        self.assertGreater(len(self.conexion(REMOTO).etapas), antes)
        LecturaServidor.objects.filter(es_central=False).update(fecha_ok=timezone.now() - timedelta(minutes=20))
        self.assertNotEqual(self.conexion(REMOTO).nivel, Nivel.GRIS)

    def test_una_clave_mala_no_cambia_la_estrella(self):
        self.leer_central()
        nivel = self.conexion(REMOTO).nivel
        with self.assertRaises(ErrorInicioSesion):
            self.leer_remoto('mala')
        self.assertEqual(len(self.accesos), 1)
        self.assertEqual(self.conexion(REMOTO).nivel, nivel)
        self.assertFalse(LecturaServidor.objects.filter(es_central=False).exists())

    def test_otro_servidor_caido_sale_en_gris(self):
        self.leer_central()
        self.fallan = {REMOTO}
        with self.assertRaises(ErrorConsulta):
            self.leer_remoto('buena')
        self.assertEqual(self.conexion(REMOTO).nivel, Nivel.GRIS)

    def test_central_caida_conserva_la_lectura_y_caduca(self):
        self.leer_central()
        self.fallan = {CENTRAL}
        with self.assertRaises(ErrorConsulta):
            monitor.consultar(self.central, QSTATUS)
        self.assertIn('sp_cop', monitor.estado(self.central).central.error)
        LecturaServidor.objects.update(fecha_ok=timezone.now() - timedelta(minutes=6))
        estado = monitor.estado(self.central)
        self.assertEqual({c.nivel for c in estado.estrella.conexiones}, {Nivel.GRIS})

    def test_un_fallo_del_log_no_borra_las_colas(self):
        self.leer_central()
        self.fallan = {LOG}
        with self.assertRaises(ErrorConsulta):
            monitor.consultar(self.central, LOG)
        self.assertEqual(len(monitor.estado(self.central).estrella.conexiones), 20)

    def test_una_consulta_a_la_vez(self):
        CentralSharePlex.objects.update(ocupada_desde=timezone.now())
        with self.assertRaises(monitor.ConsultaEnCurso):
            monitor.consultar(self.central, QSTATUS)
        self.assertEqual(self.ordenes, [])

    def test_historial_antiguo_se_borra(self):
        vieja = MuestraCola.objects.create(central=self.central, servidor='s', tipo='Post', cola='c',
                                           pendientes=1, mensajes=1, fecha=timezone.now() - timedelta(days=8))
        monitor.consultar(self.central, QSTATUS)
        self.assertFalse(MuestraCola.objects.filter(pk=vieja.pk).exists())
        self.assertEqual(MuestraCola.objects.count(), 41)

    def test_paginas(self):
        url = reverse('shareplex_central', args=[self.central.pk])
        self.assertContains(self.client.get(url), 'Aún no hay lecturas')
        consultar = reverse('shareplex_consultar', args=[self.central.pk])
        self.assertEqual(self.client.get(consultar).status_code, 405)
        self.assertEqual(self.client.post(consultar, {'ver': 'stop post'}).status_code, 404)
        self.assertEqual(self.ordenes, [])
        self.assertContains(self.client.post(consultar, {'ver': 'procesos'}, follow=True), 'Falta pulsar «Ver colas»')
        self.assertContains(self.client.post(consultar, {'ver': 'colas'}, follow=True), 'Queues Statistics')
        self.assertEqual(self.ordenes, [VER, QSTATUS])
        self.assertEqual(self.client.get(url + 'conexion/no-existe/').status_code, 404)

    def test_limpiar_y_mostrar_eventos(self):
        self.leer_central()
        monitor.consultar(self.central, LOG)
        url = reverse('shareplex_eventos', args=[self.central.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        antes = LecturaServidor.objects.get().salida
        total = len(monitor.interpretar(self.central, self.central.lecturas.all()).eventos)
        self.assertGreater(total, 0)
        self.assertContains(self.client.post(url, {'accion': 'limpiar'}, follow=True), 'Mostrar los revisados')
        self.central.refresh_from_db()
        monitor.consultar(self.central, LOG)  # los mismos eventos no reaparecen
        self.assertEqual(monitor.interpretar(self.central, self.central.lecturas.all()).eventos, [])
        self.assertEqual(LecturaServidor.objects.get().salida, antes)
        self.client.post(url, {'accion': 'mostrar'})
        self.central.refresh_from_db()
        self.assertEqual(len(monitor.interpretar(self.central, self.central.lecturas.all()).eventos), total)

    def test_separa_los_eventos_nuevos_de_los_anteriores(self):
        def registro(*minutos):
            return '\n'.join(f'Error    2026-01-01 10:{m}:00.000000 5 9 fallo de prueba {m}' for m in minutos) + '\n'
        self.leer_central()
        url = reverse('shareplex_central', args=[self.central.pk])
        with patch.object(self, 'responder', lambda orden: respuestas.pop(0)):
            respuestas = [registro(40), registro(40), registro(51, 40), registro(51, 40)]
            monitor.consultar(self.central, LOG)
            self.assertContains(self.client.get(url), 'Desde la próxima consulta')
            monitor.consultar(self.central, LOG)
            pagina = self.client.get(url)
            self.assertContains(pagina, 'Nada nuevo')
            self.assertContains(pagina, 'Ya estaban antes')
            monitor.consultar(self.central, LOG)
            pagina = self.client.get(url)
            self.assertContains(pagina, 'Nuevos desde la consulta')
            eventos = next(t for t in pagina.context['tarjetas'] if t['clave'] == 'eventos')
            self.assertEqual([[g.ultima.minute for g in eventos[k]] for k in ('nuevos', 'anteriores')], [[51], [40]])
            self.client.post(reverse('shareplex_eventos', args=[self.central.pk]), {'accion': 'limpiar'})
            pagina = self.client.get(url)
            self.assertContains(pagina, 'Lo nuevo ya está marcado como revisado')
            self.assertContains(pagina, 'ya revisados')

    def test_consultas_complementarias(self):
        self.leer_central()
        monitor.consultar(self.central, LOG)
        antes = LecturaServidor.objects.get().salida
        url = reverse('shareplex_complemento', args=[self.central.pk])
        ordenes = []

        def responder(_, extra, nombre=''):
            ordenes.append(orden_extra(extra, nombre))
            return '' if extra.clave == 'sync' else f'<{extra.clave}>'
        with patch.object(Sesion, 'consultar_extra', responder):
            self.assertEqual(self.client.get(url).status_code, 405)
            for malo in ('stop post', 'show post', ''):
                self.assertEqual(self.client.post(url, {'extra': malo}).status_code, 404)
            for nombre in ('', 'a b', 'x\nstop post', '../x'):
                self.client.post(url, {'extra': 'ver-config', 'nombre': nombre})
            self.assertEqual(ordenes, [])
            for clave, (_, extra) in EXTRAS.items():
                pagina = self.client.post(url, {'extra': clave, 'nombre': 'mi_config'}, follow=True)
                self.assertContains(pagina, extra.sin_datos if clave == 'sync' else f'&lt;{clave}&gt;')
        self.assertEqual(len(ordenes), len(EXTRAS))
        self.assertIn('view config mi_config', ordenes)
        self.assertEqual(LecturaServidor.objects.get().salida, antes)

    def test_un_complemento_que_falla_no_toca_la_estrella(self):
        self.leer_central()
        with patch.object(Sesion, 'consultar_extra', side_effect=ErrorConsulta('no respondió')):
            url = reverse('shareplex_complemento', args=[self.central.pk])
            self.assertContains(self.client.post(url, {'extra': 'orainfo'}, follow=True), 'no respondió')
        self.assertEqual(monitor.estado(self.central).central.error, '')
        self.central.refresh_from_db()
        self.assertIsNone(self.central.ocupada_desde)

    def test_todas_las_consultas_complementarias_solo_leen(self):
        for _, extra in EXTRAS.values():
            self.assertRegex(extra.orden, r'^(show|list|view|status|lstatus|orainfo|job status)\b')

    def test_conectar_usar_y_cerrar_otro_servidor(self):
        self.leer_central()
        otro = reverse('shareplex_consultar_otro', args=[self.central.pk, REMOTO])
        bueno = {'accion': 'conectar', 'usuario': 'ana', 'clave': 'buena'}
        for datos in ({'accion': 'conectar'}, {**bueno, 'clave': 'buena\nstop post'}, {**bueno, 'usuario': 'a\x03'},
                      {'accion': 'procesos'}):
            self.client.post(otro, datos)
        self.assertEqual(self.client.post(otro, {'accion': 'stop post'}).status_code, 404)
        self.assertEqual(self.client.get(otro).status_code, 405)
        ajeno = reverse('shareplex_consultar_otro', args=[self.central.pk, 'ajeno'])
        self.assertEqual(self.client.post(ajeno, bueno).status_code, 404)
        self.assertEqual(self.accesos, [])

        self.assertNotContains(self.client.post(otro, {**bueno, 'clave': 'mala'}, follow=True), 'Cerrar sesión')
        pagina = self.client.post(otro, bueno, follow=True)
        self.assertContains(pagina, 'Cerrar sesión')
        self.assertNotContains(pagina, 'buena')
        self.assertContains(self.client.get(reverse('shareplex_central', args=[self.central.pk])), 'Sesiones abiertas')
        self.accesos.clear()
        self.assertContains(self.client.post(otro, {'accion': 'colas'}, follow=True), 'json')
        self.assertEqual(self.accesos, [(QSTATUS, REMOTO, 'ana', 'buena')])

        ficha = reverse('shareplex_conexion', args=[self.central.pk, REMOTO])
        with patch.object(Sesion, 'consultar_post', lambda s, remoto: f'<post de {remoto.servidor}>'):
            self.assertContains(self.client.post(otro, {'accion': 'post'}, follow=True), f'&lt;post de {REMOTO}&gt;')
        self.assertNotContains(self.client.get(reverse('shareplex_central', args=[self.central.pk])), '&lt;post de')
        with patch.object(Sesion, 'consultar_post', side_effect=ErrorConsulta('no respondió')):
            self.assertContains(self.client.post(otro, {'accion': 'post'}, follow=True), 'no respondió')
        self.assertContains(self.client.get(ficha), f'&lt;post de {REMOTO}&gt;')  # conserva la anterior
        self.assertFalse(LecturaServidor.objects.exclude(error='').exists())

        fila = 'Source : o.B  Queue : srv-z\nTarget Status Posted Since\n--- --- --- ---\no.B Running 7 29-Dec-26 13:35:20\n'
        with patch.object(Sesion, 'consultar_post', lambda s, remoto: fila):
            pagina = self.client.post(otro, {'accion': 'post'}, follow=True)
        self.assertContains(pagina, 'Cambios guardados')
        self.assertContains(pagina, 'srv-z</td>')

        otro_navegador = self.client_class()
        self.assertContains(otro_navegador.get(ficha), 'para consultar')
        self.assertNotContains(otro_navegador.get(ficha), 'value="post"')
        self.assertNotContains(otro_navegador.get(reverse('shareplex_conexion', args=[self.central.pk, REMOTO])), 'Cerrar sesión')
        self.assertNotContains(self.client.post(otro, {'accion': 'cerrar'}, follow=True), 'Conectado a')
        self.accesos.clear()
        self.client.post(otro, {'accion': 'colas'})
        self.assertEqual(self.accesos, [])
        self.assertFalse(LecturaServidor.objects.filter(salida__contains='buena').exists())
        self.assertNotIn('buena', str(dict(self.client.session)))

    def test_estancada(self):
        texto = SHOW + fila('Export', 'x', 'destino', 'Running', 1) + 'sp_ctrl (centro:5100)> qstatus\n'
        for pendientes, nivel in ((500, Nivel.ROJO), (50, Nivel.AMARILLO)):
            with self.subTest(pendientes):
                LecturaServidor.objects.all().delete()
                MuestraCola.objects.all().delete()
                ahora = timezone.now()
                LecturaServidor.objects.create(
                    central=self.central, servidor='centro', es_central=True, fecha_ok=ahora, fecha_intento=ahora,
                    salida=texto + cola('x', 'Export', pendientes, 0))
                MuestraCola.objects.bulk_create(
                    MuestraCola(central=self.central, servidor='centro', tipo='Export', cola='x', mensajes=0,
                                pendientes=pendientes, fecha=ahora - timedelta(minutes=m)) for m in (12, 6, 0))
                self.assertEqual(monitor.estado(self.central).estrella.conexiones[0].nivel, nivel)
