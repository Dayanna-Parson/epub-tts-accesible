# ANCLAJE_INICIO: DESPLEGABLE_ACCESIBLE
"""
desplegable_accesible.py
────────────────────────
Desplegable de solo lectura accesible en Windows y en macOS.

  · Windows: crear_desplegable() devuelve el wx.ComboBox de siempre
    (CB_READONLY). NVDA lo lee como hasta ahora; aquí no cambia nada.
  · macOS: wx.ComboBox es un NSComboBox, que VoiceOver trata como un campo
    de texto con una lista aparte y resulta incómodo de usar. Para elegir
    entre opciones fijas, lo propio del Mac es el botón emergente
    (NSPopUpButton), que es lo que da wx.Choice: VoiceOver lo anuncia como
    «botón emergente», se abre con VO+Espacio y se elige con las flechas.

DesplegableMac añade a wx.Choice lo que la aplicación usa de wx.ComboBox:
GetValue() y SetValue() (el texto de la opción elegida), y traduce
EVT_COMBOBOX a EVT_CHOICE en Bind/Unbind, así que el código que crea y
escucha el desplegable no necesita saber en qué sistema está.
"""

import sys

import wx


def crear_desplegable(padre, choices=None, style=0, **kwargs):
    """
    Crea un desplegable de solo lectura. En Windows y Linux es un
    wx.ComboBox; en macOS, DesplegableMac. Usar en lugar de
    wx.ComboBox(..., style=wx.CB_READONLY).
    """
    opciones = list(choices or [])
    if sys.platform == "darwin":
        return DesplegableMac(padre, choices=opciones, **kwargs)
    return wx.ComboBox(padre, choices=opciones, style=style | wx.CB_READONLY, **kwargs)


class DesplegableMac(wx.Choice):
    def __init__(self, padre, choices=None, **kwargs):
        kwargs.pop("value", None)
        super().__init__(padre, choices=list(choices or []), **kwargs)

    def GetValue(self):
        return self.GetStringSelection()

    def SetValue(self, texto):
        indice = self.FindString(texto)
        if indice != wx.NOT_FOUND:
            self.SetSelection(indice)

    def Bind(self, evento, *args, **kwargs):
        if evento == wx.EVT_COMBOBOX:
            evento = wx.EVT_CHOICE
        return super().Bind(evento, *args, **kwargs)

    def Unbind(self, evento, *args, **kwargs):
        if evento == wx.EVT_COMBOBOX:
            evento = wx.EVT_CHOICE
        return super().Unbind(evento, *args, **kwargs)
# ANCLAJE_FIN: DESPLEGABLE_ACCESIBLE
