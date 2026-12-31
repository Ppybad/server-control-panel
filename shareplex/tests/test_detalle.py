from datetime import datetime

from django.test import SimpleTestCase

from shareplex.conexiones import Nivel
from shareplex.detalle import leer_avisos, leer_tabla

CABECERA = '''                           Operations
Target     Status              Posted Since              Total      Backlog
---------- --------------- ---------- ------------------ ---------- ----------
'''


def bloque(cola, fila, operacion='INTERNAL OPERATION'):
    return (f'Host   : centro\nSource : o.BASE     Queue : {cola}\n\n{CABECERA}{fila}\n\n'
            f'   Last operation posted:\n        Redo log: 41           Log offset: 7   \n        {operacion}\n\n'
            '   Last transaction posted:\n        Redo log: 41       Log offset: 9\n'
            '        SCN: 99      Source time: 12/30/26 01:01:03\n')


NORMAL = 'o.BASE     Running               2275 29-Dec-26 13:35:20          4          3'


class DetalleTests(SimpleTestCase):
    def test_post(self):
        tabla = leer_tabla(
            bloque('srv-a', NORMAL.replace('          3', '          0'),
                   'INSERT in "ESQ"."KARDEX" at 12/30/26 01:01:03')
            + bloque('srv-b', NORMAL)
            + bloque('srv-c', 'o.BASE     Stopped - due to error   12 29-Dec-26 13:35:20          0          0',
                     'UPDATE of "ESQ"."CITA" at 12/30/26 10:11:57'))
        self.assertEqual([(f.nombre, f.nivel, f.pendientes, f.ultimo) for f in tabla.filas], [
            ('srv-c', Nivel.ROJO, 0, 'Actualizó ESQ.CITA'),
            ('srv-b', Nivel.VERDE, 3, 'Operación interna'),
            ('srv-a', Nivel.VERDE, 0, 'Insertó en ESQ.KARDEX')])
        self.assertEqual(tabla.filas[2].ultima_fecha, datetime(2026, 12, 30, 1, 1, 3))
        self.assertEqual((tabla.problemas, tabla.con_pendientes, tabla.con_ultimo), (1, True, True))

    def test_capture_e_import(self):
        capture = leer_tabla('Host: centro     System time: 30-Dec-26 10:13:48\n\n      Operations\n'
                             'Source     Status            Captured Since\n---------- --------------- ---------- ---------\n'
                             'o.BASE     Running             285633 29-Dec-26 13:35:20\n')
        self.assertEqual((capture.contador, capture.filas[0].contador, capture.con_pendientes),
                         ('Cambios detectados', 285633, False))
        entrada = leer_tabla('Host: centro\n              KBytes\nSource     Status     Imported      Since\n'
                             '---------- ---------  ----------  ---------\n'
                             'srv-a      Running           428  29-Dec-26 13:35:21\n')
        self.assertEqual((entrada.contador, entrada.filas[0].nombre), ('Recibido (KB)', 'srv-a'))

    def test_ante_la_duda_no_hay_tabla(self):
        for texto in ('', 'Respuesta de otra forma', CABECERA, bloque('a', NORMAL) + bloque('b', 'o.BASE   algo raro'),
                      bloque('a', NORMAL).replace('Backlog', 'Otra'), bloque('a', NORMAL.replace('Dec', 'Dic'))):
            with self.subTest(texto[:30]):
                self.assertIsNone(leer_tabla(texto))
        self.assertIsNone(leer_avisos('sin guiones'))
        self.assertIsNone(leer_avisos('Level  Details\n-----  ------\nInfo   uno\notra cosa'))

    def test_avisos_con_lo_grave_primero(self):
        avisos = leer_avisos('Status Database for centro\n\nLevel     Details\n-------   -------\n'
                             'Info      Capture now replicating\n'
                             'Error     Table "ESQ"."CITA" out of sync for queue srv since 19-Oct-21 08:40:21\n')
        self.assertEqual([(a.nivel, a.titulo) for a in avisos],
                         [('Error', 'Tabla desincronizada: ESQ.CITA'), ('Info', '')])
