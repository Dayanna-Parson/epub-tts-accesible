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


class ListaMac(dv.DataViewListCtrl):
    """
    Tabla nativa de macOS con la API de wx.ListCtrl en modo informe que usa
    la aplicación. Con casillas=True, la primera columna es una casilla y
    las columnas de texto se numeran desde 0 igual que en Windows.
    """

    def __init__(self, padre, casillas=False, sonido_navegacion=False):
        super().__init__(padre, style=dv.DV_SINGLE | dv.DV_ROW_LINES | dv.DV_VERT_RULES)
        self._casillas = casillas
        self._desplazamiento = 1 if casillas else 0
        self._sonido_navegacion = sonido_navegacion
        if casillas:
            from app.motor.gestor_idioma import traducir as _
            super().AppendToggleColumn(_("Marcada"), mode=dv.DATAVIEW_CELL_ACTIVATABLE, width=80)
        self._ignorar_cambio = False
        self._manejadores = {
            "marcada": [], "desmarcada": [], "seleccionada": [],
            "activada": [], "tecla": [], "tecla_real": [], "menu": [],
        }
        super().Bind(dv.EVT_DATAVIEW_ITEM_VALUE_CHANGED, self._al_cambiar_valor_nativo)
        super().Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._al_seleccionar_nativo)
        super().Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, self._al_activar_nativo)
        super().Bind(dv.EVT_DATAVIEW_ITEM_CONTEXT_MENU, self._al_menu_nativo)
        super().Bind(wx.EVT_CHAR_HOOK, self._al_tecla_nativa)

    # ── Eventos al estilo wx.ListCtrl ─────────────────────────────────────────

    def _clave_evento(self, evento):
        tabla = (
            (wx.EVT_LIST_ITEM_CHECKED, "marcada"),
            (wx.EVT_LIST_ITEM_UNCHECKED, "desmarcada"),
            (wx.EVT_LIST_ITEM_SELECTED, "seleccionada"),
            (wx.EVT_LIST_ITEM_ACTIVATED, "activada"),
            (wx.EVT_LIST_KEY_DOWN, "tecla"),
            (wx.EVT_KEY_DOWN, "tecla_real"),
            (wx.EVT_CONTEXT_MENU, "menu"),
            (wx.EVT_LIST_ITEM_RIGHT_CLICK, "menu"),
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
        if self._ignorar_cambio or not self._casillas:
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

    def _al_menu_nativo(self, evento):
        # Clic derecho o VO+Mayús+M sobre una fila: menú contextual propio.
        if self._manejadores["menu"]:
            self._avisar("menu", self.GetFirstSelected())

    def _al_tecla_nativa(self, evento):
        """
        Reparte la pulsación como wx.ListCtrl: primero EVT_KEY_DOWN con el
        evento real, luego EVT_LIST_KEY_DOWN. Lo que nadie consume sigue a la
        tabla nativa (flechas, Inicio, Fin...).
        """
        for manejador in list(self._manejadores["tecla_real"]):
            evento.Skip(False)
            manejador(evento)
            if not evento.GetSkipped():
                return
        codigo = evento.GetKeyCode()
        if self._manejadores["tecla"]:
            aviso = self._avisar("tecla", self.GetFirstSelected(), evento)
            if not aviso.saltado:
                evento.Skip(False)
                return
        if codigo in (wx.WXK_UP, wx.WXK_DOWN) and self._sonido_navegacion:
            from app.motor.reproductor_sonidos import reproducir, LIST_NAV
            reproducir(LIST_NAV)
        elif codigo in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER, wx.WXK_SPACE):
            fila = self.GetFirstSelected()
            if fila != -1 and (self._casillas or codigo != wx.WXK_SPACE):
                if self._casillas:
                    self.ToggleItem(fila)
                    self._anunciar_estado(fila)
                # NSTableView no activa con Intro (solo con doble clic).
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
        valores = ([False] if self._casillas else []) + [texto]
        valores += [""] * (self.GetColumnCount() - len(valores))
        indice = max(0, min(indice, self.GetItemCount()))
        super().InsertItem(indice, valores)
        return indice

    def SetItem(self, indice, columna, texto, *args):
        super().SetTextValue(texto, indice, columna + self._desplazamiento)
        return True

    def GetItemText(self, indice, columna=0):
        if not 0 <= indice < self.GetItemCount():
            return ""
        return super().GetTextValue(indice, columna + self._desplazamiento)

    def GetFirstSelected(self, *args):
        fila = self.GetSelectedRow()
        return -1 if fila == wx.NOT_FOUND else fila

    def GetFocusedItem(self):
        return self.GetFirstSelected()

    def Select(self, indice, seleccionar=True):
        if 0 <= indice < self.GetItemCount():
            if seleccionar:
                self.SelectRow(indice)
            else:
                self.UnselectRow(indice)

    def Focus(self, indice):
        self.Select(indice)
        self.EnsureVisible(indice)

    def EnsureVisible(self, indice, *args):
        if isinstance(indice, int):
            if 0 <= indice < self.GetItemCount():
                super().EnsureVisible(self.RowToItem(indice))
        else:
            super().EnsureVisible(indice, *args)

    # ── Casillas ──────────────────────────────────────────────────────────────

    def IsItemChecked(self, indice):
        if not self._casillas or not 0 <= indice < self.GetItemCount():
            return False
        return bool(super().GetToggleValue(indice, 0))

    def IsChecked(self, indice):
        return self.IsItemChecked(indice)

    def CheckItem(self, indice, marcar=True):
        if not self._casillas or not 0 <= indice < self.GetItemCount():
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


class ListaCasillasMac(ListaMac):
    """Lista de voces con casillas: casilla en la primera columna y sonido al navegar."""

    def __init__(self, padre):
        super().__init__(padre, casillas=True, sonido_navegacion=True)


def crear_lista(padre, style=wx.LC_REPORT | wx.LC_SINGLE_SEL, casillas=False, size=wx.DefaultSize):
    """
    Crea una lista de varias columnas. En Windows y Linux es un wx.ListCtrl
    con el estilo indicado (las casillas se activan después con
    EnableCheckBoxes, como siempre); en macOS, ListaMac (tabla nativa), con
    columna de casilla si casillas=True.
    Usar en lugar de wx.ListCtrl(padre, style=wx.LC_REPORT | ...).
    """
    if sys.platform == "darwin":
        lista = ListaMac(padre, casillas=casillas)
        if size != wx.DefaultSize:
            lista.SetMinSize(size)
        return lista
    return wx.ListCtrl(padre, style=style, size=size)
# ANCLAJE_FIN: LISTA_ACCESIBLE
