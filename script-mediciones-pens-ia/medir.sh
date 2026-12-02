#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# medir.sh — punto de entrada único del experimento de conectividad EPIIS.
#
#   ./medir.sh --laboratorio 309 --condicion linea_base --clientes 1 \
#              --servidor-local http://192.168.10.20:8080
#   ./medir.sh --servidor-local            rol servidor de referencia del laboratorio
#   ./medir.sh --plan                      protocolo pre-registrado
#   ./medir.sh --autoprueba                prueba local del flujo completo, sin laboratorio
#   ./medir.sh --analizar resultados/*.jsonl
#   ./medir.sh --traer resultados/vps.jsonl [--run ID]
#   ./medir.sh --reenviar resultados/<run>.jsonl
#   ./medir.sh --ayuda
#
# Todo ocurre dentro de .venv: no se instala nada global. Sin dependencias de
# terceros (biblioteca estándar de Python 3.8+). El archivo .env (no versionado)
# aporta RESULTS_ENDPOINT; ver .env.example.
# ---------------------------------------------------------------------------
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

msg()  { printf '\033[1m[medir]\033[0m %s\n' "$*"; }
aviso(){ printf '\033[1;33m[aviso]\033[0m %s\n' "$*" >&2; }
error(){ printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; }
morir(){ error "$*"; exit 1; }

# Salida siempre con mensaje: nada de abortos silenciosos a mitad de una corrida.
trap 'codigo=$?; [[ "$codigo" -eq 0 || "$codigo" -eq 130 ]] || error "el script se detuvo (código $codigo) en la línea ${LINENO}"; exit "$codigo"' EXIT
trap 'error "interrumpido por el usuario"; exit 130' INT TERM

uso() { sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

# --------------------------------------------------------------------------- #
# Entorno Python (venv propio, idempotente)
# --------------------------------------------------------------------------- #
detectar_python() {
	local cand
	for cand in python3 python py; do
		command -v "$cand" >/dev/null 2>&1 || continue
		if [[ "$cand" == "py" ]]; then
			py -3 -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null \
				&& { echo "py -3"; return 0; }
		elif "$cand" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null; then
			echo "$cand"; return 0
		fi
	done
	return 1
}

venv_python() {
	# En Git Bash un .exe nativo no trae el bit de ejecución de POSIX, así que
	# «test -x» da falso con el intérprete de Windows: se comprueba existencia.
	if [[ -f "$DIR/.venv/Scripts/python.exe" ]]; then echo "$DIR/.venv/Scripts/python.exe"
	elif [[ -f "$DIR/.venv/bin/python" ]]; then echo "$DIR/.venv/bin/python"
	else echo "$DIR/.venv/bin/python"
	fi
}

preparar_entorno() {
	if [[ ! -f "$(venv_python)" ]]; then
		local base
		base="$(detectar_python)" || morir "hace falta Python 3.8 o superior"
		msg "creando entorno virtual en .venv (una sola vez)"
		# shellcheck disable=SC2086
		$base -m venv "$DIR/.venv" || morir "no se pudo crear .venv (¿falta python3-venv?)"
	fi
	if [[ -f "$DIR/requirements.txt" ]] && grep -qvE '^[[:space:]]*(#|$)' "$DIR/requirements.txt"; then
		local marca="$DIR/.venv/.deps-ok" huella actual=""
		huella="$(sha256sum "$DIR/requirements.txt" | cut -d' ' -f1)"
		[[ -f "$marca" ]] && actual="$(cat "$marca")"
		if [[ "$huella" != "$actual" ]]; then
			msg "instalando dependencias declaradas"
			"$(venv_python)" -m pip install --quiet --disable-pip-version-check \
				-r "$DIR/requirements.txt" || morir "falló pip install"
			printf '%s' "$huella" > "$marca"
		fi
	fi

	# Se resuelve aquí y no al arrancar: en la primera corrida .venv todavía no
	# existe cuando se lee el script, y en Windows la ruta cambia (Scripts/).
	PY="$(venv_python)"
	[[ -f "$PY" ]] || morir "el entorno virtual no tiene intérprete ($PY): borra .venv y repite"
	"$PY" -c 'import sys' 2>/dev/null \
		|| morir "el intérprete del entorno virtual no arranca ($PY): borra .venv y repite"
}

# --------------------------------------------------------------------------- #
# Subcomandos
# --------------------------------------------------------------------------- #
accion_servidor_local() {
	local puerto="${1:-8080}"
	preparar_entorno
	msg "servidor de referencia del tramo local en el puerto $puerto"
	msg "deja este equipo conectado por la misma red del laboratorio que se va a medir"
	"$PY" "$DIR/src/servidor_referencia.py" --host 0.0.0.0 --puerto "$puerto"
}

accion_autoprueba() {
	preparar_entorno
	msg "autoprueba local (sin red del laboratorio, sin salida a Internet)"
	"$PY" "$DIR/tests/autoprueba.py" --raiz "$DIR"
}

accion_analizar() {
	preparar_entorno
	local destinos=("$@")
	[[ ${#destinos[@]} -eq 0 ]] && morir "uso: ./medir.sh --analizar <archivo.jsonl | carpeta>"
	"$PY" "$DIR/src/analisis.py" informar "${destinos[@]}"
}

accion_medir() {
	preparar_entorno
	if [[ $# -eq 0 ]]; then
		uso >&2
		error "faltan argumentos; ejemplo: ./medir.sh --laboratorio 309 --condicion linea_base --clientes 1"
		exit 2
	fi
	exec "$PY" "$DIR/src/medir.py" "$@"
}

# --------------------------------------------------------------------------- #
# Despacho
# --------------------------------------------------------------------------- #
case "${1:-}" in
	--ayuda|-h|--help) uso; exit 0 ;;
	--servidor-local)
		shift
		puerto=8080
		if [[ "${1:-}" == "--puerto" ]]; then puerto="${2:-8080}"; fi
		accion_servidor_local "$puerto"
		;;
	--autoprueba) shift; accion_autoprueba "$@" ;;
	--analizar) shift; accion_analizar "$@" ;;
	--plan) preparar_entorno; exec "$PY" "$DIR/src/medir.py" --plan ;;
	--traer)
		shift
		preparar_entorno
		[[ $# -gt 0 ]] || morir "uso: ./medir.sh --traer <archivo-salida> [--run ID]"
		exec "$PY" "$DIR/src/analisis.py" traer "$@"
		;;
	--reenviar)
		shift
		preparar_entorno
		[[ $# -gt 0 ]] || morir "uso: ./medir.sh --reenviar <archivo.jsonl>"
		exec "$PY" "$DIR/src/analisis.py" reenviar "$@"
		;;
	*) accion_medir "$@" ;;
esac
