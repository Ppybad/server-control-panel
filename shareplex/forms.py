from django import forms

from servidores.models import Host

from .models import CentralSharePlex


class CentralForm(forms.ModelForm):
    class Meta:
        model = CentralSharePlex
        fields = ['nombre', 'host', 'puerto', 'ruta_sp_ctrl', 'vardir', 'notas']
        labels = {
            'nombre': 'Nombre',
            'host': 'Host (conexión SSH)',
            'puerto': 'Puerto de SharePlex',
            'ruta_sp_ctrl': 'Ruta de sp_ctrl',
            'vardir': 'Directorio de datos (Opcional)',
            'notas': 'Notas (Opcional)',
        }
        help_texts = {
            'host': 'Usa el usuario y la contraseña que ya tiene ese host.',
            'ruta_sp_ctrl': 'En el servidor: which sp_ctrl',
            'vardir': 'Valor de SP_SYS_VARDIR. En el servidor: env | grep SP_',
        }
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Central'}),
            'host': forms.Select(attrs={'class': 'form-select'}),
            'puerto': forms.NumberInput(attrs={'class': 'form-control'}),
            'ruta_sp_ctrl': forms.TextInput(attrs={'class': 'form-control'}),
            'vardir': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '/ruta/vardir'}),
            'notas': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['host'].queryset = Host.objects.filter(tipo_conexion='ssh').order_by('nombre')
        self.fields['host'].empty_label = 'Selecciona un host SSH'


class AccesoForm(forms.Form):
    """Usuario de SharePlex del otro servidor. Se usa una vez y no se guarda."""

    usuario = forms.CharField(max_length=100, widget=forms.TextInput(
        attrs={'class': 'form-control', 'autocomplete': 'off'}))
    clave = forms.CharField(label='Contraseña', max_length=100, strip=False, widget=forms.PasswordInput(
        attrs={'class': 'form-control', 'autocomplete': 'new-password'}))

    def clean(self):
        datos = super().clean()
        # Un salto de línea o un control sería otra orden para sp_ctrl
        if not all(valor.isprintable() for valor in datos.values()):
            raise forms.ValidationError('El usuario o la contraseña tienen caracteres no válidos.')
        return datos
