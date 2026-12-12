# ANCLAJE_INICIO: ABRIR_CON_SISTEMA
"""
abrir_con_sistema.py
────────────────────
Abre un archivo o una carpeta con la aplicación predeterminada del sistema
operativo, igual que si se activara desde el explorador de archivos.

  · Windows: os.startfile (Explorador de archivos / programa asociado).
  · macOS:   comando «open» (Finder / programa asociado).
  · Linux:   comando «xdg-open».

os.startfile solo existe en Windows; usar esta función en su lugar permite
que «Abrir carpeta» funcione también en Mac. Si algo falla, lanza la
excepción para que quien llama decida cómo avisar (sonido de error, diálogo).
"""

import os
import subprocess
import sys


def abrir_con_sistema(ruta: str) -> None:
    if sys.platform == "win32":
        os.startfile(ruta)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", ruta])
    else:
        subprocess.Popen(["xdg-open", ruta])
# ANCLAJE_FIN: ABRIR_CON_SISTEMA
