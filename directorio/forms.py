from django import forms


class HoneypotMixin(forms.Form):
    """Campo trampa contra spam para los formularios públicos sin login
    (contacto, registro de profesional, reserva de turno). No hace falta
    reCAPTCHA para un sitio de este tamaño: alcanza con un campo que ningún
    humano completa (está oculto por CSS, no por HTML, para que los bots que
    solo evitan los `type="hidden"` igual caigan) pero que un script que
    llena todos los inputs sí rellena. Si llega con algo, se descarta como
    spam. El nombre del campo (`sitio_web`) y su id (`id_sitio_web`) están
    hardcodeados en el CSS (`.hp-trampa`) -- si se renombra acá, actualizar
    también static/css/base.css."""
    sitio_web = forms.CharField(
        label='Sitio web', required=False,
        widget=forms.TextInput(attrs={'class': 'hp-trampa', 'tabindex': '-1', 'autocomplete': 'off'}),
    )

    def clean_sitio_web(self):
        valor = self.cleaned_data.get('sitio_web')
        if valor:
            raise forms.ValidationError('No se pudo procesar el formulario.')
        return valor


class ContactoForm(HoneypotMixin, forms.Form):
    nombre = forms.CharField(label='Nombre', max_length=150)
    email = forms.EmailField(label='Email')
    mensaje = forms.CharField(label='Mensaje', widget=forms.Textarea(attrs={'rows': 5}))


class ResenaForm(HoneypotMixin, forms.Form):
    """Opinión que deja un paciente desde el perfil público. Queda pendiente hasta que el profesional la apruebe."""
    autor = forms.CharField(label='Tu nombre', max_length=60, help_text='Alcanza con tu nombre de pila o una inicial.')
    puntaje = forms.TypedChoiceField(
        label='Puntaje', coerce=int, choices=[(5, '5 – Excelente'), (4, '4 – Muy bueno'), (3, '3 – Bueno'), (2, '2 – Regular'), (1, '1 – Malo')],
    )
    texto = forms.CharField(
        label='Tu opinión', max_length=800, widget=forms.Textarea(attrs={'rows': 4}),
        help_text='No cuentes datos de tu consulta ni de tu salud. Hasta 800 caracteres.',
    )

    def clean_autor(self):
        return ' '.join(self.cleaned_data['autor'].split())

    def clean_texto(self):
        texto = self.cleaned_data['texto'].strip()
        if len(texto) < 10:
            raise forms.ValidationError('Contanos un poco más (mínimo 10 caracteres).')
        return texto
