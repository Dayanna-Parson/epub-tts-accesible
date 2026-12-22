# ANCLAJE_INICIO: LISTA_ACCESIBLE
"""
lista_accesible.py
──────────────────
Listas de varias columnas con casillas, accesibles en Windows y en macOS.

  · Windows: crear_lista_casillas() crea la clase de siempre (un wx.ListCtrl
    en modo informe con EnableCheckBoxes). NVDA la lee como hasta ahora.
  · macOS: wx.ListCtrl no es nativo (wxWidgets lo dibuja por su cuenta) y
    VoiceOver no puede leerlo. crear_lista_casillas() devuelve
    ListaCasillasMac, construida sobre wx.dataview.DataViewListCtrl, que en
    macOS es la tabla nativa de Cocoa (NSTableView, la misma del Finder y de
    Mail): VoiceOver lee la fila entera, VO+Flecha derecha recorre las
    columnas anunciando su título, y la primera columna es una casilla de
    verdad que anuncia «marcada» o «no marcada».

ListaCasillasMac imita la parte de la API de wx.ListCtrl que usan las listas
de voces, contando las columnas sin la casilla (la columna 0 es la primera
de texto, igual que en Windows):

    InsertColumn, InsertItem, SetItem, GetItemText, GetItemCount,
    DeleteAllItems, GetFirstSelected, CheckItem, IsItemChecked, IsChecked,
    ToggleItem, Freeze/Thaw y SetHelpText (heredados)

y los eventos EVT_LIST_ITEM_CHECKED, EVT_LIST_ITEM_UNCHECKED,
EVT_LIST_ITEM_SELECTED, EVT_LIST_ITEM_ACTIVATED y EVT_LIST_KEY_DOWN.
Como en Windows, CheckItem() también envía CHECKED/UNCHECKED cuando cambia
el estado. Intro o Espacio sobre una fila marcan o desmarcan su casilla, y
las flechas arriba y abajo hacen sonar el efecto de navegación.
"""

import logging
import sys

import wx
import wx.dataview as dv

logger = logging.getLogger(__name__)


def crear_lista_casillas(padre, clase_windows):
    """
    Crea una lista con casillas. En Windows y Linux, clase_windows(padre)
    (la lista de siempre); en macOS, ListaCasillasMac.
    """
    if sys.platform == "darwin":
        return ListaCasillasMac(padre)
    return clase_windows(padre)


class _EventoLista:
    """Evento con la interfaz de wx.ListEvent que usa la aplicación."""

    def __init__(self, lista, indice, evento_tecla=None):
        self._lista = lista
        self._indice = indice
        self._tecla = evento_tecla
        self.saltado = False

    def GetIndex(self):
        return self._indice

    def GetEventObject(self):
        return self._lista

    def GetKeyCode(self):
        return self._tecla.GetKeyCode() if self._tecla is not None else 0

    def Skip(self, saltar=True):
        self.saltado = saltar


class ListaCasillasMac(dv.DataViewListCtrl):
    def __init__(self, padre):
        super().__init__(padre, style=dv.DV_SINGLE | dv.DV_ROW_LINES | dv.DV_VERT_RULES)
        from app.motor.gestor_idioma import traducir as _
        super().AppendToggleColumn(_("Marcada"), mode=dv.DATAVIEW_CELL_ACTIVATABLE, width=80)
        self._ignorar_cambio = False
        self._manejadores = {
            "marcada": [], "desmarcada": [], "seleccionada": [],
            "activada": [], "tecla": [],
        }
        super().Bind(dv.EVT_DATAVIEW_ITEM_VALUE_CHANGED, self._al_cambiar_valor_nativo)
        super().Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._al_seleccionar_nativo)
        super().Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, self._al_activar_nativo)
        super().Bind(wx.EVT_CHAR_HOOK, self._al_tecla_nativa)

    # ── Eventos al estilo wx.ListCtrl ─────────────────────────────────────────

    def _clave_evento(self, evento):
        tabla = (
            (wx.EVT_LIST_ITEM_CHECKED, "marcada"),
            (wx.EVT_LIST_ITEM_UNCHECKED, "desmarcada"),
            (wx.EVT_LIST_ITEM_SELECTED, "seleccionada"),
            (wx.EVT_LIST_ITEM_ACTIVATED, "activada"),
            (wx.EVT_LIST_KEY_DOWN, "tecla"),
        )
        for tipo, clave in tabla:
            if evento == tipo:
                return clave
        return None

    def Bind(self, evento, manejador, *args, **kwargs):
        clave = self._clave_evento(evento)
        if clave is not None:
            self._manejadores[clave].append(manejador)
            return
        super().Bind(evento, manejador, *args, **kwargs)

    def Unbind(self, evento, *args, **kwargs):
        clave = self._clave_evento(evento)
        if clave is not None:
            manejador = kwargs.get("handler", args[3] if len(args) > 3 else None)
            lista = self._manejadores[clave]
            if manejador is None:
                lista.clear()
            elif manejador in lista:
                lista.remove(manejador)
            return True
        return super().Unbind(evento, *args, **kwargs)

    def _avisar(self, clave, indice, evento_tecla=None):
        aviso = _EventoLista(self, indice, evento_tecla)
        for manejador in list(self._manejadores[clave]):
            manejador(aviso)
        return aviso

    def _al_cambiar_valor_nativo(self, evento):
        if self._ignorar_cambio:
            return
        if evento.GetColumn() != 0:
            return
        fila = self.ItemToRow(evento.GetItem())
        if fila == wx.NOT_FOUND:
            return
        self._anunciar_estado(fila)
        self._avisar("marcada" if self.IsItemChecked(fila) else "desmarcada", fila)

    def _anunciar_estado(self, fila):
        """La tabla nativa no avisa a VoiceOver del cambio de la casilla: se anuncia aquí."""
        from app.motor import anunciador_lector
        from app.motor.gestor_idioma import traducir as _
        anunciador_lector.hablar(
            _("Marcada") if self.IsItemChecked(fila) else _("No marcada"),
            interrumpir=True,
        )

    def _al_seleccionar_nativo(self, evento):
        fila = self.GetSelectedRow()
        if fila != wx.NOT_FOUND:
            self._avisar("seleccionada", fila)

    def _al_activar_nativo(self, evento):
        fila = self.ItemToRow(evento.GetItem())
        if fila != wx.NOT_FOUND:
            self._avisar("activada", fila)

    def _al_tecla_nativa(self, evento):
        from app.motor.reproductor_sonidos import reproducir, LIST_NAV
        codigo = evento.GetKeyCode()
        if self._manejadores["tecla"]:
            aviso = self._avisar("tecla", self.GetFirstSelected(), evento)
            if not aviso.saltado:
                evento.Skip(False)
                return
        if codigo in (wx.WXK_UP, wx.WXK_DOWN):
            reproducir(LIST_NAV)
        elif codigo in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER, wx.WXK_SPACE):
            fila = self.GetFirstSelected()
            if fila != -1:
                self.ToggleItem(fila)
                self._anunciar_estado(fila)
                if self._manejadores["activada"] and codigo != wx.WXK_SPACE:
                    self._avisar("activada", fila)
                evento.Skip(False)
                return
        evento.Skip()

    # ── Columnas y filas ──────────────────────────────────────────────────────

    def InsertColumn(self, indice, titulo, formato=wx.LIST_FORMAT_LEFT, width=-1):
        super().AppendTextColumn(titulo, width=width)
        return indice

    def InsertItem(self, indice, texto, *args):
        valores = [False, texto] + [""] * (self.GetColumnCount() - 2)
        indice = max(0, min(indice, self.GetItemCount()))
        super().InsertItem(indice, valores)
        return indice

    def SetItem(self, indice, columna, texto, *args):
        super().SetTextValue(texto, indice, columna + 1)
        return True

    def GetItemText(self, indice, columna=0):
        if not 0 <= indice < self.GetItemCount():
            return ""
        return super().GetTextValue(indice, columna + 1)

    def GetFirstSelected(self, *args):
        fila = self.GetSelectedRow()
        return -1 if fila == wx.NOT_FOUND else fila

    # ── Casillas ──────────────────────────────────────────────────────────────

    def IsItemChecked(self, indice):
        if not 0 <= indice < self.GetItemCount():
            return False
        return bool(super().GetToggleValue(indice, 0))

    def IsChecked(self, indice):
        return self.IsItemChecked(indice)

    def CheckItem(self, indice, marcar=True):
        if not 0 <= indice < self.GetItemCount():
            return
        marcar = bool(marcar)
        if self.IsItemChecked(indice) == marcar:
            return
        self._ignorar_cambio = True
        try:
            super().SetToggleValue(marcar, indice, 0)
        finally:
            self._ignorar_cambio = False
        self._avisar("marcada" if marcar else "desmarcada", indice)

    def ToggleItem(self, indice):
        self.CheckItem(indice, not self.IsItemChecked(indice))

    def EnableCheckBoxes(self, activar=True):
        return True
# ANCLAJE_FIN: LISTA_ACCESIBLE
