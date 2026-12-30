from pathlib import Path

from django.test import SimpleTestCase

from shareplex.conexiones import Nivel, armar_estrella, nivel_proceso
from shareplex.lector import Proceso, leer

# Salida real de una estrella de 20 destinos, con los nombres cambiados
SALIDA = (Path(__file__).parent / 'datos' / 'salida_estrella.txt').read_text(encoding='utf-8')

SHOW = '''sp_ctrl (centro:5100)> show

Process    Source                               Target                 State                   PID
---------- ------------------------------------ ---------------------- -------------------- ------
'''


def fila(tipo, origen, destino, estado, pid=''):
    return f'{tipo:<10} {origen:<36} {destino:<22} {estado:<20} {pid:>6}\n'


def cola(nombre, tipo, pendientes, edad):
    return (f'  Name:  {nombre} ({tipo} queue)\n'
            f'    Number of messages:       9000 (Age        60 min; Size         18 mb)\n'
            f'    Backlog (messages):      {pendientes} (Age        {edad} min)\n\n')


class SalidaRealTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lectura = leer(SALIDA)
        cls.estrella = armar_estrella(cls.lectura)

    def test_lee_todo(self):
        self.assertEqual(len(self.lectura.procesos), 67)
        self.assertEqual(len(self.lectura.colas), 44)
        self.assertEqual(len(self.lectura.eventos), 15)
        self.assertEqual(self.lectura.colas_incompletas, [])
        self.assertEqual(len(self.lectura.no_reconocidas), 2)  # los dos títulos escritos a mano

    def test_arma_la_estrella_completa(self):
        self.assertEqual(self.estrella.central, 'centr1')
        self.assertEqual(len(self.estrella.conexiones), 20)
        for c in self.estrella.conexiones:
            self.assertNotIn(Nivel.GRIS, [e.nivel for e in c.etapas], c.destino)

    def test_solo_la_cola_atrasada_sale_en_rojo(self):
        rojas = [c for c in self.estrella.conexiones if c.nivel != Nivel.VERDE]
        self.assertEqual(len(rojas), 1)
        self.assertEqual((rojas[0].nivel, rojas[0].pendientes, rojas[0].errores), (Nivel.ROJO, 7586, 4))
        self.assertEqual(len(rojas[0].eventos), 13)
        self.assertEqual(len(self.estrella.eventos_generales), 2)

    def test_une_las_dos_puntas(self):
        completas = [c for c in self.estrella.conexiones if len(c.etapas) == 6]
        self.assertEqual(len(completas), 1)


class CasosTests(SimpleTestCase):
    def test_on_atribuye_la_salida_al_servidor_remoto(self):
        lectura = leer('sp_ctrl (centro:5100)> qstatus on destino:5100\n'
                       'Queues Statistics for centro\n' + cola('x', 'Export', 0, 0))
        self.assertEqual(lectura.colas[0].servidor, 'destino')

    def test_proceso_detenido_sin_pid(self):
        for estado in ('Stopped by user', 'Stopped due to error', 'Stopped - due to error'):
            with self.subTest(estado):
                proceso = leer(SHOW + fila('Export', 'x', 'destino', estado)).procesos[0]
                self.assertEqual((proceso.estado, proceso.pid), (estado, None))

    def test_nivel_de_cada_estado(self):
        casos = {'Running': Nivel.VERDE, 'Idle': Nivel.VERDE, 'Stopping': Nivel.AMARILLO,
                 'Stopped by user': Nivel.AMARILLO, 'Stopped due to error': Nivel.ROJO}
        for estado, nivel in casos.items():
            with self.subTest(estado):
                self.assertEqual(nivel_proceso(Proceso('s', 'Post', '', '', estado, None)), nivel)

    def test_nivel_segun_minutos_pendientes(self):
        for edad, nivel in ((4, Nivel.VERDE), (5, Nivel.AMARILLO), (10, Nivel.ROJO)):
            with self.subTest(edad):
                texto = (SHOW + fila('Export', 'x', 'destino', 'Running', 1)
                         + 'sp_ctrl (centro:5100)> qstatus\n' + cola('x', 'Export', 50, edad))
                self.assertEqual(armar_estrella(leer(texto)).conexiones[0].nivel, nivel)

    def test_salida_cortada_no_sale_en_verde(self):
        texto = (SHOW + fila('Export', 'x', 'destino', 'Running', 1)
                 + 'sp_ctrl (centro:5100)> qstatus\n' + cola('x', 'Export', 0, 0).split('    Backlog')[0])
        lectura = leer(texto)
        self.assertEqual(len(lectura.colas_incompletas), 1)
        self.assertEqual(armar_estrella(lectura).conexiones[0].nivel, Nivel.GRIS)

    def test_nombre_que_invade_otra_columna_se_avisa(self):
        lectura = leer(SHOW + fila('Export', 'x' * 40, 'destino', 'Running', 1))
        self.assertEqual((lectura.procesos, len(lectura.no_reconocidas)), ([], 1))

    def test_texto_ajeno(self):
        lectura = leer('hola\n')
        self.assertTrue(lectura.vacia)
        self.assertIsNone(armar_estrella(lectura))
