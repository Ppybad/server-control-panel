from datetime import datetime, timedelta

from django.test import SimpleTestCase

from shareplex.conexiones import Nivel, nivel_proceso
from shareplex.lector import Cola, Evento, Proceso
from shareplex.resumen import agrupar_eventos, filas_colas, filas_procesos

POST = '(posting from o.BASE, queue srv01, to o.BASE)'


def evento(minuto, nivel, texto):
    return Evento('centro', nivel, datetime(2026, 1, 1, 10) + timedelta(minutes=minuto), 1, texto)


class ResumenTests(SimpleTestCase):
    def test_agrupa_repetidos_y_pone_los_errores_primero(self):
        grupos = agrupar_eventos([
            evento(9, 'Info', f'Poster launched, pid = 7  {POST}'),
            evento(5, 'Error', f'Poster killed due to SIGSEGV, pid = 1  {POST}'),
            evento(2, 'Error', f'Poster killed due to SIGSEGV, pid = 2  {POST}'),
            evento(1, 'Error', f's:3 Table "ESQ"."CITA" out of sync for queue srv01 at source rowid AAA/B: x  {POST}'),
        ], 'centro')
        self.assertEqual([(g.nivel, g.veces, g.destino) for g in grupos],
                         [('Error', 2, 'srv01'), ('Error', 1, 'srv01'), ('Info', 1, 'srv01')])
        self.assertEqual((grupos[0].primera.minute, grupos[0].ultima.minute), (2, 5))
        self.assertEqual(grupos[1].titulo, 'Tabla desincronizada: ESQ.CITA')
        self.assertNotIn('posting from', grupos[0].texto)

    def test_un_proceso_caido_es_un_problema_y_sale_primero(self):
        caido, sano = (Proceso('c', 'Post', 'o', 'd', e, None) for e in ('Stopped - core dumped', 'Running'))
        self.assertEqual(nivel_proceso(caido), Nivel.ROJO)
        self.assertEqual(filas_procesos([sano, caido])[0].dato, caido)

    def test_ordena_por_servidor_y_recorrido_y_explica(self):
        procesos = [Proceso('c', 'Post', 'o.B-srv01', 'o.B', 'Running', 1), Proceso('c', 'Import', 'srv02', 'c', 'Running', 1),
                    Proceso('c', 'Export', 'Cola uno', 'srv01', 'Running', 1), Proceso('c', 'Capture', 'o.B', '', 'Running', 1)]
        self.assertEqual([(f.servidor, f.dato.tipo) for f in filas_procesos(procesos)],
                         [('', 'Capture'), ('srv01', 'Export'), ('srv01', 'Post'), ('srv02', 'Import')])
        cola = filas_colas([Cola('c', 'Cola uno', 'Export', '', pendientes=0, mensajes=0)], procesos)[0]
        self.assertEqual((cola.servidor, cola.explicacion), ('srv01', 'Cambios por enviar a srv01'))
