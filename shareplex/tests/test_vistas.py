from django.test import TestCase
from django.urls import reverse

from servidores.models import Host
from shareplex.consulta import CONSULTAS
from shareplex.extras import EXTRAS, VER_CONFIG
from shareplex.models import CentralSharePlex


class DocumentacionTests(TestCase):
    def test_documenta_todos_los_comandos_que_ejecuta_el_panel(self):
        pagina = self.client.get(reverse('documentacion'))
        extras = [e.orden for _, e in EXTRAS.values() if e != VER_CONFIG]
        for comando in (*CONSULTAS, *extras):
            self.assertContains(pagina, f'<code>{comando}</code>')


def crear_host_sin_guardar(**datos):
    return Host(**{
        'nombre': 'Centro', 'ip_host': '192.0.2.1', 'sistema_operativo': 'linux', 'tipo_conexion': 'ssh',
        'usuario': 'usuario', 'password': 'clave-de-prueba', **datos})


def crear_host(**datos):
    host = crear_host_sin_guardar(**datos)
    host.save()
    return host


class CentralTests(TestCase):
    def setUp(self):
        self.host = crear_host()
        self.datos = {'nombre': 'Central', 'host': self.host.pk, 'puerto': 5100, 'ruta_sp_ctrl': 'sp_ctrl'}

    def test_registrar_editar_y_eliminar(self):
        self.client.post(reverse('shareplex_inicio'), self.datos)
        central = CentralSharePlex.objects.get()
        self.client.post(reverse('shareplex_editar', args=[central.pk]), {**self.datos, 'puerto': 5200})
        central.refresh_from_db()
        self.assertEqual(central.puerto, 5200)
        url = reverse('shareplex_eliminar', args=[central.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url)
        self.assertFalse(CentralSharePlex.objects.exists())
        self.assertTrue(Host.objects.exists())

    def test_rechaza_valores_peligrosos(self):
        winrm = crear_host(tipo_conexion='winrm')
        for campo, valor in (('ruta_sp_ctrl', 'sp_ctrl; reboot'), ('ruta_sp_ctrl', '/bin/bash'),
                             ('vardir', '/tmp/$(id)'), ('vardir', 'relativa'), ('puerto', 70000), ('host', winrm.pk)):
            with self.subTest(campo=campo, valor=valor):
                respuesta = self.client.post(reverse('shareplex_inicio'), {**self.datos, campo: valor})
                self.assertIn(campo, respuesta.context['form'].errors)
        self.assertFalse(CentralSharePlex.objects.exists())


class PasswordHostTests(TestCase):
    def setUp(self):
        self.host = crear_host()
        self.datos = {'nombre': 'Centro', 'ip_host': '192.0.2.1', 'sistema_operativo': 'linux',
                      'tipo_conexion': 'ssh', 'usuario': 'usuario'}

    def test_no_aparece_en_la_pagina(self):
        self.assertNotContains(self.client.get(reverse('navegacion')), 'clave-de-prueba')

    def test_vacia_conserva_y_nueva_reemplaza(self):
        for enviada, esperada in (('', 'clave-de-prueba'), ('otra-clave', 'otra-clave')):
            self.client.post(reverse('editar_host', args=[self.host.pk]), {**self.datos, 'password': enviada})
            self.host.refresh_from_db()
            self.assertEqual(self.host.password, esperada)

    def test_host_nuevo_sin_password_se_rechaza(self):
        self.client.post(reverse('navegacion'), {**self.datos, 'nombre': 'Otro', 'submit_host': ''})
        self.assertEqual(Host.objects.count(), 1)
