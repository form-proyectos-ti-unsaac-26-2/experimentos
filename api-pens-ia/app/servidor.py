#!/usr/bin/env python3
"""API recolectora de mediciones — proyecto "Mejora en la conectividad de red, EPIIS UNSAAC".

Sin dependencias de terceros: solo biblioteca estándar de Python 3.8 o superior.
Se eligió así porque el servidor queda expuesto en un VPS sin autenticación (regla
del curso), y una superficie de despliegue mínima es más auditable y reproducible
que un framework instalado por pip.

Almacenamiento: un archivo JSONL en modo append. Nunca se sobrescribe ni se
reescribe una línea: cada medición recibida se agrega al final con la marca de
tiempo del servidor. La evidencia cruda es inmutable.

Rutas
  GET  /v1/saludo                 estado del servicio y versión
  POST /v1/mediciones             recibe una medición o un lote {"mediciones": [...]}
  GET  /v1/mediciones             devuelve JSONL (filtros: run, laboratorio, desde, hasta)
  GET  /v1/resumen                conteos por run, laboratorio, condición y prueba
  GET  /v1/capacidad?bytes=N      N bytes pseudoaleatorios (prueba de bajada)
  POST /v1/capacidad              consume el cuerpo y devuelve bytes recibidos (subida)
  GET  /v1/salud                  alias de /v1/saludo para monitores externos
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

VERSION = "1.0.0"
ESQUEMA = "pens-ia/medicion/1"
CAMPOS_OBLIGATORIOS = ("id_medicion", "timestamp_utc", "run_id", "prueba")
MAX_CUERPO_MEDICIONES = 8 * 1024 * 1024
MAX_BYTES_CAPACIDAD = 64 * 1024 * 1024
BLOQUE_CAPACIDAD = 65536


# --------------------------------------------------------------------------- #
# Almacén append-only
# --------------------------------------------------------------------------- #
class Almacen:
    def __init__(self, directorio: Path):
        self.directorio = directorio
        self.directorio.mkdir(parents=True, exist_ok=True)
        self.archivo = self.directorio / "mediciones.jsonl"
        self._candado = threading.Lock()
        self._ids = self._cargar_ids()

    def _cargar_ids(self) -> set:
        """Ids ya almacenados: permite reenviar un JSONL sin duplicar la evidencia."""
        ids = set()
        if not self.archivo.exists():
            return ids
        with self.archivo.open("r", encoding="utf-8", errors="replace") as f:
            for linea in f:
                try:
                    ids.add(json.loads(linea).get("id_medicion"))
                except (json.JSONDecodeError, AttributeError):
                    continue
        return ids

    def agregar(self, mediciones: list) -> tuple:
        """Anexa cada medición como una línea JSON.

        Devuelve (escritas, duplicadas). Una medición con id ya presente no se
        vuelve a escribir: así un reenvío no infla el conteo. Nunca se modifica
        una línea existente.
        """
        if not mediciones:
            return 0, 0
        recibido = datetime.now(timezone.utc).isoformat()
        escritas, duplicadas = 0, 0
        with self._candado:
            with self.archivo.open("a", encoding="utf-8") as f:
                for m in mediciones:
                    if m.get("id_medicion") in self._ids:
                        duplicadas += 1
                        continue
                    registro = dict(m)
                    registro["_recibido_utc"] = recibido
                    registro["_esquema_servidor"] = ESQUEMA
                    f.write(json.dumps(registro, ensure_ascii=False, sort_keys=True) + "\n")
                    self._ids.add(registro.get("id_medicion"))
                    escritas += 1
                f.flush()
                os.fsync(f.fileno())
        return escritas, duplicadas

    def leer(self, filtros: dict) -> list:
        """Devuelve las líneas que cumplen los filtros. Sin filtros, devuelve todo."""
        if not self.archivo.exists():
            return []
        salida = []
        with self._candado:
            with self.archivo.open("r", encoding="utf-8") as f:
                for linea in f:
                    linea = linea.strip()
                    if not linea:
                        continue
                    try:
                        registro = json.loads(linea)
                    except json.JSONDecodeError:
                        continue
                    if filtros and not _cumple(registro, filtros):
                        continue
                    salida.append(registro)
        return salida

    def resumen(self) -> dict:
        registros = self.leer({})
        por_run, por_lab, por_cond, por_prueba = {}, {}, {}, {}
        for r in registros:
            por_run[r.get("run_id", "?")] = por_run.get(r.get("run_id", "?"), 0) + 1
            por_lab[r.get("laboratorio", "?")] = por_lab.get(r.get("laboratorio", "?"), 0) + 1
            por_cond[r.get("condicion", "?")] = por_cond.get(r.get("condicion", "?"), 0) + 1
            prueba = r.get("prueba") or {}
            nombre = prueba.get("tipo", "?") if isinstance(prueba, dict) else "?"
            por_prueba[nombre] = por_prueba.get(nombre, 0) + 1
        marcas = [r.get("timestamp_utc", "") for r in registros if r.get("timestamp_utc")]
        return {
            "esquema": ESQUEMA,
            "mediciones": len(registros),
            "archivo": str(self.archivo),
            "tamano_bytes": self.archivo.stat().st_size if self.archivo.exists() else 0,
            "primera_utc": min(marcas) if marcas else None,
            "ultima_utc": max(marcas) if marcas else None,
            "por_run": por_run,
            "por_laboratorio": por_lab,
            "por_condicion": por_cond,
            "por_prueba": por_prueba,
        }


def _cumple(registro: dict, filtros: dict) -> bool:
    for campo, valor in filtros.items():
        if not valor:
            continue
        if campo == "desde" and registro.get("timestamp_utc", "") < valor:
            return False
        if campo == "hasta" and registro.get("timestamp_utc", "") > valor:
            return False
        if campo in ("run", "laboratorio", "condicion"):
            clave = {"run": "run_id"}.get(campo, campo)
            if str(registro.get(clave, "")) != str(valor):
                return False
    return True


ALMACEN: Almacen  # se define en main()


# --------------------------------------------------------------------------- #
# Validación
# --------------------------------------------------------------------------- #
def validar(medicion) -> tuple:
    """Devuelve (ok, motivo). No corrige: rechaza lo que no es una medición."""
    if not isinstance(medicion, dict):
        return False, "la medición no es un objeto JSON"
    faltan = [c for c in CAMPOS_OBLIGATORIOS if not medicion.get(c)]
    if faltan:
        return False, "faltan campos obligatorios: " + ", ".join(faltan)
    if not isinstance(medicion.get("prueba"), dict):
        return False, "el campo 'prueba' debe ser un objeto"
    if not str(medicion.get("esquema", "")).startswith("pens-ia/medicion"):
        return False, "esquema desconocido: " + str(medicion.get("esquema"))
    return True, ""


# --------------------------------------------------------------------------- #
# Capacidad: mismo contrato para el servidor de referencia del laboratorio y el VPS
# --------------------------------------------------------------------------- #
def bloque_pseudoaleatorio(semilla: str) -> bytes:
    flujo = hashlib.sha256(semilla.encode("utf-8")).digest()
    bloques = [flujo]
    for _ in range((BLOQUE_CAPACIDAD // len(flujo)) - 1):
        flujo = hashlib.sha256(flujo).digest()
        bloques.append(flujo)
    return b"".join(bloques)[:BLOQUE_CAPACIDAD]


# --------------------------------------------------------------------------- #
# Manejador HTTP
# --------------------------------------------------------------------------- #
class Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"pens-ia-api/{VERSION}"

    def log_message(self, formato, *args):  # registros cortos, sin cabecera de cliente
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), formato % args))

    # -- utilidades ---------------------------------------------------------
    def _json(self, codigo: int, carga: dict, extra: dict = None):
        cuerpo = json.dumps(carga, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(cuerpo)

    def _texto(self, codigo: int, cuerpo: bytes, tipo: str = "text/plain; charset=utf-8"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def _leer_cuerpo(self, tope: int) -> bytes:
        largo = int(self.headers.get("Content-Length") or 0)
        if largo <= 0:
            return b""
        if largo > tope:
            raise ValueError(f"cuerpo de {largo} bytes excede el máximo {tope}")
        restante = largo
        partes = []
        while restante > 0:
            trozo = self.rfile.read(min(65536, restante))
            if not trozo:
                break
            partes.append(trozo)
            restante -= len(trozo)
        return b"".join(partes)

    def _parametros(self):
        partes = urlparse(self.path)
        return partes.path.rstrip("/") or "/", parse_qs(partes.query)

    # -- GET ----------------------------------------------------------------
    def do_GET(self):
        ruta, params = self._parametros()
        try:
            if ruta in ("/v1/saludo", "/v1/salud"):
                return self._json(200, {
                    "servicio": "pens-ia-api",
                    "version": VERSION,
                    "esquema": ESQUEMA,
                    "hora_utc": datetime.now(timezone.utc).isoformat(),
                    "rutas": ["GET /v1/saludo", "POST /v1/mediciones", "GET /v1/mediciones",
                              "GET /v1/resumen", "GET /v1/capacidad?bytes=N", "POST /v1/capacidad"],
                })
            if ruta == "/v1/resumen":
                return self._json(200, ALMACEN.resumen())
            if ruta == "/v1/mediciones":
                filtros = {
                    "run": (params.get("run") or [""])[0],
                    "laboratorio": (params.get("laboratorio") or [""])[0],
                    "desde": (params.get("desde") or [""])[0],
                    "hasta": (params.get("hasta") or [""])[0],
                }
                registros = ALMACEN.leer({k: v for k, v in filtros.items() if v})
                if (params.get("formato") or [""])[0] == "json":
                    return self._json(200, {"mediciones": registros, "total": len(registros)})
                cuerpo = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n"
                                 for r in registros).encode("utf-8")
                return self._texto(200, cuerpo, "application/x-ndjson; charset=utf-8")
            if ruta == "/v1/capacidad":
                return self._capacidad_bajada(params)
            return self._json(404, {"error": "ruta no encontrada", "ruta": ruta})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # noqa: BLE001 — cualquier fallo no debe tumbar el servicio
            return self._json(500, {"error": "fallo interno", "detalle": str(exc)})

    def _capacidad_bajada(self, params):
        try:
            pedidos = int((params.get("bytes") or ["1048576"])[0])
        except ValueError:
            return self._json(400, {"error": "el parámetro bytes debe ser entero"})
        if pedidos < 1 or pedidos > MAX_BYTES_CAPACIDAD:
            return self._json(400, {
                "error": "bytes fuera de rango",
                "minimo": 1, "maximo": MAX_BYTES_CAPACIDAD})
        bloque = bloque_pseudoaleatorio((params.get("semilla") or ["pens-ia"])[0])
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(pedidos))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        restante = pedidos
        while restante > 0:
            trozo = bloque[: min(len(bloque), restante)]
            self.wfile.write(trozo)
            restante -= len(trozo)
        self.close_connection = True

    # -- POST ---------------------------------------------------------------
    def do_POST(self):
        ruta, _ = self._parametros()
        try:
            if ruta == "/v1/mediciones":
                return self._recibir_mediciones()
            if ruta == "/v1/capacidad":
                return self._capacidad_subida()
            return self._json(404, {"error": "ruta no encontrada", "ruta": ruta})
        except ValueError as exc:
            return self._json(413 if "excede" in str(exc) else 400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": "fallo interno", "detalle": str(exc)})

    def _recibir_mediciones(self):
        crudo = self._leer_cuerpo(MAX_CUERPO_MEDICIONES)
        if not crudo:
            return self._json(400, {"error": "cuerpo vacío"})
        try:
            carga = json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": "JSON inválido", "detalle": str(exc)})
        if isinstance(carga, dict) and "mediciones" in carga:
            lote = carga["mediciones"]
        elif isinstance(carga, list):
            lote = carga
        else:
            lote = [carga]
        if not isinstance(lote, list) or not lote:
            return self._json(400, {"error": "no hay mediciones en el cuerpo"})

        aceptadas, rechazadas = [], []
        for m in lote:
            ok, motivo = validar(m)
            if ok:
                aceptadas.append(m)
            else:
                rechazadas.append({
                    "id_medicion": (m or {}).get("id_medicion") if isinstance(m, dict) else None,
                    "motivo": motivo})
        escritas, duplicadas = ALMACEN.agregar(aceptadas)
        return self._json(202 if not rechazadas else 207, {
            "recibidas": len(lote),
            "aceptadas": escritas,
            "duplicadas": duplicadas,
            "rechazadas": rechazadas,
            "total_acumulado": len(ALMACEN._ids),
        })

    def _capacidad_subida(self):
        t0 = time.monotonic()
        largo = int(self.headers.get("Content-Length") or 0)
        if largo < 0 or largo > MAX_BYTES_CAPACIDAD:
            return self._json(413, {"error": "cuerpo fuera de rango",
                                    "maximo": MAX_BYTES_CAPACIDAD})
        restante = largo
        while restante > 0:
            trozo = self.rfile.read(min(65536, restante))
            if not trozo:
                break
            restante -= len(trozo)
        recibidos = largo - restante
        return self._json(200, {
            "bytes_recibidos": recibidos,
            "ms_servidor": round((time.monotonic() - t0) * 1000.0, 3),
        })


class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# --------------------------------------------------------------------------- #
# Arranque
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    global ALMACEN
    p = argparse.ArgumentParser(
        description="API recolectora de mediciones del proyecto de conectividad EPIIS.")
    p.add_argument("--host", default=os.environ.get("API_HOST", "0.0.0.0"))
    p.add_argument("--puerto", type=int, default=int(os.environ.get("API_PUERTO", "8080")))
    p.add_argument("--datos", default=os.environ.get(
        "API_DATOS", str(Path(__file__).resolve().parent.parent / "datos")))
    args = p.parse_args(argv)

    ALMACEN = Almacen(Path(args.datos).expanduser().resolve())
    servidor = Servidor((args.host, args.puerto), Manejador)

    def _detener(_sig, _frm):
        threading.Thread(target=servidor.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _detener)
        except (ValueError, OSError):
            pass

    print(f"pens-ia-api {VERSION} escuchando en http://{args.host}:{args.puerto}", flush=True)
    print(f"datos: {ALMACEN.archivo}", flush=True)
    try:
        servidor.serve_forever(poll_interval=0.5)
    finally:
        servidor.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
