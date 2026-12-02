#!/usr/bin/env python3
"""Servidor de referencia del laboratorio (rol opcional "servidor local").

Motivo: separar el rendimiento del tramo local del de la salida a Internet. Un
equipo del laboratorio atiende este servidor; los demás miden contra él por la
misma red (misma VLAN, mismos AP y switch) que el proyecto interviene. Así el
tramo local queda medido sin atravesar el enlace de la UNSAAC, que está fuera del
alcance del proyecto.

Implementa el mismo contrato que la API del VPS para la capacidad, de modo que el
cliente sea idéntico en los dos caminos y las cifras sean comparables:

  GET  /v1/saludo
  GET  /v1/capacidad?bytes=N   -> N bytes de bajada
  POST /v1/capacidad           -> confirma bytes recibidos (subida)

No almacena mediciones: es solo una referencia de rendimiento.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import signal
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VERSION = "1.0.0"
MAX_BYTES = 64 * 1024 * 1024
BLOQUE = 65536


def bloque(semilla: str) -> bytes:
    flujo = hashlib.sha256(semilla.encode("utf-8")).digest()
    partes = [flujo]
    for _ in range((BLOQUE // len(flujo)) - 1):
        flujo = hashlib.sha256(flujo).digest()
        partes.append(flujo)
    return b"".join(partes)[:BLOQUE]


class Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"pens-ia-referencia/{VERSION}"

    def log_message(self, formato, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), formato % args))

    def _json(self, codigo: int, carga: dict):
        cuerpo = json.dumps(carga, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        partes = urlparse(self.path)
        ruta = partes.path.rstrip("/") or "/"
        if ruta == "/v1/saludo":
            anfitrion = socket.gethostname()
            try:
                direccion = socket.gethostbyname(anfitrion)
            except OSError:
                direccion = None
            return self._json(200, {
                "servicio": "pens-ia-referencia", "version": VERSION,
                "hora_utc": datetime.now(timezone.utc).isoformat(),
                "hostname": anfitrion, "ip_local": direccion,
                "rol": "servidor de referencia del tramo local",
            })
        if ruta == "/v1/capacidad":
            params = parse_qs(partes.query)
            try:
                pedidos = int((params.get("bytes") or ["1048576"])[0])
            except ValueError:
                return self._json(400, {"error": "bytes debe ser entero"})
            if not 1 <= pedidos <= MAX_BYTES:
                return self._json(400, {"error": "bytes fuera de rango",
                                        "maximo": MAX_BYTES})
            datos = bloque((params.get("semilla") or ["pens-ia"])[0])
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(pedidos))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            restante = pedidos
            while restante > 0:
                trozo = datos[: min(len(datos), restante)]
                self.wfile.write(trozo)
                restante -= len(trozo)
            self.close_connection = True
            return
        return self._json(404, {"error": "ruta no encontrada", "ruta": ruta})

    def do_POST(self):
        ruta = urlparse(self.path).path.rstrip("/") or "/"
        if ruta != "/v1/capacidad":
            return self._json(404, {"error": "ruta no encontrada", "ruta": ruta})
        t0 = time.monotonic()
        largo = int(self.headers.get("Content-Length") or 0)
        if largo < 0 or largo > MAX_BYTES:
            return self._json(413, {"error": "cuerpo fuera de rango", "maximo": MAX_BYTES})
        restante = largo
        while restante > 0:
            trozo = self.rfile.read(min(65536, restante))
            if not trozo:
                break
            restante -= len(trozo)
        return self._json(200, {"bytes_recibidos": largo - restante,
                                "ms_servidor": round((time.monotonic() - t0) * 1000.0, 3)})


class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Servidor de referencia del tramo local.")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--puerto", type=int, default=8080)
    args = p.parse_args(argv)
    servidor = Servidor((args.host, args.puerto), Manejador)
    anfitrion = socket.gethostname()
    try:
        ip_local = socket.gethostbyname(anfitrion)
    except OSError:
        ip_local = "<ip-de-este-equipo>"
    print(f"servidor de referencia en http://0.0.0.0:{args.puerto}", flush=True)
    print(f"en las demás máquinas usa: --servidor-local http://{ip_local}:{args.puerto}", flush=True)
    print("Ctrl+C para detener", flush=True)

    def _detener(_s, _f):
        threading.Thread(target=servidor.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _detener)
        except (ValueError, OSError):
            pass
    try:
        servidor.serve_forever(poll_interval=0.5)
    finally:
        servidor.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
