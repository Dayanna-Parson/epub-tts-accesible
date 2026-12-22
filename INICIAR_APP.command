#!/bin/bash
# Lanzador de Epub TTS Accesible para macOS: equivalente a INICIAR_APP.bat.
# Se abre con doble clic en el Finder (o Comando + O); el Terminal muestra
# el informe de arranque y los errores, igual que la consola en Windows.
#
# La primera vez crea el entorno virtual (.venv) e instala las librerías.
# Las siguientes, trae la última versión con «git pull» y, si requisitos.txt
# ha cambiado, actualiza las librerías antes de abrir la aplicación.

cd "$(dirname "$0")" || exit 1

# Al abrirse desde el Finder no se lee la configuración del Terminal, así que
# las herramientas de Homebrew (python3.12, ffmpeg, git) se añaden a mano.
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

clear
echo "---------------------------------------------------"
echo "   INICIANDO EPUB-TTS..."
echo "---------------------------------------------------"

pausa_y_salir() {
    echo ""
    read -n 1 -s -r -p "Pulsa una tecla para cerrar esta ventana."
    echo ""
    exit "$1"
}

PYTHON=""
for candidato in python3.13 python3.12; do
    if command -v "$candidato" >/dev/null 2>&1; then
        PYTHON="$candidato"
        break
    fi
done
if [ -z "$PYTHON" ]; then
    echo "No se encontró Python 3.12 o superior."
    echo "Instálalo con:  brew install python@3.12"
    pausa_y_salir 1
fi

# Actualización: solo si no hay cambios locales sin guardar en git.
if command -v git >/dev/null 2>&1 && [ -d .git ]; then
    if [ -z "$(git status --porcelain --untracked-files=no)" ]; then
        echo "Buscando actualizaciones..."
        if git pull --ff-only --quiet; then
            echo "Versión al día."
        else
            echo "No se pudo actualizar (sin conexión o rama cambiada). Se abre la versión actual."
        fi
    else
        echo "Hay cambios locales en el proyecto: no se actualiza automáticamente."
    fi
fi

if [ ! -x .venv/bin/python ]; then
    echo "Primera vez: creando el entorno de Python (puede tardar unos minutos)..."
    "$PYTHON" -m venv .venv || pausa_y_salir 1
fi

# Reinstalar librerías solo si requisitos.txt cambió desde la última vez.
HUELLA_ACTUAL="$(shasum requisitos.txt | cut -d' ' -f1)"
HUELLA_GUARDADA="$(cat .venv/.requisitos_instalados 2>/dev/null)"
if [ "$HUELLA_ACTUAL" != "$HUELLA_GUARDADA" ]; then
    echo "Instalando o actualizando librerías..."
    if .venv/bin/python -m pip install --quiet -r requisitos.txt; then
        echo "$HUELLA_ACTUAL" > .venv/.requisitos_instalados
    else
        echo "Falló la instalación de librerías. Copia el texto de arriba para revisarlo."
        pausa_y_salir 1
    fi
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "Aviso: no está instalado FFmpeg; exportar a MP3 no funcionará."
    echo "Instálalo con:  brew install ffmpeg"
fi

# Volcado de la interfaz para diagnosticar VoiceOver: activado por defecto.
# Para abrir sin él:  EPUBTTS_VOLCADO_INTERFAZ=0 ./INICIAR_APP.command
export EPUBTTS_VOLCADO_INTERFAZ="${EPUBTTS_VOLCADO_INTERFAZ:-1}"
if [ "$EPUBTTS_VOLCADO_INTERFAZ" = "1" ]; then
    echo "El volcado de la interfaz se guardará en: $PWD/registros/volcado_interfaz.txt"
fi

.venv/bin/python iniciar_epub_tts.py

echo ""
echo "---------------------------------------------------"
echo "   PROGRAMA CERRADO O FINALIZADO"
echo "   (Si ves un error arriba, léelo ahora)"
echo "---------------------------------------------------"
pausa_y_salir 0
