# ANCLAJE_INICIO: CLIENTE_VOZ_LOCAL
"""
cliente_voz_local.py
────────────────────
Elige el motor de voz local del sistema operativo:

  · Windows: ClienteSapi5 (SAPI5 64 bits + voces OneCore).
  · macOS:   ClienteVozMac (comando «say», voces de VoiceOver), más las
             voces de Voicebox si está abierto (proveedor_id «voicebox»).

Todo el código que necesite la voz local importa ClienteVozLocal desde aquí,
nunca cliente_sapi5 directamente: así cliente_sapi5 (que depende de comtypes,
solo Windows) no se carga en el Mac y la aplicación puede arrancar allí.

En cualquier otro sistema se usa ClienteVozMac, que sin «say» se queda con
conectado = False y no devuelve voces, en vez de romper el arranque.
"""

import sys

if sys.platform == "win32":
    from app.servicios.cliente_sapi5 import ClienteSapi5 as ClienteVozLocal
else:
    from app.servicios.cliente_voz_mac import ClienteVozMac
    from app.servicios.cliente_voicebox import listar_voces_voicebox

    class ClienteVozLocal(ClienteVozMac):
        """
        Voces locales del Mac: las del sistema y, detrás, las de Voicebox.
        Cada voz lleva su proveedor_id y el reproductor la enruta sola.
        """

        def obtener_voces(self):
            return super().obtener_voces() + listar_voces_voicebox()

__all__ = ["ClienteVozLocal"]
# ANCLAJE_FIN: CLIENTE_VOZ_LOCAL
