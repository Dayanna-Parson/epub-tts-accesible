# ANCLAJE_INICIO: CLIENTE_VOZ_MAC
"""
cliente_voz_mac.py
──────────────────
Motor de voz local para macOS con el comando «say», que viene con el sistema.

Usa las mismas voces que VoiceOver, incluidas las mejoradas y prémium que se
descargan en Ajustes del Sistema → Accesibilidad → Contenido leído. No añade
ninguna dependencia: «say» es parte de macOS.

Implementa la misma interfaz pública que ClienteSapi5 (Windows), así que el
reproductor, el grabador y los selectores de voz lo usan sin distinguir el
sistema (ver cliente_voz_local.py):

    obtener_voces, hablar, hablar_con_callback, detener, pausar, reanudar,
    fijar_velocidad, fijar_volumen, cambiar_voz_por_nombre, conectado

Además, generar_wav() graba un texto a WAV para el Grabador y el Creador de
Audiolibros, que luego lo convierten a MP3 320 kbps igual que con SAPI5.

Limitaciones conocidas:
  · «say» no tiene opción de volumen: fijar_volumen() se guarda, pero la
    lectura en vivo suena al volumen del sistema. La exportación sí lo
    aplica (en grabador_audio, al convertir a MP3).
  · Pausar detiene el proceso con SIGSTOP; puede sonar un instante de audio
    que ya estaba en el búfer antes de quedar en silencio.
"""

import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time

logger = logging.getLogger(__name__)

# Prefijo de los identificadores de voz: separa las voces del Mac de las de
# SAPI5 en voces_favoritas.json y en los perfiles, que se comparten entre
# sistemas si se copia la carpeta de configuración.
PREFIJO_ID = "macos:"

# «say -v ?» escribe una línea por voz:
#   Mónica              es_ES    # Hola, me llamo Mónica y soy una voz española.
#   Eddy (Español (España)) es_ES    # Hola, me llamo Eddy...
_PATRON_VOZ = re.compile(
    r"^(?P<nombre>.+?)\s+(?P<idioma>[A-Za-z]{2,3}[_-][A-Za-z0-9]+)\s+#\s?(?P<muestra>.*)$"
)

# Palabras por minuto de «say» para la velocidad central (50) de la app.
_PPM_NORMAL = 180


def _ruta_say():
    return shutil.which("say")


def velocidad_a_ppm(velocidad) -> int:
    """
    Convierte la velocidad de la app (0-100, 50 = normal) a palabras por
    minuto de «say». Escala exponencial, como la percepción de la velocidad:
    cada 25 puntos se duplica o se reduce a la mitad.
        0 → 45   25 → 90   50 → 180   75 → 360   100 → 720
    """
    try:
        v = max(0, min(100, float(velocidad)))
    except (TypeError, ValueError):
        v = 50
    return int(round(_PPM_NORMAL * (2 ** ((v - 50) / 25))))


def listar_voces_sistema() -> list:
    """Voces instaladas en el Mac, en el mismo formato que ClienteSapi5."""
    ruta = _ruta_say()
    if not ruta:
        return []
    try:
        salida = subprocess.run(
            [ruta, "-v", "?"], capture_output=True, timeout=15, check=False,
        ).stdout.decode("utf-8", errors="replace")
    except Exception:
        logger.exception("[VozMac] No se pudo listar las voces con «say -v ?»")
        return []

    voces = []
    vistos = set()
    for linea in salida.splitlines():
        coincidencia = _PATRON_VOZ.match(linea.strip())
        if not coincidencia:
            continue
        nombre = coincidencia.group("nombre").strip()
        if nombre in vistos:
            continue
        vistos.add(nombre)
        voces.append({
            "id": PREFIJO_ID + nombre,
            "nombre": nombre,
            "idioma": coincidencia.group("idioma").replace("_", "-"),
            "proveedor_id": "local",
        })
    return voces


def generar_wav(texto: str, nombre_voz: str, velocidad, ruta_wav: str) -> None:
    """
    Graba el texto a un WAV PCM 16 bits con «say». Lanza una excepción si
    «say» no está o termina con error; la validación de que hay audio real
    la hace quien llama (igual que con SAPI5).
    """
    ruta = _ruta_say()
    if not ruta:
        raise Exception("El comando «say» no está disponible. La voz local del Mac requiere macOS.")
    comando = [
        ruta,
        "-r", str(velocidad_a_ppm(velocidad)),
        "--file-format=WAVE",
        "--data-format=LEI16@22050",
        "-o", ruta_wav,
        "-f", "-",
    ]
    if nombre_voz:
        comando[1:1] = ["-v", nombre_voz]
    resultado = subprocess.run(
        comando, input=texto.encode("utf-8"), capture_output=True, check=False,
    )
    if resultado.returncode != 0:
        error = resultado.stderr.decode("utf-8", errors="replace").strip()
        raise Exception(f"«say» terminó con error {resultado.returncode}: {error}")


class ClienteVozMac:
    def __init__(self):
        self._ruta_say = _ruta_say()
        self.conectado = self._ruta_say is not None
        self._nombre_voz = ""
        self._velocidad = 50
        self._volumen = 100
        self._proceso = None
        self._cerrojo = threading.Lock()
        self._detener_flag = False
        self._generacion = 0
        self._voces_cache = None
        if not self.conectado:
            logger.warning("[VozMac] No se encontró el comando «say»: sin voz local.")

    # ── Voces ─────────────────────────────────────────────────────────────────

    def obtener_voces(self):
        if not self.conectado:
            return []
        if self._voces_cache is None:
            self._voces_cache = listar_voces_sistema()
            logger.debug("[VozMac] Total voces encontradas: %d", len(self._voces_cache))
        return list(self._voces_cache)

    def cambiar_voz_por_nombre(self, nombre_objetivo):
        """
        Activa la voz cuyo nombre coincide (o contiene) el indicado, sin
        distinguir mayúsculas, igual que ClienteSapi5. Acepta también el id
        con prefijo «macos:».
        """
        if not nombre_objetivo:
            return
        objetivo = nombre_objetivo
        if objetivo.startswith(PREFIJO_ID):
            objetivo = objetivo[len(PREFIJO_ID):]
        objetivo_lower = objetivo.lower()
        # Solo las voces de «say», sin las de otros motores locales.
        voces = ClienteVozMac.obtener_voces(self)
        for voz in voces:
            if voz["nombre"].lower() == objetivo_lower:
                self._nombre_voz = voz["nombre"]
                return
        for voz in voces:
            if objetivo_lower in voz["nombre"].lower():
                self._nombre_voz = voz["nombre"]
                return
        logger.warning("[VozMac] No se encontró voz con nombre: %s", nombre_objetivo)

    # ── Ajustes ───────────────────────────────────────────────────────────────

    def fijar_velocidad(self, v):
        self._velocidad = v
        logger.debug("[VozMac] fijar_velocidad(%s) -> %s ppm", v, velocidad_a_ppm(v))

    def fijar_volumen(self, v):
        try:
            self._volumen = int(v)
        except (TypeError, ValueError):
            logger.exception("[VozMac] Volumen no válido: %s", v)

    # ── Reproducción ──────────────────────────────────────────────────────────

    def _lanzar(self, texto):
        """Arranca «say» leyendo el texto por la entrada estándar."""
        comando = [self._ruta_say, "-r", str(velocidad_a_ppm(self._velocidad)), "-f", "-"]
        if self._nombre_voz:
            comando[1:1] = ["-v", self._nombre_voz]
        proceso = subprocess.Popen(
            comando, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            proceso.stdin.write(texto.encode("utf-8"))
            proceso.stdin.close()
        except Exception:
            logger.exception("[VozMac] Error enviando el texto a «say»")
        with self._cerrojo:
            self._proceso = proceso
        return proceso

    def _terminar_proceso(self):
        with self._cerrojo:
            proceso = self._proceso
            self._proceso = None
        if proceso is None or proceso.poll() is not None:
            return
        try:
            # Si estaba en pausa (SIGSTOP), hay que reanudarlo para que
            # atienda la señal de terminar.
            proceso.send_signal(signal.SIGCONT)
            proceso.terminate()
            proceso.wait(timeout=2)
        except Exception:
            logger.exception("[VozMac] Error al detener «say»")
            try:
                proceso.kill()
            except Exception:
                logger.exception("[VozMac] Error al forzar el cierre de «say»")

    def hablar(self, texto):
        """Habla el texto completo de una vez (sin sincronización de cursor)."""
        if not self.conectado:
            return
        self._detener_flag = False
        self._generacion += 1
        self._terminar_proceso()
        try:
            self._lanzar(texto)
        except Exception:
            logger.exception("[VozMac] Error al hablar")

    def hablar_con_callback(self, texto, pos_offset, callback_progreso, callback_completado):
        """
        Habla párrafo a párrafo, igual que ClienteSapi5: callback_progreso(pos)
        al empezar cada párrafo y callback_completado() al terminar, ambos en
        el hilo principal mediante wx.CallAfter.
        """
        if not self.conectado:
            return
        self._detener_flag = False
        self._generacion += 1
        generacion = self._generacion
        self._terminar_proceso()
        threading.Thread(
            target=self._hilo_parrafos,
            args=(texto, pos_offset, callback_progreso, callback_completado, generacion),
            daemon=True,
        ).start()

    def _sigue_vigente(self, generacion):
        return not self._detener_flag and self._generacion == generacion

    def _hilo_parrafos(self, texto, pos_offset, callback_progreso, callback_completado, generacion):
        import wx
        pos = pos_offset
        for linea in texto.split("\n"):
            if not self._sigue_vigente(generacion):
                return
            if linea.strip():
                wx.CallAfter(callback_progreso, pos)
                try:
                    proceso = self._lanzar(linea)
                    while self._sigue_vigente(generacion) and proceso.poll() is None:
                        time.sleep(0.1)
                except Exception:
                    logger.exception("[VozMac] Error en párrafo")
                    return
            pos += len(linea) + 1  # +1 por el \n eliminado al hacer split

        if self._sigue_vigente(generacion):
            wx.CallAfter(callback_completado)

    def detener(self):
        self._detener_flag = True
        self._terminar_proceso()

    def pausar(self):
        with self._cerrojo:
            proceso = self._proceso
        if proceso is not None and proceso.poll() is None:
            try:
                proceso.send_signal(signal.SIGSTOP)
            except Exception:
                logger.exception("[VozMac] Error al pausar «say»")

    def reanudar(self):
        with self._cerrojo:
            proceso = self._proceso
        if proceso is not None and proceso.poll() is None:
            try:
                proceso.send_signal(signal.SIGCONT)
            except Exception:
                logger.exception("[VozMac] Error al reanudar «say»")
# ANCLAJE_FIN: CLIENTE_VOZ_MAC
