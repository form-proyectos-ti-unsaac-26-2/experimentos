#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# deploy.sh — punto de entrada único de la API recolectora (pens-ia-api).
#
#   ./deploy.sh                 despliega y arranca (systemd si hay root, si no primer plano)
#   sudo ./deploy.sh            instala el servicio systemd y lo deja habilitado
#   ./deploy.sh --probar        ejecuta la autoprueba local de la API y sale
#   ./deploy.sh --estado        muestra estado del servicio y del almacén
#   ./deploy.sh --detener       detiene el servicio
#   ./deploy.sh --ayuda         esta ayuda
#
# No instala nada global: todo ocurre dentro de .venv. Sin dependencias de
# terceros (solo biblioteca estándar), así que la instalación es idempotente y
# rápida: si ya existe .venv y las dependencias están satisfechas, no reinstala.
# ---------------------------------------------------------------------------
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

SERVICIO="pens-ia-api"
UNIDAD="/etc/systemd/system/${SERVICIO}.service"
MARCA_DEPS="$DIR/.venv/.deps-ok"
MODO="desplegar"

msg()  { printf '\033[1m[deploy]\033[0m %s\n' "$*"; }
aviso(){ printf '\033[1;33m[aviso]\033[0m %s\n' "$*" >&2; }
error(){ printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; }
morir(){ error "$*"; exit 1; }

# Cualquier salida no deseada se reporta con su línea: sin mensajes crípticos.
trap 'codigo=$?; [[ "$codigo" -eq 0 || "$codigo" -eq 130 ]] || error "el despliegue se detuvo (código $codigo) en la línea ${LINENO}"; exit "$codigo"' EXIT
trap 'error "interrumpido por el usuario"; exit 130' INT TERM

uso() {
	sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

# --------------------------------------------------------------------------- #
# Argumentos
# --------------------------------------------------------------------------- #
HOST_ARG=""
PUERTO_ARG=""
DATOS_ARG=""
FORZAR_PRIMER_PLANO=0

while [[ $# -gt 0 ]]; do
	case "$1" in
		--host)   HOST_ARG="${2:-}"; shift 2 ;;
		--puerto) PUERTO_ARG="${2:-}"; shift 2 ;;
		--datos)  DATOS_ARG="${2:-}"; shift 2 ;;
		--probar) MODO="probar"; shift ;;
		--estado) MODO="estado"; shift ;;
		--detener) MODO="detener"; shift ;;
		--primer-plano|--sin-servicio) FORZAR_PRIMER_PLANO=1; shift ;;
		--ayuda|-h|--help) uso; exit 0 ;;
		*) morir "argumento no reconocido: $1 (ver --ayuda)" ;;
	esac
done

# --------------------------------------------------------------------------- #
# Entorno: .env (no versionado) con valores por defecto seguros
# --------------------------------------------------------------------------- #
if [[ -f "$DIR/.env" ]]; then
	while IFS= read -r linea || [[ -n "$linea" ]]; do
		linea="${linea%$'\r'}"
		[[ -z "${linea// }" || "$linea" =~ ^[[:space:]]*# ]] && continue
		clave="${linea%%=*}"
		valor="${linea#*=}"
		clave="${clave//[[:space:]]/}"
		valor="${valor%\"}"; valor="${valor#\"}"
		valor="${valor%\'}"; valor="${valor#\'}"
		[[ "$clave" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
		export "$clave=$valor"
	done < "$DIR/.env"
fi

HOST="${HOST_ARG:-${API_HOST:-0.0.0.0}}"
PUERTO="${PUERTO_ARG:-${API_PUERTO:-8080}}"
DATOS="${DATOS_ARG:-${API_DATOS:-$DIR/datos}}"
[[ "$PUERTO" =~ ^[0-9]+$ ]] || morir "puerto inválido: $PUERTO"

# --------------------------------------------------------------------------- #
# Python y entorno virtual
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

PYTHON="$(detectar_python)" || morir "hace falta Python 3.8 o superior (probados: python3, python, py -3)"
# shellcheck disable=SC2206
PYTHON_CMD=($PYTHON)

venv_python() {
	if [[ -x "$DIR/.venv/Scripts/python.exe" ]]; then echo "$DIR/.venv/Scripts/python.exe"
	else echo "$DIR/.venv/bin/python"; fi
}

preparar_entorno() {
	if [[ ! -x "$(venv_python)" ]]; then
		msg "creando entorno virtual en .venv"
		"${PYTHON_CMD[@]}" -m venv "$DIR/.venv" \
			|| morir "no se pudo crear el entorno virtual (¿falta python3-venv?)"
	fi

	# Dependencias: solo si requirements.txt las declara y cambió su huella.
	if [[ -f "$DIR/requirements.txt" ]] && grep -qvE '^[[:space:]]*(#|$)' "$DIR/requirements.txt"; then
		local huella actual=""
		huella="$(sha256sum "$DIR/requirements.txt" | cut -d' ' -f1)"
		[[ -f "$MARCA_DEPS" ]] && actual="$(cat "$MARCA_DEPS")"
		if [[ "$huella" != "$actual" ]]; then
			msg "instalando dependencias de requirements.txt"
			"$(venv_python)" -m pip install --quiet --disable-pip-version-check \
				-r "$DIR/requirements.txt" || morir "falló pip install"
			printf '%s' "$huella" > "$MARCA_DEPS"
		fi
	else
		msg "sin dependencias de terceros: biblioteca estándar solamente"
	fi
	"$(venv_python)" -c 'import sys;print("Python del entorno:", sys.version.split()[0])'
}

comprobar_puerto_libre() {
	local ocupado
	if command -v ss >/dev/null 2>&1; then
		ocupado="$(ss -ltn 2>/dev/null | awk -v p=":${PUERTO}$" '$4 ~ p {print $4; exit}')"
	elif command -v lsof >/dev/null 2>&1; then
		ocupado="$(lsof -nP -iTCP:"$PUERTO" -sTCP:LISTEN 2>/dev/null | tail -n +2 | awk '{print $9; exit}')"
	else
		ocupado=""
	fi
	if [[ -n "$ocupado" && "$MODO" == "desplegar" ]]; then
		aviso "el puerto $PUERTO ya está en uso ($ocupado); si es esta misma API, no hace falta redeploy"
	fi
}

salud() {
	local url="http://127.0.0.1:${PUERTO}/v1/saludo"
	for _ in $(seq 1 25); do
		if command -v curl >/dev/null 2>&1; then
			curl -fsS --max-time 2 "$url" >/dev/null 2>&1 && return 0
		else
			"$(venv_python)" - "$url" >/dev/null 2>&1 <<'PY' && return 0
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=2).read()
PY
		fi
		sleep 0.4
	done
	return 1
}

# --------------------------------------------------------------------------- #
# Acciones
# --------------------------------------------------------------------------- #
accion_probar() {
	msg "ejecutando autoprueba de la API"
	PUERTO_PRUEBA="${API_PUERTO_PRUEBA:-18080}"
	bash "$DIR/tests/autoprueba.sh" --puerto "$PUERTO_PRUEBA"
}

accion_estado() {
	if command -v systemctl >/dev/null 2>&1 && [[ -f "$UNIDAD" ]]; then
		systemctl --no-pager --lines=5 status "$SERVICIO" || aviso "el servicio no está activo"
	else
		aviso "sin unidad systemd instalada: la API corre en primer plano cuando se lanza"
	fi
	echo
	if salud; then msg "salud OK en :$PUERTO"; else aviso "sin respuesta en :$PUERTO"; fi
	if [[ -f "$DATOS/mediciones.jsonl" ]]; then
		printf 'almacén: %s (%s líneas, %s)\n' \
			"$DATOS/mediciones.jsonl" "$(wc -l < "$DATOS/mediciones.jsonl")" \
			"$(du -h "$DATOS/mediciones.jsonl" | cut -f1)"
	fi
}

accion_detener() {
	if command -v systemctl >/dev/null 2>&1 && [[ -f "$UNIDAD" ]]; then
		systemctl stop "$SERVICIO" && msg "servicio detenido"
	else
		aviso "no hay servicio systemd que detener"
	fi
}

escribir_unidad() {
	local usuario="${SUDO_USER:-root}"
	[[ "$usuario" == "root" ]] || id "$usuario" >/dev/null 2>&1 || usuario="root"
	mkdir -p "$DATOS"
	[[ "$usuario" == "root" ]] || chown -R "$usuario" "$DATOS" 2>/dev/null || true
	cat > "$UNIDAD" <<UNIT
[Unit]
Description=API recolectora de mediciones - conectividad EPIIS UNSAAC
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${usuario}
WorkingDirectory=${DIR}
ExecStart=$(venv_python) ${DIR}/app/servidor.py --host ${HOST} --puerto ${PUERTO} --datos ${DATOS}
Restart=on-failure
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNIT
	chmod 644 "$UNIDAD"
	systemctl daemon-reload
	systemctl enable "$SERVICIO" >/dev/null 2>&1 || true
	systemctl restart "$SERVICIO"
}

accion_desplegar() {
	preparar_entorno
	comprobar_puerto_libre
	mkdir -p "$DATOS"

	local hay_systemd=0
	if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
		hay_systemd=1
	fi
	local es_root=0; [[ "$(id -u)" -eq 0 ]] && es_root=1

	if [[ "$hay_systemd" -eq 1 && "$es_root" -eq 1 && "$FORZAR_PRIMER_PLANO" -eq 0 ]]; then
		msg "instalando servicio systemd ${SERVICIO}"
		escribir_unidad
		if salud; then
			msg "API activa: http://${HOST}:${PUERTO}"
		else
			error "el servicio arrancó pero no responde; revisar: journalctl -u ${SERVICIO} -n 50"
			exit 1
		fi
		cat <<FIN

Servicio instalado: ${UNIDAD}
  estado : systemctl status ${SERVICIO}
  logs   : journalctl -u ${SERVICIO} -f
  datos  : ${DATOS}/mediciones.jsonl

Pasos siguientes
  1. Abrir el puerto ${PUERTO} en el cortafuegos del VPS.
  2. Servir por HTTPS (Caddy o nginx delante del puerto ${PUERTO}) si se quiere
     cifrar el transporte: la API no tiene autenticación, así que el dominio y el
     certificado son la única protección del canal.
  3. En cada máquina del laboratorio, copiar .env.example a .env y poner
     RESULTS_ENDPOINT=https://<tu-dominio>/v1/mediciones
FIN
		return 0
	fi

	if [[ "$es_root" -eq 0 ]]; then
		[[ "$hay_systemd" -eq 1 ]] && aviso "sin root no se instala systemd; se arranca en primer plano (usa sudo ./deploy.sh para el servicio)"
	else
		aviso "sin systemd disponible; se arranca en primer plano"
	fi

	msg "API en primer plano: http://${HOST}:${PUERTO}  (Ctrl+C para detener)"
	trap 'morir "interrumpido por el usuario"' INT TERM
	exec "$(venv_python)" "$DIR/app/servidor.py" --host "$HOST" --puerto "$PUERTO" --datos "$DATOS"
}

case "$MODO" in
	probar)  accion_probar ;;
	estado)  accion_estado ;;
	detener) accion_detener ;;
	desplegar) accion_desplegar ;;
	*) morir "modo desconocido: $MODO" ;;
esac
