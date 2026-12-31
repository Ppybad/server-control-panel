from datetime import datetime
from unittest.mock import patch

from django.test import SimpleTestCase

from shareplex.informes import leer_informe

CABECERA = ('Process          State                             PID     Running   Since     \n'
            '---------------  ------------------------------  --------  --------------------\n')
NORMAL = 'Post             Running                            24897  29-Dec-26 13:35:20  \n'
PARADO = 'Export           Stopped - due to error                                         \n'
LSTATUS = ('Detailed Status for centro\n' + CABECERA + NORMAL + '  Data/Host:   o.B-o.B   \n  Queue Name:  srv-a   \n'
           + PARADO + '  Data/Host:   srv-b   \n  Queue Name:  xp_b   \n  Number of failures: 3\n'
           'Queues:\n Type    # Msgs   Size (Mb)  Age (mn) Oldest Msg Time    Newest Msg Time   \n'
           '------- --------- ---------- -------- ------------------ ------------------\n'
           'Post         9613         12       22 30-Dec-26 10:23:37 30-Dec-26 10:46:22\n'
           '  Queue Name:       srv-a\n  DataSrc-DataDst:  o.B-o.B\n\nSystem is used as a source machine\n')
SYNC = ('Out Of Sync status for centro\n\nCount   Details\n-----   -------\n'
        '    5   Table "ESQ"."UNA" out of sync for queue srv-a since 19-Oct-21 08:40:21\n'
        '  196   Table "ESQ"."OTRA" out of sync for queue srv-b since 29-Dec-26 13:27:28\n')

CONFIGS = '''File   Name                                         State       Datasource     
--------------------------------------------------  ----------  ---------------
vieja.conf                                          Inactive    o.B            
Last Modified At: 17-Oct-23 13:17    Size: 15

nueva.conf                                          Inactive    Unknown        
Last Modified At: 20-Dec-26 08:00    Size: 7  

en_uso.conf                                         Active      o.B            
Last Modified At: 02-Dec-26 14:54    Size: 280760  Internal Name: .conf.98     
'''
CONTENIDO = 'Datasource:o.B\n\nesq.UNA    esq.UNA   c:Q1*srv-b@o.B+c:Q2*srv-a@o.B\nESQ.DOS    OTRO.DOS  c:Q3*srv-c@o.Z\n'
_CABECERA_PARAMETROS = '''
Parameter  Name                 Actual Value                           Units   Set At         
------------------------------  ------------------------------------  -------  ---------------
'''
PARAMETROS = f'''Analyze parameters:
{_CABECERA_PARAMETROS}SP_A                            20000                                 message  Live           

Export parameters:
{_CABECERA_PARAMETROS}SP_B                            5                                              Restart Process
   Default   Value:     9
SP_C                                                                           Live           
'''
TRABAJOS = '''Job ID    : 7
PID       : 31
Host      : centro
Started   : 20-Dec-2026 08:43:14
Job Type  : Compare
Status    : Processing - 0 objects completed

ID     Tablename                                 Status         Time         Total Rows %Comp Total Time  
------ ----------------------------------------- -------------- ------------ ---------- ----- ------------
1      "ESQ"."UNA"                               Fetching...    11:58:54           1631       12:10:59

Job ID    : 9
PID       : 19
Host      : centro
Started   : 24-Dec-2026 07:58:56
Job Type  : Compare
Status    : Done - 19 objects completed
'''


def textos(cuadro):
    return [[c.texto for c in fila] for fila in cuadro.filas]


class InformesTests(SimpleTestCase):
    def test_sync_con_lo_mas_reciente_primero(self):
        informe = leer_informe('sync', SYNC)
        self.assertEqual(textos(informe.cuadros[0]), [
            ['ESQ.OTRA', 'srv-b', '196', '29/12/2026 13:27'], ['ESQ.UNA', 'srv-a', '5', '19/10/2021 08:40']])
        self.assertEqual((informe.cuenta, informe.problemas), (2, 0))

    def test_status(self):
        informe = leer_informe('status', 'Brief Status for centro\n' + CABECERA + NORMAL + PARADO
                               + '\nThere is 1 active configuration file\n')
        self.assertEqual(textos(informe.cuadros[0]), [
            ['Export', 'Stopped - due to error', '—', ''], ['Post', 'Running', '29/12/2026 13:35', '24897']])
        self.assertEqual((informe.problemas, informe.notas), (1, ['Hay 1 configuración activa.']))

    def test_lstatus(self):
        procesos, colas = leer_informe('lstatus', LSTATUS).cuadros
        self.assertEqual(textos(procesos)[0][:5], ['Export', 'Stopped - due to error', 'srv-b', 'xp_b', '3'])
        self.assertEqual(textos(colas), [['srv-a', 'Post', '9,613', '12', '22', '30/12/2026 10:46']])

    def test_config(self):
        texto = 'File Name  :a.conf\nActivated  :02-Dec-26 14:54:31\n\nTotal Objects Not Replicating :{}\n\nView config summary in /x\n'
        self.assertEqual(textos(leer_informe('config-activa', texto.format(0)).cuadros[0]), [
            ['Archivo', 'a.conf'], ['Activada', '02/12/2026 14:54'], ['Tablas sin replicar', '0']])
        self.assertEqual([leer_informe('config-activa', texto.format(n)).problemas for n in (0, 4)], [0, 1])

    def test_configuraciones(self):
        informe = leer_informe('configs', CONFIGS)
        self.assertEqual(textos(informe.cuadros[0]), [
            ['en_uso.conf', 'Activa', 'o.B', '02/12/2026 14:54', '280,760'],
            ['nueva.conf', 'Inactiva', '—', '20/12/2026 08:00', '7'], ['vieja.conf', 'Inactiva', 'o.B', '17/10/2023 13:17', '15']])

    def test_contenido_de_una_configuracion(self):
        informe = leer_informe('ver-config', CONTENIDO)
        self.assertEqual(textos(informe.cuadros[0]), [
            ['ESQ.UNA', 'Igual', '2', 'srv-a, srv-b'], ['ESQ.DOS', 'OTRO.DOS', '1', 'srv-c']])
        self.assertIn('2 tablas de o.B hacia 3 servidores', informe.notas[0])

    def test_parametros_cambiados_primero(self):
        filas = textos(leer_informe('parametros', PARAMETROS).cuadros[0])
        self.assertEqual([f[:4] for f in filas], [
            ['SP_B', '5', '9', 'Export'], ['SP_A', '20000 message', 'Sin cambios', 'Analyze'],
            ['SP_C', '(vacío)', 'Sin cambios', 'Export']])

    def test_trabajos(self):
        with patch('shareplex.informes.datetime') as reloj:
            reloj.now.return_value = datetime(2026, 12, 30, 12)
            informe = leer_informe('trabajos', TRABAJOS)
        self.assertEqual([(f[0].texto, f[2].nivel.name) for f in informe.cuadros[0].filas], [('9', 'VERDE'), ('7', 'AMARILLO')])
        self.assertEqual(textos(informe.cuadros[1]), [['ESQ.UNA', 'Fetching...', '1,631', '—', '12:10:59']])
        self.assertEqual((informe.problemas, informe.notas), (1, ['El trabajo 7 empezó hace 10 días y no ha terminado.']))

    def test_oracle_sin_datos(self):
        self.assertIn('no tiene información', leer_informe('orainfo', '   Oracle information is not available').notas[0])

    def test_ante_la_duda_no_hay_cuadro(self):
        for clave, texto in (('sync', ''), ('sync', SYNC + 'otra cosa\n'), ('status', 'x'), ('config-activa', 'x'),
                             ('lstatus', LSTATUS.replace('  Data/Host:   srv-b', '  Nuevo dato:  srv-b')),
                             ('orainfo', 'cualquier texto'), ('configs', CONFIGS + 'suelto  Active  o.B\n'),
                             ('ver-config', CONTENIDO + 'a.b  a.b  sin_ruta\n'), ('parametros', PARAMETROS + 'otra cosa\n'),
                             ('trabajos', 'x')):
            with self.subTest(clave):
                self.assertIsNone(leer_informe(clave, texto))
