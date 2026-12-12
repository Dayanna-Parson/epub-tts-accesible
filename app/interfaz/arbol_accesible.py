# ANCLAJE_INICIO: ARBOL_ACCESIBLE
"""
arbol_accesible.py
──────────────────
Árbol de navegación accesible en Windows y en macOS.

  · Windows: crear_arbol() devuelve un wx.TreeCtrl normal, idéntico al de
    siempre. NVDA lo lee como hasta ahora; aquí no cambia nada.
  · macOS: wx.TreeCtrl no es nativo (wxWidgets lo dibuja por su cuenta) y
    VoiceOver no puede leerlo. crear_arbol() devuelve ArbolMac, construido
    sobre wx.dataview.DataViewTreeCtrl, que en macOS es el NSOutlineView de
    Cocoa (el mismo control que el Finder): VoiceOver anuncia cada elemento,
    su nivel y si está expandido, y las flechas funcionan de forma nativa.

ArbolMac imita la parte de la API de wx.TreeCtrl que usa la aplicación, así
que el código que construye y recorre el árbol no necesita saber en qué
sistema está:

    AddRoot, AppendItem, GetRootItem, GetFirstChild, GetNextChild,
    GetChildrenCount, GetItemText, SetItemText, SetItemData, GetItemData,
    GetSelection, SelectItem, EnsureVisible, Expand, Collapse, ExpandAll,
    DeleteAllItems, GetCount, Freeze/Thaw (heredados)

y los eventos EVT_TREE_SEL_CHANGING (con Veto) y EVT_TREE_SEL_CHANGED, con
evento.GetItem() y evento.GetOldItem().

Los elementos devueltos son objetos Nodo opacos (con IsOk(), utilizables
como claves de diccionario), igual que los wx.TreeItemId de Windows.

Cómo se construye en macOS: DataViewTreeCtrl distingue al crear un elemento
entre «hoja» y «contenedor», pero wx.TreeCtrl permite añadir hijos a
cualquier nodo después. Por eso ArbolMac guarda primero la estructura en
memoria y la vuelca al control (materializa) justo antes de la primera
operación que la necesite: entonces ya sabe qué nodos tienen hijos.
"""

import logging
import sys

import wx
import wx.dataview as dv

logger = logging.getLogger(__name__)


def crear_arbol(padre, style=0):
    """
    Crea el árbol adecuado para el sistema. En Windows y Linux es un
    wx.TreeCtrl; en macOS, ArbolMac. Usar en lugar de wx.TreeCtrl(...).
    """
    if sys.platform == "darwin":
        return ArbolMac(padre, style=style)
    return wx.TreeCtrl(padre, style=style)


class Nodo:
    """Elemento del árbol en macOS: equivalente a wx.TreeItemId."""

    __slots__ = ("texto", "datos", "padre", "hijos", "_item")

    def __init__(self, texto, padre=None):
        self.texto = texto
        self.datos = None
        self.padre = padre
        self.hijos = []
        self._item = None   # wx.dataview.DataViewItem una vez materializado

    def IsOk(self):
        return True

    def __bool__(self):
        return True


class _NodoInvalido:
    """Equivalente a un wx.TreeItemId no válido (IsOk() == False)."""

    def IsOk(self):
        return False

    def __bool__(self):
        return False


NODO_INVALIDO = _NodoInvalido()


class _EventoArbol:
    """
    Evento que se entrega a los manejadores de EVT_TREE_SEL_CHANGING/CHANGED,
    con la misma interfaz que wx.TreeEvent en lo que usa la aplicación.
    """

    def __init__(self, arbol, nodo, nodo_anterior):
        self._arbol = arbol
        self._nodo = nodo
        self._anterior = nodo_anterior
        self._vetado = False

    def GetItem(self):
        return self._nodo

    def GetOldItem(self):
        return self._anterior

    def GetEventObject(self):
        return self._arbol

    def Veto(self):
        self._vetado = True

    def Allow(self):
        self._vetado = False

    def IsAllowed(self):
        return not self._vetado

    def Skip(self, saltar=True):
        return None


class ArbolMac(dv.DataViewTreeCtrl):
    def __init__(self, padre, style=0):
        super().__init__(padre, style=dv.DV_NO_HEADER | dv.DV_SINGLE)
        self._ocultar_raiz = bool(style & wx.TR_HIDE_ROOT)
        self._raiz = None
        self._pendiente = True           # estructura cambiada sin volcar al control
        self._nodo_por_id = {}           # id del DataViewItem → Nodo
        self._seleccion = None
        self._expandir_todo = False
        self._manejadores_cambiando = []
        self._manejadores_cambiado = []
        self._ignorar_evento = False
        super().Bind(dv.EVT_DATAVIEW_SELECTION_CHANGED, self._al_cambiar_seleccion_nativa)

    # ── Eventos al estilo wx.TreeCtrl ─────────────────────────────────────────

    def Bind(self, evento, manejador, *args, **kwargs):
        if evento == wx.EVT_TREE_SEL_CHANGING:
            self._manejadores_cambiando.append(manejador)
            return
        if evento == wx.EVT_TREE_SEL_CHANGED:
            self._manejadores_cambiado.append(manejador)
            return
        super().Bind(evento, manejador, *args, **kwargs)

    def _al_cambiar_seleccion_nativa(self, evento):
        if self._ignorar_evento:
            return
        item = evento.GetItem()
        nodo = self._nodo_de_item(item)
        anterior = self._seleccion
        if nodo is None or nodo is anterior:
            return

        aviso = _EventoArbol(self, nodo, anterior or NODO_INVALIDO)
        for manejador in self._manejadores_cambiando:
            manejador(aviso)
            if not aviso.IsAllowed():
                # Vetado: volver a la selección anterior sin disparar eventos.
                self._seleccionar_nativo(anterior)
                return

        self._seleccion = nodo
        aviso = _EventoArbol(self, nodo, anterior or NODO_INVALIDO)
        for manejador in self._manejadores_cambiado:
            manejador(aviso)

    # ── Construcción ──────────────────────────────────────────────────────────

    def AddRoot(self, texto, *args, **kwargs):
        self.DeleteAllItems()
        self._raiz = Nodo(texto)
        self._pendiente = True
        return self._raiz

    def AppendItem(self, padre, texto, *args, **kwargs):
        if not isinstance(padre, Nodo):
            padre = self._raiz if self._raiz is not None else self.AddRoot("")
        nodo = Nodo(texto, padre)
        padre.hijos.append(nodo)
        self._pendiente = True
        return nodo

    def DeleteAllItems(self):
        self._ignorar_evento = True
        try:
            super().DeleteAllItems()
        finally:
            self._ignorar_evento = False
        self._raiz = None
        self._nodo_por_id.clear()
        self._seleccion = None
        self._expandir_todo = False
        self._pendiente = True

    def _materializar(self):
        """Vuelca la estructura en memoria al DataViewTreeCtrl nativo."""
        if not self._pendiente:
            return
        self._pendiente = False
        self._ignorar_evento = True
        try:
            super().DeleteAllItems()
            self._nodo_por_id.clear()
            if self._raiz is None:
                return
            nivel_superior = self._raiz.hijos if self._ocultar_raiz else [self._raiz]
            for nodo in nivel_superior:
                self._volcar(dv.NullDataViewItem, nodo)
        finally:
            self._ignorar_evento = False
        if self._expandir_todo:
            self._expandir_recursivo(self._nodos_superiores())
        if self._seleccion is not None and self._seleccion._item is not None:
            self._seleccionar_nativo(self._seleccion)

    def _volcar(self, item_padre, nodo):
        if nodo.hijos:
            nodo._item = super().AppendContainer(item_padre, nodo.texto)
        else:
            nodo._item = super().AppendItem(item_padre, nodo.texto)
        self._nodo_por_id[nodo._item.GetID()] = nodo
        for hijo in nodo.hijos:
            self._volcar(nodo._item, hijo)

    def _nodo_de_item(self, item):
        if item is None or not item.IsOk():
            return None
        return self._nodo_por_id.get(item.GetID())

    def _nodos_superiores(self):
        if self._raiz is None:
            return []
        return self._raiz.hijos if self._ocultar_raiz else [self._raiz]

    # ── Recorrido ─────────────────────────────────────────────────────────────

    def GetRootItem(self):
        return self._raiz if self._raiz is not None else NODO_INVALIDO

    def GetFirstChild(self, nodo):
        if isinstance(nodo, Nodo) and nodo.hijos:
            return nodo.hijos[0], (nodo, 1)
        return NODO_INVALIDO, (nodo, 0)

    def GetNextChild(self, nodo, galleta):
        padre, indice = galleta
        if isinstance(padre, Nodo) and indice < len(padre.hijos):
            return padre.hijos[indice], (padre, indice + 1)
        return NODO_INVALIDO, galleta

    def GetItemParent(self, nodo):
        if isinstance(nodo, Nodo) and nodo.padre is not None:
            return nodo.padre
        return NODO_INVALIDO

    def GetChildrenCount(self, nodo, recursivo=True):
        if not isinstance(nodo, Nodo):
            return 0
        if not recursivo:
            return len(nodo.hijos)
        return sum(1 + self.GetChildrenCount(h, True) for h in nodo.hijos)

    def GetCount(self):
        if self._raiz is None:
            return 0
        total = self.GetChildrenCount(self._raiz, True)
        return total if self._ocultar_raiz else total + 1

    def ItemHasChildren(self, nodo):
        return isinstance(nodo, Nodo) and bool(nodo.hijos)

    # ── Texto y datos ─────────────────────────────────────────────────────────

    def GetItemText(self, nodo, *args):
        return nodo.texto if isinstance(nodo, Nodo) else ""

    def SetItemText(self, nodo, texto, *args):
        if not isinstance(nodo, Nodo):
            return
        nodo.texto = texto
        if nodo._item is not None and not self._pendiente:
            super().SetItemText(nodo._item, texto)

    def SetItemData(self, nodo, datos):
        if isinstance(nodo, Nodo):
            nodo.datos = datos

    def GetItemData(self, nodo):
        return nodo.datos if isinstance(nodo, Nodo) else None

    # ── Selección y expansión ─────────────────────────────────────────────────

    def GetSelection(self):
        return self._seleccion if self._seleccion is not None else NODO_INVALIDO

    def _seleccionar_nativo(self, nodo):
        self._ignorar_evento = True
        try:
            if nodo is None or nodo._item is None:
                self.UnselectAll()
            else:
                self.Select(nodo._item)
                self.EnsureVisible(nodo._item)
        finally:
            self._ignorar_evento = False

    def SelectItem(self, nodo, seleccionar=True):
        """
        Selecciona un nodo y dispara EVT_TREE_SEL_CHANGING/CHANGED, como hace
        wx.TreeCtrl.SelectItem en Windows.
        """
        if not isinstance(nodo, Nodo) or not seleccionar:
            return
        self._materializar()
        anterior = self._seleccion
        if nodo is anterior:
            return
        aviso = _EventoArbol(self, nodo, anterior or NODO_INVALIDO)
        for manejador in self._manejadores_cambiando:
            manejador(aviso)
            if not aviso.IsAllowed():
                return
        self._seleccion = nodo
        self._seleccionar_nativo(nodo)
        aviso = _EventoArbol(self, nodo, anterior or NODO_INVALIDO)
        for manejador in self._manejadores_cambiado:
            manejador(aviso)

    def EnsureVisible(self, nodo, *args):
        if isinstance(nodo, Nodo):
            self._materializar()
            if nodo._item is not None:
                super().EnsureVisible(nodo._item)
        else:
            super().EnsureVisible(nodo, *args)

    def Expand(self, nodo):
        if isinstance(nodo, Nodo):
            self._materializar()
            if nodo._item is not None and nodo.hijos:
                super().Expand(nodo._item)
        else:
            super().Expand(nodo)

    def Collapse(self, nodo):
        if isinstance(nodo, Nodo):
            self._materializar()
            if nodo._item is not None and nodo.hijos:
                super().Collapse(nodo._item)
        else:
            super().Collapse(nodo)

    def _expandir_recursivo(self, nodos):
        for nodo in nodos:
            if nodo.hijos and nodo._item is not None:
                super().Expand(nodo._item)
                self._expandir_recursivo(nodo.hijos)

    def ExpandAll(self):
        self._expandir_todo = True
        self._materializar()
        self._expandir_recursivo(self._nodos_superiores())

    def Thaw(self):
        super().Thaw()
        if not self.IsFrozen():
            self._materializar()
# ANCLAJE_FIN: ARBOL_ACCESIBLE
