# ANCLAJE_INICIO: PROGRESO_ARRANQUE
"""
progreso_arranque.py
────────────────────
Informe en consola de todo lo que hace la aplicación mientras arranca, entre
que se lanza INICIAR_APP.bat y suena «aplicación lista».

Cada línea empieza por el tiempo transcurrido desde el arranque, para poder
ver de un vistazo (o de oído, con el lector de pantalla en la consola) qué
paso es el que tarda:

    [Arranque 0,4 s] Cargando wxPython
    [Arranque 3,1 s] Cargando módulo app.motor.gestor_pdf
    [Arranque 5,8 s]   app.motor.gestor_pdf listo en 2,7 s
    ...

Dos piezas:
  · paso(texto): escribe una línea de progreso. Se llama a mano en los puntos
    clave (iniciar_epub_tts.py y la construcción de la ventana principal).
  · activar_seguimiento_importaciones(): anuncia cada módulo de la propia app
    (app.*) y cada librería externa (wx, fitz, boto3, pydub...) al empezar a
    cargarse, y su duración si tarda lo bastante como para notarse. Es donde
    suele irse el tiempo del arranque, y no se ve de otra forma.

Solo escribe en la salida estándar, nunca en app.log: es información de
diagnóstico del momento, no un registro de errores. Se desactiva sola si no
hay consola (build congelado con --noconsole) o si el proceso es el auxiliar
--hablar-interno de AnunciadorVoz, para no ensuciar la consola con un
arranque parcial por cada anuncio.
"""

import os
import sys
import time

_INICIO = time.perf_counter()

# Duración mínima (segundos) para anunciar que un módulo terminó de cargarse.
# Por debajo, solo se anuncia el inicio, para no duplicar cientos de líneas.
_UMBRAL_DURACION = 0.3

_activo = (
    sys.stdout is not None
    and "--hablar-interno" not in sys.argv
    and os.environ.get("EPUBTTS_SIN_PROGRESO_ARRANQUE") != "1"
)


def _segundos(valor: float) -> str:
    """Formatea segundos con coma decimal, como se lee en español."""
    return f"{valor:.1f}".replace(".", ",")


def transcurrido() -> float:
    """Segundos desde que se importó este módulo (inicio del arranque)."""
    return time.perf_counter() - _INICIO


def paso(texto: str) -> None:
    """Escribe una línea de progreso del arranque en la consola."""
    if not _activo:
        return
    try:
        print(f"[Arranque {_segundos(transcurrido())} s] {texto}", flush=True)
    except Exception as _e:
        # Sin consola utilizable (por ejemplo, salida cerrada): se desactiva
        # para no repetir el fallo en cada línea. No se usa logging aquí
        # porque esto puede ejecutarse antes de configurarlo.
        _desactivar(_e)


class medir:
    """
    Mide un tramo del arranque y escribe cuánto ha tardado:

        with progreso_arranque.medir("Cargando la lista de libros"):
            ...

    Fuera del arranque (tras finalizar()) no escribe nada, así que puede
    quedarse en funciones que también se llaman más tarde.
    """

    def __init__(self, texto: str):
        self._texto = texto
        self._t0 = 0.0

    def __enter__(self):
        paso(self._texto)
        self._t0 = time.perf_counter()
        return self

    def __exit__(self, tipo, valor, traza):
        paso(f"  {self._texto}: {_segundos(time.perf_counter() - self._t0)} s")
        return False


def _desactivar(motivo) -> None:
    global _activo
    _activo = False
    try:
        sys.stderr.write(f"[progreso_arranque] desactivado: {motivo}\n")
    except Exception:
        # stderr tampoco disponible: no queda ningún sitio donde avisar.
        pass


# ── Seguimiento de importaciones ─────────────────────────────────────────────

class _CargadorMedido:
    """
    Envuelve el cargador real de un módulo para medir cuánto tarda en
    ejecutarse. Todo lo que no sea create_module/exec_module se delega en el
    original (get_resource_reader, get_source...), así que el módulo se carga
    exactamente igual que sin el seguimiento.
    """

    def __init__(self, original, nombre: str):
        self._original = original
        self._nombre = nombre

    def create_module(self, spec):
        return self._original.create_module(spec)

    def exec_module(self, modulo):
        paso(f"Cargando {self._nombre}")
        t0 = time.perf_counter()
        try:
            self._original.exec_module(modulo)
        finally:
            duracion = time.perf_counter() - t0
            if duracion >= _UMBRAL_DURACION:
                paso(f"  {self._nombre} listo en {_segundos(duracion)} s")

    def __getattr__(self, atributo):
        return getattr(self._original, atributo)


class _VigilanteImportaciones:
    """
    Buscador de módulos (sys.meta_path) que no busca nada por sí mismo:
    pregunta a los demás buscadores y, si el módulo interesa, envuelve su
    cargador con _CargadorMedido.
    """

    def __init__(self):
        self._buscando = False
        self._estandar = set(getattr(sys, "stdlib_module_names", ()))

    def _interesa(self, nombre: str) -> bool:
        if nombre == "app" or nombre.startswith("app."):
            return True
        # Librerías externas: solo el paquete de primer nivel (wx, fitz,
        # boto3...), no cada submódulo, que serían cientos de líneas.
        return "." not in nombre and nombre not in self._estandar and not nombre.startswith("_")

    def find_spec(self, nombre, ruta, destino=None):
        if self._buscando or not _activo or not self._interesa(nombre):
            return None
        self._buscando = True
        try:
            for buscador in sys.meta_path:
                if buscador is self or not hasattr(buscador, "find_spec"):
                    continue
                spec = buscador.find_spec(nombre, ruta, destino)
                if spec is None:
                    continue
                if spec.loader is not None and hasattr(spec.loader, "exec_module"):
                    spec.loader = _CargadorMedido(spec.loader, nombre)
                return spec
            return None
        finally:
            self._buscando = False

    def invalidate_caches(self):
        return None


def activar_seguimiento_importaciones() -> None:
    """
    Instala el vigilante de importaciones. Solo en desarrollo: en el build
    congelado no hay consola y el cargador de PyInstaller no se toca.
    """
    if not _activo or getattr(sys, "frozen", False):
        return
    if any(isinstance(b, _VigilanteImportaciones) for b in sys.meta_path):
        return
    sys.meta_path.insert(0, _VigilanteImportaciones())


# ── Tareas diferidas (wx.CallAfter / wx.CallLater) ───────────────────────────
# Las pestañas encolan trabajo con wx.CallAfter al crearse; todo eso se
# ejecuta en el hilo principal después de mostrar la ventana y, mientras
# dura, la aplicación no responde. Se cronometra cada tarea sin tener que
# tocar cada llamada.

_CALL_AFTER_ORIGINAL = None
_CALL_LATER_ORIGINAL = None


def _nombre_tarea(funcion) -> str:
    modulo = getattr(funcion, "__module__", "") or ""
    nombre = getattr(funcion, "__qualname__", None) or repr(funcion)
    if modulo.startswith("app."):
        modulo = modulo.rsplit(".", 1)[-1]
    return f"{modulo}.{nombre}" if modulo else nombre


def _envolver_tarea(funcion):
    if not callable(funcion):
        return funcion

    def _tarea_medida(*args, **kwargs):
        if not _activo:
            return funcion(*args, **kwargs)
        t0 = time.perf_counter()
        try:
            return funcion(*args, **kwargs)
        finally:
            duracion = time.perf_counter() - t0
            if duracion >= _UMBRAL_DURACION:
                paso(f"  Tarea en cola {_nombre_tarea(funcion)}: {_segundos(duracion)} s")

    return _tarea_medida


def vigilar_tareas_diferidas() -> None:
    """Cronometra cada wx.CallAfter / wx.CallLater hasta finalizar()."""
    global _CALL_AFTER_ORIGINAL, _CALL_LATER_ORIGINAL
    if not _activo or _CALL_AFTER_ORIGINAL is not None:
        return
    import wx
    _CALL_AFTER_ORIGINAL = wx.CallAfter
    _CALL_LATER_ORIGINAL = wx.CallLater
    original_after = _CALL_AFTER_ORIGINAL

    def _call_after_medido(funcion, *args, **kwargs):
        return original_after(_envolver_tarea(funcion), *args, **kwargs)

    class _CallLaterMedido(_CALL_LATER_ORIGINAL):
        def __init__(self, milisegundos, funcion, *args, **kwargs):
            super().__init__(milisegundos, _envolver_tarea(funcion), *args, **kwargs)

    wx.CallAfter = _call_after_medido
    wx.CallLater = _CallLaterMedido


def _restaurar_tareas_diferidas() -> None:
    global _CALL_AFTER_ORIGINAL, _CALL_LATER_ORIGINAL
    if _CALL_AFTER_ORIGINAL is None:
        return
    import wx
    wx.CallAfter = _CALL_AFTER_ORIGINAL
    wx.CallLater = _CALL_LATER_ORIGINAL
    _CALL_AFTER_ORIGINAL = None
    _CALL_LATER_ORIGINAL = None


def finalizar() -> None:
    """
    Cierra el informe al terminar el arranque: retira el vigilante de
    importaciones y silencia paso() y medir() para el resto de la sesión.
    """
    global _activo
    sys.meta_path[:] = [b for b in sys.meta_path if not isinstance(b, _VigilanteImportaciones)]
    _restaurar_tareas_diferidas()
    _activo = False
# ANCLAJE_FIN: PROGRESO_ARRANQUE
