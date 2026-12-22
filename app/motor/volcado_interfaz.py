# ANCLAJE_INICIO: VOLCADO_INTERFAZ
"""
volcado_interfaz.py
───────────────────
Diagnóstico de accesibilidad: escribe en registros/volcado_interfaz.txt el
árbol completo de controles de todas las ventanas abiertas (incluidas las
pestañas y paneles que no se están viendo), con su tipo, etiqueta, nombre,
si está visible y su tamaño.

Sirve para saber qué controles existen realmente cuando un lector de
pantalla (VoiceOver en macOS, NVDA en Windows) no los anuncia, sin tener
que describirlos de oído. Se activa arrancando con la variable de entorno
EPUBTTS_VOLCADO_INTERFAZ=1:

    macOS:    EPUBTTS_VOLCADO_INTERFAZ=1 python iniciar_epub_tts.py
    Windows:  set EPUBTTS_VOLCADO_INTERFAZ=1 && python iniciar_epub_tts.py

Es texto de diagnóstico para la desarrolladora, no interfaz: no lleva _().

En macOS, wxPython no tiene versión nativa de algunos controles y los
dibuja por su cuenta («genéricos»). VoiceOver no puede leerlos: se marcan
en el volcado con «[GENÉRICO: invisible para VoiceOver]».
"""

import logging
import os
import sys

logger = logging.getLogger(__name__)

# Clases que wxWidgets dibuja por su cuenta en macOS (sin control nativo de
# Cocoa detrás), por lo que no exponen nada a la accesibilidad del sistema.
_GENERICOS_MACOS = {
    "TreeCtrl", "GenericTreeCtrl", "ListCtrl", "GenericListCtrl",
    "CustomTreeCtrl", "HyperTreeList", "UltimateListCtrl",
    "GenericStaticText", "GenStaticText", "GenButton", "GenBitmapButton",
    "GenBitmapTextButton", "PlateButton",
}


def activado() -> bool:
    return os.environ.get("EPUBTTS_VOLCADO_INTERFAZ") == "1"


def _texto(funcion):
    try:
        valor = funcion()
        return str(valor).replace("\n", " ⏎ ") if valor is not None else ""
    except Exception:
        return ""


def _describir(ventana, nivel, lineas):
    import wx

    clase = type(ventana).__name__
    clases_base = [c.__name__ for c in type(ventana).__mro__]
    etiqueta = _texto(ventana.GetLabel)
    nombre = _texto(ventana.GetName)
    visible = "visible" if _texto(ventana.IsShownOnScreen) == "True" else "oculto"
    tamano = _texto(lambda: tuple(ventana.GetSize()))

    marca = ""
    if sys.platform == "darwin" and any(c in _GENERICOS_MACOS for c in clases_base):
        marca = "  [GENÉRICO: invisible para VoiceOver]"

    extra = ""
    if isinstance(ventana, wx.Notebook):
        paginas = [ventana.GetPageText(i) for i in range(ventana.GetPageCount())]
        extra = f"  pestañas={paginas}"
    elif isinstance(ventana, wx.TreeCtrl):
        extra = f"  elementos={_texto(ventana.GetCount)}"
    elif isinstance(ventana, wx.ListCtrl):
        extra = f"  filas={_texto(ventana.GetItemCount)} columnas={_texto(ventana.GetColumnCount)}"
    elif isinstance(ventana, (wx.Choice, wx.ComboBox, wx.ListBox)):
        extra = f"  opciones={_texto(ventana.GetCount)}"
    elif isinstance(ventana, wx.TextCtrl):
        extra = f"  caracteres={len(_texto(ventana.GetValue))}"

    lineas.append(
        f"{'  ' * nivel}- {clase}  etiqueta=«{etiqueta}»  nombre=«{nombre}»  "
        f"{visible}  tamaño={tamano}{extra}{marca}"
    )
    for hijo in ventana.GetChildren():
        _describir(hijo, nivel + 1, lineas)


def volcar(ruta_carpeta: str) -> str:
    """Escribe el volcado y devuelve su ruta. Debe llamarse en el hilo principal."""
    import wx

    lineas = [
        f"Volcado de interfaz — sistema: {sys.platform}, wxPython {wx.version()}",
        "",
    ]
    for ventana in wx.GetTopLevelWindows():
        _describir(ventana, 0, lineas)
        lineas.append("")

    genericos = sum(1 for linea in lineas if "[GENÉRICO" in linea)
    if sys.platform == "darwin":
        lineas.insert(1, f"Controles genéricos (invisibles para VoiceOver): {genericos}")

    os.makedirs(ruta_carpeta, exist_ok=True)
    ruta = os.path.join(ruta_carpeta, "volcado_interfaz.txt")
    with open(ruta, "w", encoding="utf-8") as archivo:
        archivo.write("\n".join(lineas) + "\n")
    return ruta
# ANCLAJE_FIN: VOLCADO_INTERFAZ
