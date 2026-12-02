#!/usr/bin/env bash
# Autoprueba de la API: levanta un servidor real en 127.0.0.1, lo verifica y lo
# apaga. No toca la red del laboratorio ni el almacén de producción.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PUERTO="${API_PUERTO_PRUEBA:-18080}"
SALIDA=""

msg()  { printf '[autoprueba-api] %s\n' "$*"; }
error(){ printf '[autoprueba-api][error] %s\n' "$*" >&2; }

while [[ $# -gt 0 ]]; do
	case "$1" in
		--puerto) PUERTO="${2:-}"; shift 2 ;;
		*) error "argumento no reconocido: $1"; exit 2 ;;
	esac
done

pythons=()
[[ -x "$DIR/.venv/Scripts/python.exe" ]] && pythons+=("$DIR/.venv/Scripts/python.exe")
[[ -x "$DIR/.venv/bin/python" ]] && pythons+=("$DIR/.venv/bin/python")
pythons+=("python3" "python")
PY=""
for cand in "${pythons[@]}"; do
	if "$cand" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null; then
		PY="$cand"; break
	fi
done
[[ -n "$PY" ]] || { error "no hay Python 3.8+"; exit 1; }

SALIDA="$(mktemp -d "${TMPDIR:-/tmp}/pens-ia-api-prueba.XXXXXX")"
PID=""

limpieza() {
	if [[ -n "$PID" ]] && kill -0 "$PID" 2>/dev/null; then
		kill "$PID" 2>/dev/null || true
		wait "$PID" 2>/dev/null || true
	fi
	[[ -n "$SALIDA" && -d "$SALIDA" ]] && rm -rf "$SALIDA"
	return 0
}
trap limpieza EXIT INT TERM

msg "datos temporales en $SALIDA"
"$PY" "$DIR/app/servidor.py" --host 127.0.0.1 --puerto "$PUERTO" --datos "$SALIDA" \
	>"$SALIDA/servidor.log" 2>&1 &
PID=$!

ok=0
for _ in $(seq 1 40); do
	if ! kill -0 "$PID" 2>/dev/null; then
		error "el servidor murió al arrancar; registro:"; sed 's/^/    /' "$SALIDA/servidor.log" >&2
		exit 1
	fi
	if "$PY" - "http://127.0.0.1:${PUERTO}/v1/saludo" <<'PY' 2>/dev/null; then
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=1).read()
PY
		ok=1; break
	fi
	sleep 0.25
done
[[ "$ok" -eq 1 ]] || { error "el servidor no respondió en el puerto $PUERTO"; exit 1; }

msg "servidor activo (pid $PID); ejecutando verificaciones"
set +e
"$PY" "$DIR/tests/verificar_api.py" --base "http://127.0.0.1:${PUERTO}" --datos "$SALIDA"
rc=$?
set -e

if [[ "$rc" -ne 0 ]]; then
	error "autoprueba FALLÓ (código $rc); registro del servidor:"
	sed 's/^/    /' "$SALIDA/servidor.log" >&2
	exit "$rc"
fi
msg "autoprueba OK"
