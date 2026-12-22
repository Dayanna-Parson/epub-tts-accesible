# ANCLAJE_INICIO: CLIENTE_VOICEBOX
"""
cliente_voicebox.py
───────────────────
Voces de Voicebox, solo en macOS: un servidor local que se ejecuta en el
propio Mac (http://127.0.0.1:17493) con voces clonadas y voces predefinidas
de varios motores (Qwen, Kokoro, Chatterbox...). No necesita clave ni
conexión a internet, y no tiene cuota.

Se usa su API compatible con OpenAI:
  GET  /v1/audio/voices   → perfiles guardados y voces predefinidas
  POST /v1/audio/speech   → {"model": "tts-1", "input": ..., "voice": id,
                             "response_format": "wav", "speed": 0.25-4.0}

Con "tts-1" Voicebox usa el motor configurado en cada perfil de voz.
Si Voicebox no está abierto, no aparecen sus voces y no se rompe nada.
La dirección se puede cambiar con la variable EPUBTTS_VOICEBOX_URL.
"""

import io
import logging
import os
import sys
import threading
import time

import numpy as np
import requests

logger = logging.getLogger(__name__)

PROVEEDOR_ID = "voicebox"
PREFIJO_ID = "voicebox:"
_URL_BASE = os.environ.get("EPUBTTS_VOICEBOX_URL", "http://127.0.0.1:17493").rstrip("/")
_URL_VOCES = _URL_BASE + "/v1/audio/voices"
_URL_VOZ = _URL_BASE + "/v1/audio/speech"

# Voicebox admite hasta 10 000 caracteres, pero genera en el propio Mac:
# trozos más cortos empiezan a sonar antes en Lectura.
LIMITE_CARACTERES = 1500
_TIEMPO_ESPERA_LISTA = 2
_TIEMPO_ESPERA_SINTESIS = 600
_SEGUNDOS_CACHE_VOCES = 60
_MAX_CACHE = 5

_cerrojo_voces = threading.Lock()
_voces_cache = None
_momento_cache = 0.0


def _sesion_nueva():
    sesion = requests.Session()
    # Servidor local: sin proxies del sistema de por medio.
    sesion.trust_env = False
    return sesion


def disponible_en_sistema() -> bool:
    return sys.platform == "darwin"


def listar_voces_voicebox() -> list:
    """
    Voces de Voicebox en el formato de la aplicación. Lista vacía si
    Voicebox no está abierto. El resultado se guarda 60 segundos para que
    abrir varios selectores seguidos no espere al servidor cada vez.
    """
    global _voces_cache, _momento_cache
    if not disponible_en_sistema():
        return []
    with _cerrojo_voces:
        if _voces_cache is not None and time.monotonic() - _momento_cache < _SEGUNDOS_CACHE_VOCES:
            return list(_voces_cache)
        voces = []
        try:
            respuesta = _sesion_nueva().get(_URL_VOCES, timeout=_TIEMPO_ESPERA_LISTA)
            respuesta.raise_for_status()
            for entrada in respuesta.json().get("data", []):
                id_voz = str(entrada.get("id") or "").strip()
                if not id_voz:
                    continue
                nombre = str(entrada.get("name") or id_voz).strip()
                motor = str(entrada.get("engine") or "").strip()
                if entrada.get("source") == "engine" and motor:
                    nombre = f"{nombre} ({motor})"
                voces.append({
                    "id": PREFIJO_ID + id_voz,
                    "id_voicebox": id_voz,
                    "nombre": nombre,
                    "idioma": str(entrada.get("language") or "").replace("_", "-"),
                    "genero": str(entrada.get("gender") or ""),
                    "proveedor_id": PROVEEDOR_ID,
                    "proveedor": "Voicebox",
                })
            logger.info("[Voicebox] %d voces disponibles.", len(voces))
        except requests.exceptions.ConnectionError:
            logger.info("[Voicebox] No está abierto en este Mac: sin voces de Voicebox.")
        except Exception:
            logger.exception("[Voicebox] No se pudo leer la lista de voces")
        _voces_cache = voces
        _momento_cache = time.monotonic()
        return list(voces)


def _id_voicebox(datos_voz) -> str:
    if isinstance(datos_voz, dict):
        id_voz = datos_voz.get("id_voicebox") or datos_voz.get("id") or ""
    else:
        id_voz = str(datos_voz or "")
    if id_voz.startswith(PREFIJO_ID):
        id_voz = id_voz[len(PREFIJO_ID):]
    return id_voz


def velocidad_a_factor(velocidad) -> float:
    """Deslizador 0-100 (50 = normal) → factor de Voicebox de 0,5 a 2,0."""
    try:
        v = max(0, min(100, int(velocidad)))
    except (TypeError, ValueError):
        v = 50
    return round(2 ** ((v - 50) / 50), 3)


def dividir_texto(texto: str, limite: int = LIMITE_CARACTERES) -> list:
    """Corta el texto en trozos de como mucho `limite` caracteres, por final de frase."""
    texto = (texto or "").strip()
    if len(texto) <= limite:
        return [texto] if texto else []
    trozos = []
    while texto:
        if len(texto) <= limite:
            trozos.append(texto)
            break
        corte = -1
        for separador in (". ", "! ", "? ", "; ", "\n", ", "):
            posicion = texto.rfind(separador, 0, limite)
            if posicion != -1:
                corte = max(corte, posicion + len(separador))
        if corte <= 0:
            corte = limite
        trozo = texto[:corte].strip()
        if trozo:
            trozos.append(trozo)
        texto = texto[corte:].strip()
    return trozos


def sintetizar_wav(texto: str, datos_voz, velocidad=50, sesion=None) -> bytes:
    """
    Pide a Voicebox el audio WAV de un texto (como mucho LIMITE_CARACTERES).
    Lanza una excepción con un mensaje legible si Voicebox no responde.
    """
    id_voz = _id_voicebox(datos_voz)
    if not id_voz:
        raise Exception("No hay ninguna voz de Voicebox seleccionada.")
    cuerpo = {
        "model": "tts-1",
        "input": texto,
        "voice": id_voz,
        "response_format": "wav",
        "speed": velocidad_a_factor(velocidad),
    }
    sesion = sesion or _sesion_nueva()
    try:
        respuesta = sesion.post(_URL_VOZ, json=cuerpo, timeout=_TIEMPO_ESPERA_SINTESIS)
    except requests.exceptions.ConnectionError:
        raise Exception("Voicebox no está abierto en este Mac. Ábrelo y vuelve a intentarlo.")
    except requests.exceptions.Timeout:
        raise Exception("Voicebox tardó demasiado en generar el audio.")
    if respuesta.status_code != 200:
        detalle = ""
        try:
            detalle = respuesta.json().get("error", {}).get("message", "")
        except Exception:
            logger.exception("[Voicebox] No se pudo interpretar el detalle del error")
        raise Exception(f"Error Voicebox: {respuesta.status_code} {detalle}".strip())
    return respuesta.content


class ClienteVoicebox:
    """
    Reproducción interactiva con Voicebox (Lectura y pruebas de voz), con
    la misma interfaz que ClienteDeepgram: hablar, preparar, detener,
    pausar, reanudar, fijar_velocidad y fijar_volumen.
    """

    def __init__(self):
        self._velocidad = 50
        self._volumen = 100
        self._sesion = _sesion_nueva()
        self._parado = False
        self._audio_preparado = None
        self._clave_preparada = None
        self._cache_frags = {}
        self._cache_lru = []

    def obtener_voces(self) -> list:
        return listar_voces_voicebox()

    def _clave_cache(self, texto, datos_voz):
        return (_id_voicebox(datos_voz), self._velocidad, texto)

    def _guardar_en_cache(self, clave, audio):
        if clave not in self._cache_frags:
            if len(self._cache_lru) >= _MAX_CACHE:
                self._cache_frags.pop(self._cache_lru.pop(0), None)
            self._cache_lru.append(clave)
        self._cache_frags[clave] = audio

    def _generar(self, texto, datos_voz):
        import soundfile as sf
        partes = []
        frecuencia = None
        for trozo in dividir_texto(texto):
            if self._parado:
                raise Exception("Síntesis cancelada.")
            datos, fs = sf.read(io.BytesIO(sintetizar_wav(trozo, datos_voz, self._velocidad, self._sesion)))
            if frecuencia is None:
                frecuencia = fs
            partes.append(datos)
        if not partes:
            return np.zeros(0), 24000
        return np.concatenate(partes, axis=0), frecuencia

    def hablar(self, texto, datos_voz):
        import sounddevice as sd
        self._parado = False
        clave = self._clave_cache(texto, datos_voz)
        if clave in self._cache_frags:
            datos, fs = self._cache_frags[clave]
        elif self._audio_preparado is not None and self._clave_preparada == clave:
            datos, fs = self._audio_preparado
            self._audio_preparado = None
            self._clave_preparada = None
            self._guardar_en_cache(clave, (datos, fs))
        else:
            datos, fs = self._generar(texto, datos_voz)
            self._guardar_en_cache(clave, (datos, fs))
        if self._parado or datos.size == 0:
            return
        sd.play(datos * (self._volumen / 100.0), fs)
        sd.wait()
        if not self._parado:
            time.sleep(0.12)

    def preparar(self, texto, datos_voz):
        clave = self._clave_cache(texto, datos_voz)
        if clave in self._cache_frags:
            self._audio_preparado = self._cache_frags[clave]
            self._clave_preparada = clave
            return
        try:
            audio = self._generar(texto, datos_voz)
            self._guardar_en_cache(clave, audio)
            self._audio_preparado = audio
            self._clave_preparada = clave
        except Exception:
            logger.exception("[Voicebox] Fallo al precargar audio en preparar()")
            self._audio_preparado = None
            self._clave_preparada = None

    def detener(self):
        self._parado = True
        try:
            self._sesion.close()
            self._sesion = _sesion_nueva()
        except Exception:
            logger.exception("[Voicebox] Fallo al reiniciar la sesión HTTP en detener()")
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            logger.exception("[Voicebox] Fallo al detener la reproducción en detener()")

    def pausar(self):
        self.detener()

    def reanudar(self):
        pass

    def fijar_velocidad(self, v):
        self._velocidad = max(0, min(100, int(v)))

    def fijar_volumen(self, v):
        # El volumen se aplica al reproducir: no invalida la caché.
        self._volumen = max(0, min(100, int(v)))
# ANCLAJE_FIN: CLIENTE_VOICEBOX
