import os
import re
import sys
import json
import logging
import subprocess
import threading

import wx

from app.config_rutas import ruta_config
from app.motor import anunciador_lector as voz
from app.motor.reproductor_sonidos import reproducir, REC_START, SUCCESS, ERROR, PROGRESS, OPEN_FOLDER, CLEAR
from app.interfaz.ui_recursos import aplicar_icono_boton
from app.interfaz.lista_accesible import crear_lista
from app.motor.gestor_idioma import traducir as _

logger = logging.getLogger(__name__)

# Tabla de solo lectura, evaluada al importar el módulo — no se envuelve en
# _() aquí porque fijaría el idioma al arrancar, antes de que gestor_idioma
# tenga el idioma real (parámetro/env/ajustes). Son en su mayoría marcas de
# proveedor (Azure, Amazon Polly...); "Local SAPI5" se traduce en el punto
# de uso si hace falta.
_NOMBRES_PROVEEDOR = {
    "azure":      "Azure Neural",
    "polly":      "Amazon Polly",
    "elevenlabs": "ElevenLabs",
    "deepgram":   "Deepgram Aura-2",
    "local":      "Local macOS" if sys.platform == "darwin" else "Local SAPI5",
    "local_32":   "Local SAPI5 (32 bits)",
    "voicebox":   "Voicebox",
}


class _TextoInformativoAccesible(wx.TextCtrl):
    """
    TextCtrl de solo lectura (wx.TE_READONLY) que sigue siendo alcanzable
    con Tab. Comprobado con el Visor de voz de NVDA: wx excluye del orden
    de tabulación real a los TextCtrl de solo lectura en esta pestaña —
    ni MoveAfterInTabOrder lo corrige, porque no es un problema de orden,
    es que wx no los trata como parada de teclado en absoluto. Se
    sobreescribe AcceptsFocusFromKeyboard() para forzarlo, igual que
    cualquier campo de solo lectura de una aplicación accesible.
    """

    def AcceptsFocusFromKeyboard(self):
        return True


# ANCLAJE_INICIO: PESTANA_CREADOR_AUDIOLIBROS
class PestanaCreadorAudiolibros(wx.Panel):
    """
    Pestaña independiente del Creador de Audiolibros (Fase B de la
    planificación v3.0). Exportación de un libro de la Biblioteca a MP3,
    completo o por capítulos, con su propio control de velocidad/volumen
    y de presupuesto de cuota.

    Este archivo contiene únicamente la maqueta accesible (esqueleto
    visual): construcción de controles, habilitado/deshabilitado según
    haya o no libro cargado, y la lista de capítulos. El cálculo real de
    presupuesto y los hilos de exportación (grabador_audio.py) se
    conectan en un paso posterior.

    Flujo de entrada único: esta pestaña nunca abre su propio selector de
    archivos. Solo recibe libros ya indexados en biblioteca.db a través
    de cargar_libro(), llamado desde el menú contextual «Enviar a Creador
    de Audiolibros» de la pestaña Biblioteca. Ctrl+O aquí no abre ningún
    diálogo: anuncia por voz que hay que ir a Biblioteca.
    """

    ESTADO_PENDIENTE = "Pendiente"
    ESTADO_COMPLETADO = "Completado"
    ESTADO_SIN_CUOTA = "Pendiente (sin cuota)"

    def __init__(self, padre):
        super().__init__(padre)

        self.libro_actual = None   # dict con id/titulo/autor/formato/ruta_archivo
        self.voz_actual = None     # dict de la voz por defecto (favorita o local)

        self._calculando = False
        self._exportando = False
        self._resultado_presupuesto = None   # dict: modo_capitulos/capitulos/texto_completo/fronteras/presupuesto
        self._grabador = None
        self._gestor_biblioteca = None
        self._reproductor_preescucha = None
        self._voces_disponibles = []
        self._ultima_carpeta = None
        self._poblando_capitulos = False
        self._ultimo_decimo_anunciado = -1   # progreso hablado cada 10% en modo "Libro completo"
        self._pendiente_actual = None   # fila de exportaciones_pendientes del libro cargado, si hay alguna

        self._construir_interfaz()
        self._configurar_atajos()
        self._deshabilitar_controles()

        wx.CallAfter(self._cargar_voz_por_defecto)

    # ------------------------------------------------------------------ #
    # Construcción de la interfaz
    # ------------------------------------------------------------------ #

    def _construir_interfaz(self):
        sizer = wx.BoxSizer(wx.VERTICAL)

        # ── Información del libro cargado ───────────────────────────────
        # TextCtrl de solo lectura (no wx.StaticText): un StaticText suelto,
        # sin un control focalizable justo después, nunca entra en el orden
        # de tabulación y el lector de pantalla no lo alcanza salvo con el
        # navegador de objetos. Mismo patrón que txt_ruta en pestana_grabacion.py.
        box_libro = wx.StaticBox(self, label=_("Libro"))
        sz_libro = wx.StaticBoxSizer(box_libro, wx.VERTICAL)
        lbl_libro_caption = wx.StaticText(self, label=_("Libro cargado:"))
        self.txt_libro = _TextoInformativoAccesible(self, style=wx.TE_READONLY)
        self.txt_libro.SetValue(
            _("Ningún libro cargado. Ve a Biblioteca (Ctrl+1) y usa "
              "«Enviar a Creador de Audiolibros» sobre el libro que quieras exportar.")
        )
        sz_libro.Add(lbl_libro_caption, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
        sz_libro.Add(self.txt_libro, 0, wx.EXPAND | wx.ALL, 5)

        self.btn_eliminar_libro = wx.Button(self, label=_("Eliminar libro cargado"))
        self.btn_eliminar_libro.SetHelpText(
            _("Quita el libro actual de esta pestaña, por si se cargó el libro "
              "equivocado, sin afectar a la Biblioteca ni al archivo original.")
        )
        self.btn_eliminar_libro.Bind(wx.EVT_BUTTON, self.al_eliminar_libro)
        aplicar_icono_boton(self.btn_eliminar_libro, "eliminar", _("Eliminar libro cargado"))
        self.btn_eliminar_libro.Enable(False)
        sz_libro.Add(self.btn_eliminar_libro, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        self.btn_retomar_pendiente = wx.Button(self, label=_("Retomar exportación pendiente"))
        self.btn_retomar_pendiente.SetHelpText(
            _("Continúa una exportación que se quedó a medias por falta de cuota "
              "o un corte de conexión, sin regrabar lo que ya se generó.")
        )
        self.btn_retomar_pendiente.Bind(wx.EVT_BUTTON, self.al_retomar_exportacion)
        self.btn_retomar_pendiente.Enable(False)
        self.btn_retomar_pendiente.Hide()
        sz_libro.Add(self.btn_retomar_pendiente, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)

        sizer.Add(sz_libro, 0, wx.EXPAND | wx.ALL, 8)

        # ── Modo de exportación ──────────────────────────────────────────
        hbox_modo = wx.BoxSizer(wx.HORIZONTAL)
        lbl_modo = wx.StaticText(self, label=_("Modo de exportación:"))
        self.combo_modo = wx.Choice(self, choices=[_("Libro completo"), _("Por capítulos")])
        self.combo_modo.SetSelection(0)
        self.combo_modo.SetHelpText(
            _("Libro completo genera un único archivo MP3 con todo el libro. "
              "Por capítulos genera un MP3 independiente por cada capítulo, numerado.")
        )
        self.combo_modo.Bind(wx.EVT_CHOICE, self.al_cambiar_modo)
        hbox_modo.Add(lbl_modo, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        hbox_modo.Add(self.combo_modo, 1)
        sizer.Add(hbox_modo, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        # ── Selector de voz/proveedor ────────────────────────────────────
        # Control directo embebido en la propia pestaña (sección 3.1 de la
        # planificación), no un campo de solo lectura con un botón que abre
        # un diálogo aparte. Lista plana con el proveedor incluido en cada
        # nombre — mismo criterio de navegación que PanelProveedorIA en
        # Ajustes, sin filas de encabezado que NVDA pueda leer como si
        # fueran una voz seleccionable.
        lbl_voz_caption = wx.StaticText(self, label=_("Voz para la exportación:"))
        self.combo_voz = wx.Choice(self, choices=[_("Cargando voces favoritas...")])
        self.combo_voz.SetSelection(0)
        self.combo_voz.SetHelpText(
            _("Voz favorita que se usará para la exportación, de cualquier proveedor "
              "configurado, incluidas las voces locales SAPI5. Marca tus favoritas "
              "desde Ajustes; esta lista se actualiza sola.")
        )
        self.combo_voz.Bind(wx.EVT_CHOICE, self.al_cambiar_voz)
        sizer.Add(lbl_voz_caption, 0, wx.LEFT | wx.RIGHT, 8)
        sizer.Add(self.combo_voz, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)

        self.btn_escuchar_voz = wx.Button(self, label=_("Escuchar muestra (Alt+P)"))
        self.btn_escuchar_voz.SetHelpText(
            _("Reproduce una muestra corta con la voz seleccionada arriba, a la "
              "velocidad y volumen configurados en esta pestaña. Púlsalo de nuevo "
              "para detener la reproducción.")
        )
        self.btn_escuchar_voz.Bind(wx.EVT_BUTTON, self.al_escuchar_voz)
        sizer.Add(self.btn_escuchar_voz, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        id_preescucha = wx.NewIdRef()
        self.Bind(wx.EVT_MENU, self.al_escuchar_voz, id=id_preescucha)
        self.SetAcceleratorTable(wx.AcceleratorTable([(wx.ACCEL_ALT, ord('P'), id_preescucha)]))

        # ── Presupuesto / exportación ────────────────────────────────────
        hbox_botones = wx.BoxSizer(wx.HORIZONTAL)

        self.btn_calcular = wx.Button(self, label=_("Calcular presupuesto"))
        self.btn_calcular.SetHelpText(
            _("Cuenta los caracteres del libro (o de los capítulos) y comprueba si caben "
              "en la cuota configurada, sin generar audio.")
        )
        self.btn_calcular.Bind(wx.EVT_BUTTON, self.al_calcular_presupuesto)
        hbox_botones.Add(self.btn_calcular, 0, wx.RIGHT, 8)

        self.btn_iniciar = wx.Button(self, label=_("Iniciar exportación"))
        self.btn_iniciar.SetHelpText(
            _("Empieza a generar el audiolibro. Se habilita después de calcular el "
              "presupuesto con la configuración actual.")
        )
        self.btn_iniciar.Bind(wx.EVT_BUTTON, self.al_iniciar_exportacion)
        aplicar_icono_boton(self.btn_iniciar, "grabar", _("Iniciar exportación"))
        self.btn_iniciar.Enable(False)
        hbox_botones.Add(self.btn_iniciar, 0, wx.RIGHT, 8)

        self.btn_abortar = wx.Button(self, label=_("Abortar exportación"))
        self.btn_abortar.SetHelpText(
            _("Detiene la exportación en curso. Lo ya generado hasta ese punto se "
              "conserva y queda registrado como pendiente para retomarlo más tarde.")
        )
        self.btn_abortar.Bind(wx.EVT_BUTTON, self.al_abortar_exportacion)
        aplicar_icono_boton(self.btn_abortar, "detener", _("Abortar exportación"))
        self.btn_abortar.Enable(False)
        hbox_botones.Add(self.btn_abortar, 0, wx.RIGHT, 8)

        self.btn_abrir_carpeta = wx.Button(self, label=_("Abrir carpeta"))
        self.btn_abrir_carpeta.SetHelpText(
            _("Abre en el Explorador la carpeta donde se guardan los audiolibros "
              "exportados de este libro.")
        )
        self.btn_abrir_carpeta.Bind(wx.EVT_BUTTON, self.al_abrir_carpeta)
        aplicar_icono_boton(self.btn_abrir_carpeta, "carpeta", _("Abrir carpeta"))
        self.btn_abrir_carpeta.Enable(False)
        hbox_botones.Add(self.btn_abrir_carpeta, 0)

        sizer.Add(hbox_botones, 0, wx.EXPAND | wx.ALL, 8)

        # ── Velocidad ─────────────────────────────────────────────────────
        sz_vel = wx.BoxSizer(wx.HORIZONTAL)
        lbl_vel = wx.StaticText(self, label=_("Velocidad:"))
        self.deslizador_velocidad = wx.Slider(self, value=50, minValue=0, maxValue=100)
        self.deslizador_velocidad.SetName(_("Velocidad de exportación"))
        self.deslizador_velocidad.SetHelpText(
            _("Velocidad de locución de la voz. 0 es la más lenta, 100 la más rápida. "
              "Flechas: ±1. RePág/AvPág: ±5.")
        )
        self.deslizador_velocidad.Bind(wx.EVT_SLIDER, self._al_cambiar_velocidad)
        self.deslizador_velocidad.Bind(wx.EVT_KEY_DOWN, self._al_tecla_velocidad)
        sz_vel.Add(lbl_vel, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        sz_vel.Add(self.deslizador_velocidad, 1)
        sizer.Add(sz_vel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        # ── Volumen ───────────────────────────────────────────────────────
        sz_vol = wx.BoxSizer(wx.HORIZONTAL)
        lbl_vol = wx.StaticText(self, label=_("Volumen:"))
        self.deslizador_volumen = wx.Slider(self, value=100, minValue=0, maxValue=100)
        self.deslizador_volumen.SetName(_("Volumen de exportación"))
        self.deslizador_volumen.SetHelpText(
            _("Volumen del audio generado. 0 es silencio, 100 es volumen máximo. "
              "Flechas: ±1. RePág/AvPág: ±5.")
        )
        self.deslizador_volumen.Bind(wx.EVT_SLIDER, self._al_cambiar_volumen)
        self.deslizador_volumen.Bind(wx.EVT_KEY_DOWN, self._al_tecla_volumen)
        sz_vol.Add(lbl_vol, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        sz_vol.Add(self.deslizador_volumen, 1)
        sizer.Add(sz_vol, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        # ── Progreso de la exportación ────────────────────────────────────
        box_prog = wx.StaticBox(self, label=_("Progreso"))
        sz_prog = wx.StaticBoxSizer(box_prog, wx.VERTICAL)
        lbl_progreso_caption = wx.StaticText(self, label=_("Estado:"))
        self.txt_progreso = _TextoInformativoAccesible(self, style=wx.TE_READONLY)
        self.txt_progreso.SetValue(_("Sin exportación en curso."))
        self.gauge = wx.Gauge(self, range=100)
        self.gauge.SetHelpText(_("Progreso de la exportación actual."))
        sz_prog.Add(lbl_progreso_caption, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
        sz_prog.Add(self.txt_progreso, 0, wx.EXPAND | wx.ALL, 5)
        sz_prog.Add(self.gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
        sizer.Add(sz_prog, 0, wx.EXPAND | wx.ALL, 8)

        # ── Lista de capítulos (solo visible en modo "Por capítulos") ────
        box_caps = wx.StaticBox(self, label=_("Capítulos"))
        self.sz_caps = wx.StaticBoxSizer(box_caps, wx.VERTICAL)
        self.lista_capitulos = crear_lista(
            self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.LC_HRULES | wx.LC_VRULES,
            casillas=True,
        )
        self.lista_capitulos.InsertColumn(0, _("Nº"), width=50)
        self.lista_capitulos.InsertColumn(1, _("Título"), width=380)
        self.lista_capitulos.InsertColumn(2, _("Estado"), width=180)
        # No usar CheckListCtrlMixin.__init__ (deprecado en wxPython 4.2+):
        # basta con EnableCheckBoxes(True) sobre el ListCtrl.
        self.lista_capitulos.EnableCheckBoxes(True)
        self.lista_capitulos.SetHelpText(
            _("Capítulos del libro. Todos empiezan marcados para incluirse en la "
              "exportación; desmarca con Intro o Espacio los que no quieras "
              "(índice, dedicatoria, agradecimientos...). El estado de cada uno "
              "se actualiza durante la exportación por capítulos.")
        )
        self.lista_capitulos.Bind(wx.EVT_LIST_ITEM_CHECKED, self._al_marcar_capitulo)
        self.lista_capitulos.Bind(wx.EVT_LIST_ITEM_UNCHECKED, self._al_marcar_capitulo)
        self.sz_caps.Add(self.lista_capitulos, 1, wx.EXPAND | wx.ALL, 5)
        sizer.Add(self.sz_caps, 1, wx.EXPAND | wx.ALL, 8)

        self.SetSizer(sizer)

        # Orden de tabulación forzado explícitamente. Confirmado con el
        # Visor de voz de NVDA que, pese a construirse en este mismo orden,
        # el Tab nativo saltaba directo de deslizador_volumen de vuelta a la
        # pestaña sin pasar por txt_libro/combo_voz/txt_progreso (los
        # TextCtrl de solo lectura) ni por lista_capitulos — ninguno
        # deshabilitado ni oculto en ese punto, así que no dependía de
        # nuestra propia lógica de habilitar/deshabilitar. Mismo remedio ya
        # usado en pestana_biblioteca.py (lista_libros.MoveAfterInTabOrder).
        self.btn_eliminar_libro.MoveAfterInTabOrder(self.txt_libro)
        self.btn_retomar_pendiente.MoveAfterInTabOrder(self.btn_eliminar_libro)
        self.combo_modo.MoveAfterInTabOrder(self.btn_retomar_pendiente)
        self.combo_voz.MoveAfterInTabOrder(self.combo_modo)
        self.btn_escuchar_voz.MoveAfterInTabOrder(self.combo_voz)
        self.btn_calcular.MoveAfterInTabOrder(self.btn_escuchar_voz)
        self.btn_iniciar.MoveAfterInTabOrder(self.btn_calcular)
        self.btn_abortar.MoveAfterInTabOrder(self.btn_iniciar)
        self.btn_abrir_carpeta.MoveAfterInTabOrder(self.btn_abortar)
        self.deslizador_velocidad.MoveAfterInTabOrder(self.btn_abrir_carpeta)
        self.deslizador_volumen.MoveAfterInTabOrder(self.deslizador_velocidad)
        self.txt_progreso.MoveAfterInTabOrder(self.deslizador_volumen)
        self.lista_capitulos.MoveAfterInTabOrder(self.txt_progreso)

        # Oculta por defecto: el modo inicial es "Libro completo".
        self.sz_caps.ShowItems(False)
        self.Layout()

    def _configurar_atajos(self):
        # Ctrl+O se gestiona a nivel de VentanaPrincipal (apertura universal
        # contextual) y llama a al_ctrl_o() desde allí — no se duplica aquí.
        pass

    # ------------------------------------------------------------------ #
    # Propiedades para Tab cíclico (usadas por ventana_principal.py)
    # ------------------------------------------------------------------ #

    @property
    def primer_control(self):
        return self.txt_libro

    @property
    def ultimo_control(self):
        return self.lista_capitulos if self.lista_capitulos.IsShown() else self.txt_progreso

    # ------------------------------------------------------------------ #
    # Habilitado / deshabilitado según haya libro cargado
    # ------------------------------------------------------------------ #

    def _controles_dependientes_de_libro(self):
        return (
            self.combo_modo,
            self.btn_calcular,
            self.btn_eliminar_libro,
            self.combo_voz,
            self.btn_escuchar_voz,
            self.btn_abrir_carpeta,
            self.deslizador_velocidad,
            self.deslizador_volumen,
            self.lista_capitulos,
        )

    def _deshabilitar_controles(self):
        for control in self._controles_dependientes_de_libro():
            control.Enable(False)
        self.btn_iniciar.Enable(False)

    def _habilitar_controles(self):
        for control in self._controles_dependientes_de_libro():
            control.Enable(True)
        # btn_iniciar se queda deshabilitado hasta calcular presupuesto.

    # ------------------------------------------------------------------ #
    # Carga de libro desde Biblioteca (único punto de entrada)
    # ------------------------------------------------------------------ #

    def cargar_libro(self, datos_libro: dict):
        """
        Único punto de entrada de esta pestaña. Lo llama la pestaña
        Biblioteca desde «Enviar a Creador de Audiolibros» con un dict
        con, al menos: id, titulo, autor, formato, ruta_archivo.
        """
        self.libro_actual = datos_libro
        self._ultima_carpeta = None
        titulo = datos_libro.get("titulo", _("(sin título)"))
        autor = datos_libro.get("autor", "")
        formato = datos_libro.get("formato", "").upper()

        descripcion = f"{titulo}" + (f" — {autor}" if autor else "") + (f" ({formato})" if formato else "")
        self.txt_libro.SetValue(descripcion)

        self._habilitar_controles()
        self.btn_iniciar.Enable(False)
        self._resultado_presupuesto = None
        self._calculando = False
        self._exportando = False
        self.gauge.SetValue(0)
        self.txt_progreso.SetValue(_("Sin exportación en curso."))

        self._poblar_lista_capitulos([])
        self.Layout()

        self._comprobar_exportacion_pendiente()

        # Anuncio inmediato: sin esto, cargar un libro desde Biblioteca era
        # silencioso para el lector de pantalla — el título quedaba escrito
        # en el campo, pero nadie lo verbalizaba hasta que el usuario lo
        # encontrara a mano.
        mensaje = _("Libro cargado en el Creador de Audiolibros: {descripcion}").format(descripcion=descripcion)
        if self._pendiente_actual:
            mensaje += " " + _("Hay una exportación pendiente de completar para este libro.")
        self._anunciar(mensaje)

    def _comprobar_exportacion_pendiente(self):
        """
        Comprueba si el libro recién cargado tiene una exportación a medias
        (registrada al detenerse por falta de cuota o un corte de conexión)
        y muestra el botón "Retomar exportación pendiente" si la hay.
        """
        self._pendiente_actual = None
        self.btn_retomar_pendiente.Hide()
        self.btn_retomar_pendiente.Enable(False)
        try:
            gestor = self._obtener_gestor_biblioteca()
            pendientes = gestor.obtener_exportaciones_pendientes(self.libro_actual["id"])
            if pendientes:
                self._pendiente_actual = pendientes[0]
                self.btn_retomar_pendiente.Show()
                self.btn_retomar_pendiente.Enable(True)
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al comprobar exportaciones pendientes")
        self.Layout()

    # ------------------------------------------------------------------ #
    # Retomar una exportación pendiente (cuota agotada o corte de conexión)
    # ------------------------------------------------------------------ #

    def al_retomar_exportacion(self, evento=None):
        if not self._pendiente_actual or not self.libro_actual:
            return
        if self._exportando or self._calculando:
            self._anunciar(_("Ya hay una operación en curso."))
            return
        if not self.voz_actual:
            reproducir(ERROR)
            self._anunciar(_("Elige una voz favorita antes de retomar la exportación."))
            return

        pendiente = self._pendiente_actual
        modo = pendiente["modo"]

        if modo == "capitulos":
            self.combo_modo.SetSelection(1)
            self.sz_caps.ShowItems(True)
            self.Layout()
            capitulo_pendiente = pendiente["capitulo_pendiente"] or 0
            self._anunciar(_("Cargando capítulos para retomar la exportación..."))
            self._cargar_titulos_capitulos(
                al_terminar=lambda: self._preparar_checkboxes_retomar(capitulo_pendiente)
            )
        elif modo == "completo":
            self._retomar_exportacion_completa(pendiente)
        else:
            logger.warning("[PestanaCreadorAudiolibros] Modo de pendiente desconocido: %s", modo)

    def _preparar_checkboxes_retomar(self, capitulo_pendiente: int):
        """
        Tras recargar los títulos de capítulos para retomar una exportación,
        desmarca (excluye) los que ya se generaron en el intento anterior —
        su índice de libro es menor que `capitulo_pendiente`, guardado como
        posición REAL del libro, no de una lista filtrada — y los marca como
        "Completado (ya existe)" para que quede claro que no se van a
        regrabar. El resto queda marcado, listo para "Calcular presupuesto"
        e "Iniciar exportación" como una exportación normal.
        """
        self._poblando_capitulos = True
        try:
            for i in range(self.lista_capitulos.GetItemCount()):
                if i < capitulo_pendiente:
                    self.lista_capitulos.CheckItem(i, False)
                    self.lista_capitulos.SetItem(i, 2, _("Completado (ya existe)"))
                else:
                    self.lista_capitulos.CheckItem(i, True)
                    self.lista_capitulos.SetItem(i, 2, _(self.ESTADO_PENDIENTE))
        finally:
            self._poblando_capitulos = False
        self._anunciar(
            _("Capítulos cargados. Los primeros {n} ya estaban completados y "
              "quedan excluidos. Pulsa Calcular presupuesto para continuar con el resto.").format(
                n=capitulo_pendiente
            )
        )

    def _retomar_exportacion_completa(self, pendiente):
        formato = self.libro_actual.get("formato", "")
        if formato not in ("epub", "pdf"):
            reproducir(ERROR)
            self._anunciar(_("El Creador de Audiolibros no admite el formato «{formato}».").format(formato=formato))
            return

        self.combo_modo.SetSelection(0)
        self.sz_caps.ShowItems(False)
        self.Layout()

        self._calculando = True
        self.btn_retomar_pendiente.Enable(False)
        self.txt_progreso.SetValue(_("Preparando la continuación de la exportación..."))
        self._anunciar(_("Preparando la continuación de la exportación..."))

        threading.Thread(
            target=self._hilo_retomar_completo,
            args=(pendiente,),
            daemon=True,
        ).start()

    def _hilo_retomar_completo(self, pendiente):
        try:
            ruta_archivo = self.libro_actual["ruta_archivo"]
            formato = self.libro_actual.get("formato", "")
            troceador = self._obtener_troceador(formato)
            troceador.cargar(ruta_archivo)
            texto_completo, fronteras = troceador.extraer_texto_completo_con_fronteras()

            punto_corte = pendiente["punto_corte"] or 0
            texto_restante = texto_completo[punto_corte:]
            # Las fronteras de capítulo del texto original ya no valen tal
            # cual para el texto recortado: se recalculan en relativo, solo
            # con las que caen dentro del tramo que queda por generar.
            fronteras_restantes = [f - punto_corte for f in fronteras if f >= punto_corte]

            if not texto_restante.strip():
                wx.CallAfter(self._al_error_presupuesto, "No queda texto pendiente por generar.")
                return

            numero_parte = self._siguiente_numero_parte(pendiente)
            wx.CallAfter(
                self._arrancar_retomar_completo,
                texto_restante, fronteras_restantes, numero_parte, punto_corte,
            )
        except Exception as e:
            logger.exception("[PestanaCreadorAudiolibros] Error al preparar la continuación")
            wx.CallAfter(self._al_error_presupuesto, str(e))

    def _siguiente_numero_parte(self, pendiente) -> int:
        """
        Calcula el número de parte para la continuación mirando qué archivos
        "(parte N...)" ya existen en la carpeta del libro — más robusto que
        llevar la cuenta en la base de datos, porque no depende de que se
        haya registrado bien cada intento anterior.
        """
        try:
            titulo_libro = self.libro_actual.get("titulo", "Audiolibro")
            from app.motor.grabador_audio import GrabadorAudio
            carpeta = GrabadorAudio().obtener_carpeta_audiolibro(
                titulo_libro, nombre_saga=self._obtener_nombre_saga()
            )
            maximo = 1
            if os.path.isdir(carpeta):
                for nombre in os.listdir(carpeta):
                    m = re.search(r"\(parte (\d+)", nombre)
                    if m:
                        maximo = max(maximo, int(m.group(1)))
            return maximo + 1
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al calcular el número de parte")
            return 2

    def _arrancar_retomar_completo(self, texto_restante, fronteras_restantes, numero_parte, base_offset):
        self._calculando = False
        self.btn_retomar_pendiente.Enable(True)

        resultado = {
            "modo_capitulos": False,
            "capitulos": None,
            "indices_originales": None,
            "texto_completo": texto_restante,
            "fronteras": fronteras_restantes,
            "numero_parte": numero_parte,
            "base_offset": base_offset,
            "proveedor_id": self.voz_actual.get("proveedor_id", "local"),
        }
        self._resultado_presupuesto = resultado

        velocidad = self.deslizador_velocidad.GetValue()
        volumen = self.deslizador_volumen.GetValue()
        mensaje = _("Continuando la exportación como parte {n}.").format(n=numero_parte)
        self.txt_progreso.SetValue(mensaje)
        self._anunciar(mensaje)
        self._arrancar_exportacion(self.voz_actual, velocidad, volumen, resultado)

    def al_eliminar_libro(self, evento=None):
        """
        Quita el libro actual de esta pestaña (por ejemplo, si se cargó el
        libro equivocado desde Biblioteca), sin tocar la Biblioteca ni el
        archivo original. No tiene efecto si hay una exportación en curso.
        """
        if self._exportando:
            self._anunciar(_("No se puede eliminar el libro mientras hay una exportación en curso."))
            return

        self.libro_actual = None
        self.voz_actual = None
        self._resultado_presupuesto = None
        self._calculando = False

        self.txt_libro.SetValue(
            _("Ningún libro cargado. Ve a Biblioteca (Ctrl+1) y usa "
              "«Enviar a Creador de Audiolibros» sobre el libro que quieras exportar.")
        )
        self.txt_progreso.SetValue(_("Sin exportación en curso."))
        self.gauge.SetValue(0)
        self._poblar_lista_capitulos([])
        self._pendiente_actual = None
        self.btn_retomar_pendiente.Hide()
        self.btn_retomar_pendiente.Enable(False)
        self._deshabilitar_controles()
        self.Layout()

        self._anunciar(_("Libro eliminado del Creador de Audiolibros."))

    def al_cambiar_voz(self, evento):
        idx = self.combo_voz.GetSelection()
        if idx == wx.NOT_FOUND or idx >= len(self._voces_disponibles):
            return
        self.voz_actual = self._voces_disponibles[idx]
        # El presupuesto ya calculado corresponde a la voz anterior (proveedor
        # distinto = cuota y coste distintos) — hay que recalcular.
        self._resultado_presupuesto = None
        self.btn_iniciar.Enable(False)

    def al_escuchar_voz(self, evento=None):
        """
        Preescucha (Alt+P) de la voz elegida en combo_voz, a la velocidad y
        volumen configurados en esta pestaña — para poder comprobar cómo
        suena antes de lanzar una exportación larga.
        """
        if not self.voz_actual:
            reproducir(ERROR)
            self._anunciar(_("No hay ninguna voz favorita seleccionada para escuchar."))
            return

        if self._reproductor_preescucha is None:
            from app.motor.reproductor_voz import ReproductorVoz
            self._reproductor_preescucha = ReproductorVoz()

        if self._reproductor_preescucha.obtener_estado() == "reproduciendo":
            self._reproductor_preescucha.detener()
            self.btn_escuchar_voz.SetLabel(_("Escuchar muestra (Alt+P)"))
            return

        nombre = self.voz_actual.get("nombre", "")
        try:
            self._reproductor_preescucha.fijar_voz(self.voz_actual)
            self._reproductor_preescucha.fijar_velocidad(self.deslizador_velocidad.GetValue())
            self._reproductor_preescucha.fijar_volumen(self.deslizador_volumen.GetValue())
            texto = _("Hola, mi nombre es {nombre}. Esta es una muestra de voz para el audiolibro.").format(
                nombre=nombre
            )
            self.btn_escuchar_voz.SetLabel(_("Detener preescucha (Alt+P)"))
            self._reproductor_preescucha.cargar_texto(texto, callback_completado=self._al_terminar_preescucha)
        except Exception as e:
            self.btn_escuchar_voz.SetLabel(_("Escuchar muestra (Alt+P)"))
            reproducir(ERROR)
            logger.exception("[PestanaCreadorAudiolibros] Error en la preescucha de voz")
            self._anunciar(_("Error al reproducir la muestra: {error}").format(error=e))

    def _al_terminar_preescucha(self):
        wx.CallAfter(self.btn_escuchar_voz.SetLabel, _("Escuchar muestra (Alt+P)"))

    def al_ctrl_o(self, evento=None):
        """
        Ctrl+O contextual en esta pestaña: nunca abre un selector propio.
        Esta pestaña solo trabaja con libros ya indexados en la Biblioteca
        (sección 3.1 de la planificación), así que se limita a indicar por
        voz el camino correcto, sin duplicar el buscador ya existente allí.
        """
        self._anunciar(
            _("Esta pestaña solo trabaja con libros de la Biblioteca. "
              "Ve a Biblioteca con Ctrl+1 y usa «Enviar a Creador de Audiolibros» "
              "sobre el libro que quieras exportar.")
        )

    # ------------------------------------------------------------------ #
    # Modo de exportación: muestra/oculta la lista de capítulos
    # ------------------------------------------------------------------ #

    def al_cambiar_modo(self, evento):
        por_capitulos = self.combo_modo.GetSelection() == 1
        self.sz_caps.ShowItems(por_capitulos)
        # El presupuesto ya calculado corresponde al modo anterior — hay que
        # recalcular antes de poder exportar con el modo nuevo.
        self._resultado_presupuesto = None
        self.btn_iniciar.Enable(False)
        if por_capitulos:
            # Se muestran los títulos de los capítulos de inmediato, sin
            # esperar a "Calcular presupuesto" — antes la lista se quedaba
            # vacía hasta calcular el presupuesto, lo que parecía un fallo.
            self._cargar_titulos_capitulos()
        else:
            self._poblar_lista_capitulos([])
        self.Layout()

    @staticmethod
    def _obtener_troceador(formato: str):
        """
        Instancia el troceador adecuado según el formato del libro.
        TroceadorEpub y TroceadorPdf comparten la misma interfaz pública
        (cargar / extraer_capitulos_texto / extraer_texto_completo_con_fronteras),
        así que el resto del código no necesita distinguir el formato.
        """
        if formato == "pdf":
            from app.motor.troceador_pdf import TroceadorPdf
            return TroceadorPdf()
        from app.motor.troceador_epub import TroceadorEpub
        return TroceadorEpub()

    def _cargar_titulos_capitulos(self, al_terminar=None):
        formato = self.libro_actual.get("formato", "") if self.libro_actual else ""
        if not self.libro_actual or formato not in ("epub", "pdf"):
            return
        ruta_archivo = self.libro_actual["ruta_archivo"]
        threading.Thread(
            target=self._hilo_cargar_titulos_capitulos,
            args=(ruta_archivo, formato, al_terminar),
            daemon=True,
        ).start()

    def _hilo_cargar_titulos_capitulos(self, ruta_archivo, formato, al_terminar=None):
        try:
            troceador = self._obtener_troceador(formato)
            troceador.cargar(ruta_archivo)
            capitulos = troceador.extraer_capitulos_texto()
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al cargar títulos de capítulos")
            return
        wx.CallAfter(self._poblar_lista_capitulos, capitulos)
        if al_terminar:
            wx.CallAfter(al_terminar)

    # ------------------------------------------------------------------ #
    # Lista de capítulos: inserción masiva protegida y actualización silenciosa
    # ------------------------------------------------------------------ #

    def _poblar_lista_capitulos(self, capitulos: list):
        """
        capitulos: lista de tuplas (titulo_capitulo, texto_capitulo) o dicts
        con clave "titulo". Inserción protegida con Freeze()/Thaw() para no
        parpadear ni saturar a NVDA con una fila por evento. Todas las filas
        empiezan marcadas (incluidas en la exportación) — CheckItem() aquí
        dispara el mismo evento que un marcado manual, así que se protege
        con _poblando_capitulos, igual que el candado ya usado en
        selector_voz_compartido.py para el mismo problema con favoritas.
        """
        self.lista_capitulos.Freeze()
        self._poblando_capitulos = True
        try:
            self.lista_capitulos.DeleteAllItems()
            for i, capitulo in enumerate(capitulos):
                titulo_cap = capitulo[0] if isinstance(capitulo, tuple) else capitulo.get("titulo", "")
                pos = self.lista_capitulos.InsertItem(i, str(i + 1))
                self.lista_capitulos.SetItem(pos, 1, titulo_cap)
                self.lista_capitulos.SetItem(pos, 2, _(self.ESTADO_PENDIENTE))
                self.lista_capitulos.CheckItem(pos, True)
        finally:
            self.lista_capitulos.Thaw()
            self._poblando_capitulos = False

    def _al_marcar_capitulo(self, evento):
        if self._poblando_capitulos:
            return
        # Incluir/excluir un capítulo invalida el presupuesto ya calculado
        # (cambia el total de caracteres a exportar).
        self._resultado_presupuesto = None
        self.btn_iniciar.Enable(False)

    def _actualizar_estado_capitulo(self, indice: int, estado: str):
        """
        Actualiza solo la celda de estado de una fila ya insertada.
        SetItem() no mueve el foco ni la selección: no dispara un evento de
        accesibilidad por cada actualización, así que el progreso en
        segundo plano no satura a NVDA con anuncios repetidos. El progreso
        audible pasa por wx.Gauge y anuncios de hito, no por esta lista.
        """
        if 0 <= indice < self.lista_capitulos.GetItemCount():
            self.lista_capitulos.SetItem(indice, 2, estado)

    # ------------------------------------------------------------------ #
    # Velocidad / volumen: pasos de 1 (flechas) y 5 (RePág/AvPág)
    # ------------------------------------------------------------------ #

    def _al_cambiar_velocidad(self, evento):
        pass  # El valor se lee directamente del deslizador al exportar.

    def _al_cambiar_volumen(self, evento):
        pass  # El valor se lee directamente del deslizador al exportar.

    def _al_tecla_velocidad(self, evento):
        self._aplicar_salto_slider(evento, self.deslizador_velocidad)

    def _al_tecla_volumen(self, evento):
        self._aplicar_salto_slider(evento, self.deslizador_volumen)

    def _aplicar_salto_slider(self, evento, slider):
        key = evento.GetKeyCode()
        if key in (wx.WXK_PAGEUP, wx.WXK_PAGEDOWN):
            delta = -5 if key == wx.WXK_PAGEUP else 5
            nuevo = max(slider.GetMin(), min(slider.GetMax(), slider.GetValue() + delta))
            slider.SetValue(nuevo)
        else:
            evento.Skip()

    # ------------------------------------------------------------------ #
    # Selector de voz: todas las favoritas de todos los proveedores,
    # incluidas las voces locales SAPI5 marcadas como favoritas en Ajustes
    # (comparten el mismo voces_favoritas.json que las de nube).
    # ------------------------------------------------------------------ #

    def _cargar_voz_por_defecto(self):
        self._recargar_voces_favoritas()

    def _recargar_voces_favoritas(self):
        """
        Repuebla combo_voz con las voces favoritas actuales. Se llama al
        crear la pestaña y cada vez que el usuario cambia sus favoritas en
        Ajustes (vía _notificar_pestanas en selector_voz_compartido.py y
        PanelSapi5), para que el selector nunca quede desactualizado.
        """
        try:
            self._voces_disponibles = self._buscar_voces_favoritas()
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al cargar voces favoritas")
            self._voces_disponibles = []

        seleccion_previa = self.voz_actual

        if not self._voces_disponibles:
            self.combo_voz.Set([_("Sin voces favoritas — marca alguna en Ajustes")])
            self.combo_voz.SetSelection(0)
            self.combo_voz.Enable(False)
            self.voz_actual = None
            return

        etiquetas = [
            "{nombre} ({proveedor})".format(
                nombre=voz.get("nombre", ""),
                proveedor=_NOMBRES_PROVEEDOR.get(voz.get("proveedor_id", ""), voz.get("proveedor_id", "")),
            )
            for voz in self._voces_disponibles
        ]
        self.combo_voz.Set(etiquetas)

        # Conserva la voz ya elegida si sigue estando entre las favoritas
        # (por ejemplo, tras desmarcar una favorita distinta en Ajustes).
        indice = 0
        if seleccion_previa:
            for i, voz in enumerate(self._voces_disponibles):
                if voz.get("id") == seleccion_previa.get("id") and voz.get("proveedor_id") == seleccion_previa.get("proveedor_id"):
                    indice = i
                    break

        self.combo_voz.SetSelection(indice)
        self.combo_voz.Enable(bool(self.libro_actual))
        self.voz_actual = self._voces_disponibles[indice]

    def _buscar_voces_favoritas(self):
        ruta_favs = ruta_config("voces_favoritas.json")
        if not os.path.exists(ruta_favs):
            return []
        with open(ruta_favs, "r", encoding="utf-8") as f:
            favoritos = json.load(f)
        if not favoritos:
            return []

        resultado = []

        from app.motor import progreso_arranque
        with progreso_arranque.medir("Creador: leyendo la caché de voces de nube"):
            from app.motor.cliente_nube_voces import GestorVoces
            todas = GestorVoces().obtener_todas_las_voces()
        for proveedor_id, voces in todas.items():
            for voz in voces:
                if voz.get("id") in favoritos:
                    entrada = dict(voz)
                    entrada["proveedor_id"] = proveedor_id
                    resultado.append(entrada)

        try:
            with progreso_arranque.medir("Creador: buscando voces locales SAPI5"):
                from app.servicios.cliente_voz_local import ClienteVozLocal
                for voz in ClienteVozLocal().obtener_voces():
                    if voz.get("id") in favoritos:
                        resultado.append(dict(voz))
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al cargar voces locales SAPI5")

        try:
            from app.servicios.cliente_sapi32_bridge import ClienteSapi32Bridge
            with progreso_arranque.medir("Creador: arrancando el puente de voces de 32 bits"):
                bridge = ClienteSapi32Bridge()
            if bridge.conectado:
                with progreso_arranque.medir("Creador: pidiendo la lista de voces de 32 bits"):
                    voces_32 = bridge.obtener_voces()
                for voz in voces_32:
                    if voz.get("id") in favoritos:
                        entrada = dict(voz)
                        entrada.setdefault("proveedor_id", "local_32")
                        resultado.append(entrada)
                with progreso_arranque.medir("Creador: cerrando el puente de voces de 32 bits"):
                    bridge.cerrar()
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al cargar voces locales SAPI5 de 32 bits")

        return resultado

    # ------------------------------------------------------------------ #
    # Cálculo de presupuesto (hilo de fondo — extracción + conteo silencioso)
    # ------------------------------------------------------------------ #

    def al_calcular_presupuesto(self, evento):
        if not self.libro_actual or self._calculando or self._exportando:
            return

        formato = self.libro_actual.get("formato", "")
        if formato not in ("epub", "pdf"):
            reproducir(ERROR)
            self._anunciar(
                _("El Creador de Audiolibros no admite el formato «{formato}».").format(formato=formato)
            )
            return

        self._calculando = True
        self._resultado_presupuesto = None
        self.btn_iniciar.Enable(False)
        self.btn_calcular.Enable(False)
        self.combo_modo.Enable(False)
        self.txt_progreso.SetValue(_("Calculando presupuesto..."))
        self._anunciar(_("Calculando presupuesto..."))

        ruta_archivo = self.libro_actual["ruta_archivo"]
        modo_capitulos = self.combo_modo.GetSelection() == 1
        voz = self.voz_actual or {"proveedor_id": "local", "nombre": _("Voz local (SAPI5)")}
        proveedor_id = voz.get("proveedor_id", "local")

        indices_incluidos = None
        if modo_capitulos:
            # Se lee el estado de las casillas en el hilo principal — el
            # ListCtrl no es accesible desde el hilo de fondo. Los capítulos
            # sin marcar (índice, agradecimientos, dedicatoria...) quedan
            # fuera del presupuesto y de la exportación.
            indices_incluidos = [
                i for i in range(self.lista_capitulos.GetItemCount())
                if self.lista_capitulos.IsItemChecked(i)
            ]
            if not indices_incluidos:
                self._calculando = False
                self.btn_calcular.Enable(True)
                self.combo_modo.Enable(True)
                reproducir(ERROR)
                self._anunciar(
                    _("No has incluido ningún capítulo. Marca al menos uno para calcular el presupuesto.")
                )
                return

        threading.Thread(
            target=self._hilo_calcular_presupuesto,
            args=(ruta_archivo, formato, modo_capitulos, proveedor_id, indices_incluidos),
            daemon=True,
        ).start()

    def _hilo_calcular_presupuesto(self, ruta_archivo, formato, modo_capitulos, proveedor_id, indices_incluidos):
        try:
            from app.motor.grabador_audio import GrabadorAudio

            troceador = self._obtener_troceador(formato)
            troceador.cargar(ruta_archivo)

            if modo_capitulos:
                capitulos_todos = troceador.extraer_capitulos_texto()
                # Filtra a solo los capítulos que el usuario dejó marcados en
                # la lista, conservando la correspondencia de índices con las
                # filas visibles (mismo orden de extracción usado para
                # mostrar los títulos al cambiar de modo).
                capitulos = [
                    capitulos_todos[i] for i in indices_incluidos if i < len(capitulos_todos)
                ]
                texto_completo = None
                fronteras = None
                texto_para_contar = "".join(texto for _titulo, texto in capitulos)
            else:
                capitulos = None
                texto_completo, fronteras = troceador.extraer_texto_completo_con_fronteras()
                texto_para_contar = texto_completo

            presupuesto = GrabadorAudio().calcular_presupuesto(texto_para_contar, proveedor_id)
        except Exception as e:
            logger.exception("[PestanaCreadorAudiolibros] Error al calcular presupuesto")
            wx.CallAfter(self._al_error_presupuesto, str(e))
            return

        resultado = {
            "modo_capitulos": modo_capitulos,
            "capitulos": capitulos,
            "indices_originales": indices_incluidos,
            "texto_completo": texto_completo,
            "fronteras": fronteras,
            "presupuesto": presupuesto,
            "proveedor_id": proveedor_id,
        }
        wx.CallAfter(self._al_presupuesto_calculado, resultado)

    def _al_presupuesto_calculado(self, resultado: dict):
        self._calculando = False
        self._resultado_presupuesto = resultado
        self.btn_calcular.Enable(True)
        self.combo_modo.Enable(True)

        if resultado["modo_capitulos"]:
            # No se repuebla la lista (ya se cargó al cambiar de modo): así
            # se conservan las casillas tal cual las dejó el usuario. Solo se
            # marcan como "Excluido" los capítulos que quedaron fuera.
            incluidos = set(resultado["indices_originales"])
            for i in range(self.lista_capitulos.GetItemCount()):
                if i not in incluidos:
                    self.lista_capitulos.SetItem(i, 2, _("Excluido (no se exportará)"))
                else:
                    self.lista_capitulos.SetItem(i, 2, _(self.ESTADO_PENDIENTE))

        presupuesto = resultado["presupuesto"]
        caracteres = presupuesto["caracteres"]
        cabe = presupuesto["cabe_en_cuota"]
        estado_cuota = (
            _("cabe en la cuota actual") if cabe
            else _("NO cabe en la cuota actual del proveedor elegido")
        )
        mensaje = _("Presupuesto calculado: {caracteres} caracteres. Estado: {estado}.").format(
            caracteres=caracteres, estado=estado_cuota
        )

        try:
            from app.motor.control_cuota import ControlCuota
            coste, es_aproximado = ControlCuota().estimar_coste_dolares(resultado["proveedor_id"], caracteres)
            if coste is not None and es_aproximado and coste > 0:
                mensaje += " " + _(
                    "Coste estimado con tarifa de referencia: unos {coste} dólares (puede no ser exacto)."
                ).format(coste=coste)
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al estimar el coste del presupuesto")

        mensaje += f" {self._estimar_duracion_texto(caracteres)}"

        self.txt_progreso.SetValue(mensaje)
        self._anunciar(mensaje)
        self.btn_iniciar.Enable(True)

    # Caracteres por minuto a velocidad normal (posición 50 del deslizador),
    # basado en un ritmo de lectura en voz alta habitual (~150 palabras por
    # minuto, ~6 caracteres por palabra con espacios).
    _CARACTERES_POR_MINUTO_BASE = 900

    def _estimar_duracion_texto(self, caracteres: int) -> str:
        """
        Estima cuánto durará el audio final (y, a la vez, aproximadamente
        cuánto tardará en generarse con voces locales) a partir del volumen
        de caracteres y la velocidad del deslizador. Con voces de nube el
        tiempo de generación real depende además de la latencia de cada API,
        así que esta cifra es la duración del AUDIO, no un cronómetro exacto
        de la exportación.
        """
        v = self.deslizador_velocidad.GetValue()
        multiplicador = 1 + (v - 50) * 0.016
        cpm = self._CARACTERES_POR_MINUTO_BASE * max(0.2, multiplicador)
        minutos_totales = caracteres / cpm if cpm > 0 else 0

        horas = int(minutos_totales // 60)
        minutos = int(round(minutos_totales % 60))
        if minutos == 60:
            horas += 1
            minutos = 0

        if horas > 0:
            duracion = _("{h} h {min} min").format(h=horas, min=minutos)
        else:
            duracion = _("{min} min").format(min=minutos)

        return _("Duración estimada del audio: {duracion}.").format(duracion=duracion)

    def _al_error_presupuesto(self, error: str):
        self._calculando = False
        self.btn_calcular.Enable(True)
        self.combo_modo.Enable(True)
        reproducir(ERROR)
        mensaje = _("Error al calcular presupuesto: {error}").format(error=error)
        self.txt_progreso.SetValue(mensaje)
        self._anunciar(mensaje)

    # ------------------------------------------------------------------ #
    # Exportación (hilo de fondo — un único hilo de exportación a la vez)
    # ------------------------------------------------------------------ #

    def al_iniciar_exportacion(self, evento):
        if not self.libro_actual or self._exportando:
            return
        if not self._resultado_presupuesto:
            self._anunciar(_("Calcula el presupuesto antes de iniciar la exportación."))
            return

        resultado = self._resultado_presupuesto
        voz = self.voz_actual or {"proveedor_id": "local", "nombre": _("Voz local (SAPI5)")}
        velocidad = self.deslizador_velocidad.GetValue()
        volumen = self.deslizador_volumen.GetValue()

        if not resultado["presupuesto"]["cabe_en_cuota"]:
            self._abrir_dialogo_proveedor_alternativo(resultado, voz, velocidad, volumen)
            return

        self._arrancar_exportacion(voz, velocidad, volumen, resultado)

    def _abrir_dialogo_proveedor_alternativo(self, resultado, voz_actual, velocidad, volumen):
        from app.interfaz.dialogo_proveedor_alternativo import DialogoProveedorAlternativo

        if resultado["modo_capitulos"]:
            texto_a_exportar = "".join(texto for _titulo, texto in resultado["capitulos"])
        else:
            texto_a_exportar = resultado["texto_completo"]

        nombre_proveedor_actual = DialogoProveedorAlternativo._NOMBRES_PROVEEDOR.get(
            voz_actual.get("proveedor_id", ""), voz_actual.get("proveedor_id", _("el proveedor actual"))
        )
        modo_libro_completo = not resultado["modo_capitulos"]

        dlg = DialogoProveedorAlternativo(
            self, texto_a_exportar, nombre_proveedor_actual,
            velocidad_actual=velocidad, modo_libro_completo=modo_libro_completo,
        )
        respuesta = dlg.ShowModal()

        if respuesta != wx.ID_OK or not dlg.accion:
            dlg.Destroy()
            self._anunciar(_("Exportación cancelada."))
            return

        # La velocidad ajustada dentro del diálogo se sincroniza de vuelta al
        # deslizador de esta pestaña — grabador_audio.py no lee el estado de
        # reproductor_voz.py, así que el ritmo corregido tiene que viajar
        # explícito hasta los métodos de exportación.
        self.deslizador_velocidad.SetValue(dlg.velocidad_elegida)
        velocidad_final = dlg.velocidad_elegida
        accion = dlg.accion

        if accion == "usar_alternativo":
            nueva_voz = dict(dlg.voz_elegida)
            nueva_voz["proveedor_id"] = dlg.proveedor_elegido
            dlg.Destroy()
            self._arrancar_exportacion(nueva_voz, velocidad_final, volumen, resultado)
        elif accion == "usar_local":
            # dlg.voz_elegida ya trae la voz local real elegida en el combo
            # del diálogo (con su id de verdad) — antes se mandaba un dict
            # genérico sin id, y GrabadorAudio no encontraba ninguna voz que
            # coincidiera con ese nombre, así que siempre acababa usando la
            # voz predeterminada del sistema sin que hubiera forma de elegir.
            voz_local = dict(dlg.voz_elegida) if dlg.voz_elegida else {
                "proveedor_id": "local", "nombre": _("Voz local (SAPI5)"),
            }
            voz_local.setdefault("proveedor_id", "local")
            dlg.Destroy()
            self._arrancar_exportacion(voz_local, velocidad_final, volumen, resultado)
        elif accion == "dividir":
            # El propio motor (grabador_audio.py) ya calcula el punto de
            # corte por cuota y guarda la parte pendiente — "dividir" solo
            # significa seguir adelante con el proveedor actual sin cambiar
            # de voz.
            dlg.Destroy()
            self._arrancar_exportacion(voz_actual, velocidad_final, volumen, resultado)
        else:
            dlg.Destroy()
            self._anunciar(_("Exportación cancelada."))

    def _arrancar_exportacion(self, voz, velocidad, volumen, resultado):
        from app.motor.grabador_audio import GrabadorAudio

        self._exportando = True
        self.btn_iniciar.Enable(False)
        self.btn_calcular.Enable(False)
        self.combo_modo.Enable(False)
        self.btn_abortar.Enable(True)
        self.gauge.SetValue(0)
        self.txt_progreso.SetValue(_("Iniciando exportación..."))
        # SetValue por sí solo no lo verbaliza NVDA si el foco no está en
        # este control — antes tocaba ir a mirar el cuadro para saber que
        # había arrancado. Con _anunciar se escucha de inmediato.
        self._anunciar(_("Iniciando exportación..."))
        self._ultimo_decimo_anunciado = -1
        reproducir(REC_START)

        self._grabador = GrabadorAudio(callback_progreso=self._callback_progreso_hilo)

        threading.Thread(
            target=self._ejecutar_exportacion,
            args=(voz, velocidad, volumen, resultado),
            daemon=True,
        ).start()

    def _obtener_nombre_saga(self):
        """
        Primera etiqueta de Biblioteca del libro actual, si tiene alguna —
        se usa como subcarpeta para agrupar automáticamente los libros de
        una misma saga en la carpeta de audiolibros exportados.
        """
        if not self.libro_actual or not self.libro_actual.get("id"):
            return None
        try:
            gestor = self._obtener_gestor_biblioteca()
            etiquetas = gestor.obtener_etiquetas_de_libro(self.libro_actual["id"])
            return etiquetas[0]["nombre"] if etiquetas else None
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] Error al obtener la saga del libro")
            return None

    def _ejecutar_exportacion(self, voz, velocidad, volumen, resultado):
        titulo_libro = self.libro_actual.get("titulo", "Audiolibro")
        proveedor = voz.get("proveedor_id", "local")
        nombre_saga = self._obtener_nombre_saga()
        try:
            if resultado["modo_capitulos"]:
                salida = self._grabador.exportar_audiolibro_por_capitulos(
                    resultado["capitulos"], voz, titulo_libro,
                    velocidad=velocidad, volumen=volumen, nombre_saga=nombre_saga,
                )
            else:
                salida = self._grabador.exportar_audiolibro_completo(
                    resultado["texto_completo"], resultado["fronteras"], voz, titulo_libro,
                    velocidad=velocidad, volumen=volumen, nombre_saga=nombre_saga,
                    numero_parte=resultado.get("numero_parte", 1),
                )
        except Exception as e:
            logger.exception("[PestanaCreadorAudiolibros] Error durante la exportación")
            wx.CallAfter(self._al_error_exportacion, str(e))
            return

        salida["modo_capitulos"] = resultado["modo_capitulos"]
        salida["proveedor"] = proveedor
        wx.CallAfter(self._al_terminar_exportacion, salida)

    def _callback_progreso_hilo(self, actual, total, etiqueta, nombre_voz):
        # Llamado desde el hilo de exportación — toda actualización de UI
        # pasa por wx.CallAfter, sin excepción.
        wx.CallAfter(self._actualizar_progreso_ui, actual, total, etiqueta)

    def _actualizar_progreso_ui(self, actual: int, total: int, etiqueta: str):
        pct = int((actual / total) * 100) if total > 0 else 0
        self.gauge.SetValue(pct)

        por_capitulos = self.lista_capitulos.IsShown()

        if por_capitulos and total > 1:
            # La exportación por capítulos ahora genera varios a la vez en
            # paralelo, así que "actual" es solo un contador de cuántos
            # llevan (no necesariamente en el mismo orden del libro) — la
            # fila a actualizar se busca por título, no por posición.
            self.txt_progreso.SetValue(
                _("Exportando: {actual} de {total} — {etiqueta}").format(
                    actual=actual, total=total, etiqueta=etiqueta
                )
            )
            fila = self._fila_por_titulo_capitulo(etiqueta)
            if fila is not None:
                self._actualizar_estado_capitulo(fila, _(self.ESTADO_COMPLETADO))
            # Solo se anuncia por voz y con tic sonoro un hito real: un
            # capítulo del libro terminado. El último capítulo generado NO
            # significa que la exportación ya terminó — todavía queda
            # cerrar archivos, registrar pendientes, etc. — así que se
            # avisa de que sigue en curso en vez de sonar a "ya está".
            if actual >= total:
                self._anunciar(
                    _("Último capítulo generado ({etiqueta}). Finalizando exportación...").format(
                        etiqueta=etiqueta
                    )
                )
            else:
                self._anunciar(
                    _("Capítulo completado ({actual} de {total}): {etiqueta}.").format(
                        actual=actual, total=total, etiqueta=etiqueta
                    )
                )
            reproducir(PROGRESS)
        elif not por_capitulos and total > 1:
            # Modo "libro completo": total aquí son los trozos internos en los
            # que se dividió el texto por límite del proveedor, no capítulos
            # reales — es ruido de implementación, así que no se anuncia por
            # cada trozo ni se actualiza el texto de estado con esa cifra.
            # En su lugar se anuncia el progreso real por hitos de 10%, igual
            # que el modo por capítulos anuncia por hito de capítulo.
            decimo_actual = pct // 10
            if decimo_actual > self._ultimo_decimo_anunciado:
                self._ultimo_decimo_anunciado = decimo_actual
                if decimo_actual >= 10:
                    # Llegar al último trozo generado no es lo mismo que
                    # terminar: todavía falta cerrar el archivo final. Antes
                    # esto decía "al 100%" y sonaba a que ya estaba, cuando
                    # en realidad tocaba esperar en silencio a la campanita.
                    mensaje = _("Último bloque generado. Finalizando exportación...")
                    self.txt_progreso.SetValue(mensaje)
                    self._anunciar(mensaje)
                    reproducir(PROGRESS)
                elif decimo_actual > 0:
                    mensaje = _("Exportación al {pct}%.").format(pct=decimo_actual * 10)
                    self.txt_progreso.SetValue(mensaje)
                    self._anunciar(mensaje)
                    reproducir(PROGRESS)

    def _al_terminar_exportacion(self, salida: dict):
        self._exportando = False
        self.btn_iniciar.Enable(True)
        self.btn_calcular.Enable(True)
        self.combo_modo.Enable(True)
        self.btn_abortar.Enable(False)
        self.gauge.SetValue(100)

        if salida.get("carpeta_destino"):
            self._ultima_carpeta = salida["carpeta_destino"]

        errores = salida.get("errores", [])
        if errores:
            logger.warning(
                "[PestanaCreadorAudiolibros] Errores durante la exportación: %s", errores
            )

        if salida["modo_capitulos"]:
            self._finalizar_exportacion_capitulos(salida)
        else:
            self._finalizar_exportacion_completa(salida)

    def _fila_por_titulo_capitulo(self, titulo: str):
        """
        Busca en lista_capitulos la fila cuyo título (columna 1) coincide
        con `titulo`. Se usa para el progreso en vivo de la exportación por
        capítulos, ahora en paralelo — el orden de finalización ya no
        corresponde a la posición en el libro, así que no se puede asumir
        por índice como antes. Devuelve None si no encuentra coincidencia
        (no debería pasar en uso normal; se ignora sin romper la UI).
        """
        for i in range(self.lista_capitulos.GetItemCount()):
            if self.lista_capitulos.GetItemText(i, 1) == titulo:
                return i
        return None

    def _fila_real_capitulo(self, indice_filtrado: int) -> int:
        """
        Traduce un índice dentro de la lista de capítulos EXPORTADOS
        (solo los marcados) a la fila real de lista_capitulos, que muestra
        también los excluidos. Sin esta traducción, el estado se pintaba en
        la fila equivocada en cuanto había algún capítulo desmarcado antes.
        """
        indices_originales = (self._resultado_presupuesto or {}).get("indices_originales")
        if indices_originales and 0 <= indice_filtrado < len(indices_originales):
            return indices_originales[indice_filtrado]
        return indice_filtrado

    def _finalizar_exportacion_capitulos(self, salida: dict):
        estados = salida.get("capitulos", [])
        for c in estados:
            estado_visual = _(self.ESTADO_COMPLETADO) if c["estado"] == "completado" else _(self.ESTADO_SIN_CUOTA)
            self._actualizar_estado_capitulo(self._fila_real_capitulo(c["indice"]), estado_visual)

        pendientes = [c for c in estados if c["estado"] != "completado"]
        completados = len(estados) - len(pendientes)
        total = len(estados)

        if pendientes:
            # Se guarda la fila REAL del libro (no la posición dentro de la
            # lista filtrada de esta sesión) — así retomar más tarde no
            # depende de recordar qué capítulos estaban marcados/desmarcados
            # cuando se exportó por última vez.
            fila_real_pendiente = self._fila_real_capitulo(pendientes[0]["indice"])
            self._registrar_pendiente_capitulos(fila_real_pendiente, salida.get("proveedor", "local"))
            if salida.get("abortada"):
                mensaje = _(
                    "Exportación cancelada. "
                    "{completados} de {total} capítulos completados. Queda registrado como pendiente."
                ).format(completados=completados, total=total)
                reproducir(CLEAR)
            else:
                mensaje = _(
                    "Exportación detenida por falta de cuota. "
                    "{completados} de {total} capítulos completados. Queda registrado como pendiente."
                ).format(completados=completados, total=total)
                reproducir(ERROR)
        else:
            self._limpiar_pendientes_de_libro()
            mensaje = _("Exportación finalizada. {total} capítulos completados.").format(total=total)
            reproducir(SUCCESS)

        self.txt_progreso.SetValue(mensaje)
        self._anunciar(mensaje)

    def _finalizar_exportacion_completa(self, salida: dict):
        if salida.get("completo"):
            self._limpiar_pendientes_de_libro()
            mensaje = _("Exportación del libro completo finalizada.")
            reproducir(SUCCESS)
        elif salida.get("abortada"):
            self._registrar_pendiente_completo(salida)
            mensaje = _(
                "Exportación cancelada. Se guardó una parte pendiente para "
                "retomar más tarde."
            )
            reproducir(CLEAR)
        else:
            self._registrar_pendiente_completo(salida)
            mensaje = _(
                "Exportación detenida por falta de cuota. Se guardó una parte "
                "pendiente para retomar más tarde."
            )
            reproducir(ERROR)

        self.txt_progreso.SetValue(mensaje)
        self._anunciar(mensaje)

    def _al_error_exportacion(self, error: str):
        self._exportando = False
        self.btn_iniciar.Enable(True)
        self.btn_calcular.Enable(True)
        self.combo_modo.Enable(True)
        self.btn_abortar.Enable(False)
        reproducir(ERROR)
        mensaje = _("Error durante la exportación: {error}").format(error=error)
        self.txt_progreso.SetValue(mensaje)
        self._anunciar(mensaje)

    def al_abortar_exportacion(self, evento):
        if self._grabador:
            self._grabador.abortar()
        self.btn_abortar.Enable(False)
        self.txt_progreso.SetValue(_("Cancelando exportación..."))
        # El hilo en curso detecta el aborto en el siguiente punto de control
        # (frontera de capítulo o de trozo interno) y termina llamando a
        # _al_terminar_exportacion, que registra el pendiente si quedó algo
        # sin generar.

    def al_abrir_carpeta(self, evento=None):
        """Abre en el Explorador la carpeta de audiolibros del libro actual."""
        from app.motor.grabador_audio import GrabadorAudio, CARPETA_RAIZ_GRABACIONES

        carpeta = self._ultima_carpeta
        if not carpeta or not os.path.exists(carpeta):
            titulo = self.libro_actual.get("titulo", "Audiolibro") if self.libro_actual else "Audiolibro"
            carpeta = GrabadorAudio().obtener_carpeta_audiolibro(titulo, nombre_saga=self._obtener_nombre_saga())
        if not os.path.exists(carpeta):
            carpeta = CARPETA_RAIZ_GRABACIONES

        os.makedirs(carpeta, exist_ok=True)
        reproducir(OPEN_FOLDER)
        ruta_abs = os.path.abspath(carpeta)
        try:
            subprocess.Popen(['explorer', ruta_abs])
        except Exception:
            try:
                from app.motor.abrir_con_sistema import abrir_con_sistema
                abrir_con_sistema(ruta_abs)
            except Exception as e:
                reproducir(ERROR)
                logger.exception("[PestanaCreadorAudiolibros] No se pudo abrir la carpeta")
                self._anunciar(_("No se pudo abrir la carpeta: {error}").format(error=e))

    # ------------------------------------------------------------------ #
    # Persistencia de exportaciones pendientes en biblioteca.db
    # ------------------------------------------------------------------ #

    def _obtener_gestor_biblioteca(self):
        if self._gestor_biblioteca is None:
            from app.motor.gestor_biblioteca import GestorBiblioteca
            self._gestor_biblioteca = GestorBiblioteca()
        return self._gestor_biblioteca

    def _limpiar_pendientes_de_libro(self):
        try:
            gestor = self._obtener_gestor_biblioteca()
            gestor.eliminar_exportaciones_pendientes_de_libro(self.libro_actual["id"])
        except Exception:
            logger.exception("[PestanaCreadorAudiolibros] No se pudo limpiar pendientes del libro")

    def _registrar_pendiente_capitulos(self, indice_capitulo_pendiente: int, proveedor: str):
        try:
            gestor = self._obtener_gestor_biblioteca()
            id_libro = self.libro_actual["id"]
            gestor.eliminar_exportaciones_pendientes_de_libro(id_libro)
            gestor.registrar_exportacion_pendiente(
                id_libro=id_libro,
                modo="capitulos",
                proveedor=proveedor,
                capitulo_pendiente=indice_capitulo_pendiente,
            )
        except Exception:
            logger.exception(
                "[PestanaCreadorAudiolibros] No se pudo registrar el pendiente por capítulos"
            )

    def _registrar_pendiente_completo(self, salida: dict):
        try:
            gestor = self._obtener_gestor_biblioteca()
            id_libro = self.libro_actual["id"]
            gestor.eliminar_exportaciones_pendientes_de_libro(id_libro)
            archivos = salida.get("archivos_generados") or []
            # Si esta exportación ya era la continuación de una anterior, el
            # punto_corte que devuelve GrabadorAudio es relativo al texto
            # RECORTADO que se le pasó (desde el punto de corte anterior),
            # no al libro completo — hay que sumarle el punto de partida de
            # esta tanda para que una futura reanudación corte en el sitio
            # correcto sobre el texto original.
            base = (self._resultado_presupuesto or {}).get("base_offset", 0) or 0
            punto_corte_relativo = salida.get("punto_corte")
            punto_corte_absoluto = (
                base + punto_corte_relativo if punto_corte_relativo is not None else None
            )
            gestor.registrar_exportacion_pendiente(
                id_libro=id_libro,
                modo="completo",
                proveedor=salida.get("proveedor", "local"),
                punto_corte=punto_corte_absoluto,
                ruta_parcial=archivos[0] if archivos else None,
            )
        except Exception:
            logger.exception(
                "[PestanaCreadorAudiolibros] No se pudo registrar el pendiente del libro completo"
            )

    # ------------------------------------------------------------------ #
    # Anuncios de accesibilidad — accessible_output3, sin mover el foco
    # ------------------------------------------------------------------ #

    def _anunciar(self, texto):
        voz.hablar(texto)
# ANCLAJE_FIN: PESTANA_CREADOR_AUDIOLIBROS
