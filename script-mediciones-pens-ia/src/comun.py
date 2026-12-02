#!/usr/bin/env python3
"""Utilidades comunes del experimento: tiempo, estadística, JSONL y .env.

Sin dependencias de terceros. Compatible con Python 3.8+ (el del VPS y el de las
máquinas del laboratorio puede ser más antiguo que el de desarrollo).
"""

from __future__ import annotations

import json
import os
import socket
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ESQUEMA = "pens-ia/medicion/1"
RAIZ = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- #
# Laboratorio por subred
# --------------------------------------------------------------------------- #
def mapa_redes() -> dict:
    """config/redes.json: prefijo de subred -> laboratorio. Vacío si no existe."""
    try:
        return cargar_json(RAIZ / "config" / "redes.json")
    except (OSError, ValueError):
        return {}


def red_del_laboratorio(ipv4: str):
    """Entrada de config/redes.json que cubre esta IPv4, o None."""
    ipv4 = (ipv4 or "").strip()
    if not ipv4:
        return None
    for entrada in mapa_redes().get("redes", []):
        prefijo = str(entrada.get("prefijo") or "").strip()
        if prefijo and ipv4.startswith(prefijo):
            return entrada
    return None


def etiqueta_desde_ip(ipv4: str, laboratorio: str) -> str:
    """Etiqueta única por equipo: las imágenes clonadas comparten hostname."""
    ipv4 = (ipv4 or "").strip()
    if ipv4.count(".") == 3:
        return f"{laboratorio}-{ipv4.rsplit('.', 1)[-1]}"
    return ""

# En consolas de Windows (cp1252) un carácter fuera de esa tabla —una flecha,
# por ejemplo— aborta el informe con UnicodeEncodeError. Se degrada a "?" en vez
# de perder la corrida.
for _flujo in (sys.stdout, sys.stderr):
    if hasattr(_flujo, "reconfigure"):
        _flujo.reconfigure(errors="replace")


# --------------------------------------------------------------------------- #
# Mensajes
# --------------------------------------------------------------------------- #
def msg(texto: str) -> None:
    print(f"[medir] {texto}", flush=True)


def aviso(texto: str) -> None:
    print(f"[medir][aviso] {texto}", file=sys.stderr, flush=True)


def error(texto: str) -> None:
    print(f"[medir][error] {texto}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- #
# Tiempo
# --------------------------------------------------------------------------- #
def ahora() -> dict:
    """Marcas de tiempo: UTC como referencia, local para leer el contexto real."""
    instante = datetime.now(timezone.utc).astimezone()
    utc = instante.astimezone(timezone.utc)
    desfase = instante.utcoffset()
    minutos = int(desfase.total_seconds() // 60) if desfase else 0
    signo = "+" if minutos >= 0 else "-"
    minutos = abs(minutos)
    return {
        "timestamp_utc": utc.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "timestamp_local": instante.replace(microsecond=0).isoformat(),
        "zona_horaria": f"{signo}{minutos // 60:02d}:{minutos % 60:02d}",
        "hora_local": instante.strftime("%H:%M:%S"),
        "fecha_local": instante.strftime("%Y-%m-%d"),
        "epoch": time.time(),
    }


# --------------------------------------------------------------------------- #
# Estadística
# --------------------------------------------------------------------------- #
def percentil(valores: list, p: float):
    """Percentil con interpolación lineal (equivalente al método por defecto de numpy)."""
    limpios = sorted(v for v in valores if v is not None)
    if not limpios:
        return None
    if len(limpios) == 1:
        return float(limpios[0])
    posicion = (len(limpios) - 1) * (p / 100.0)
    inferior = int(posicion)
    superior = min(inferior + 1, len(limpios) - 1)
    fraccion = posicion - inferior
    return float(limpios[inferior] + (limpios[superior] - limpios[inferior]) * fraccion)


def estadisticas(valores, decimales=3) -> dict:
    """Mediana y percentiles como reporte principal (regla 5: no solo promedio)."""
    limpios = [float(v) for v in valores if isinstance(v, (int, float))]
    if not limpios:
        return {"n": 0, "p10": None, "mediana": None, "p90": None,
                "media": None, "minimo": None, "maximo": None, "desv": None}
    redondear = lambda x: None if x is None else round(float(x), decimales)  # noqa: E731
    return {
        "n": len(limpios),
        "p10": redondear(percentil(limpios, 10)),
        "mediana": redondear(percentil(limpios, 50)),
        "p90": redondear(percentil(limpios, 90)),
        "media": redondear(statistics.fmean(limpios)),
        "minimo": redondear(min(limpios)),
        "maximo": redondear(max(limpios)),
        "desv": redondear(statistics.pstdev(limpios)) if len(limpios) > 1 else 0.0,
    }


# --------------------------------------------------------------------------- #
# JSON y JSONL
# --------------------------------------------------------------------------- #
def nuevo_id() -> str:
    return uuid.uuid4().hex[:16]


def escribir_jsonl(ruta: Path, registros: list) -> None:
    """Append puro: nunca se reescribe una línea anterior."""
    if not registros:
        return
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("a", encoding="utf-8") as f:
        for registro in registros:
            f.write(json.dumps(registro, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def leer_jsonl(ruta: Path) -> list:
    registros = []
    if not ruta.exists():
        return registros
    with ruta.open("r", encoding="utf-8") as f:
        for numero, linea in enumerate(f, 1):
            linea = linea.strip()
            if not linea:
                continue
            try:
                registros.append(json.loads(linea))
            except json.JSONDecodeError:
                aviso(f"{ruta.name}:{numero} no es JSON válido; se omite")
    return registros


def cargar_json(ruta: Path) -> dict:
    with ruta.open("r", encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# .env (no versionado) y variables de entorno
# --------------------------------------------------------------------------- #
def leer_env(rutas=None) -> dict:
    """Lee .env sin dependencias. La variable de entorno real manda sobre el archivo."""
    valores = {}
    rutas = rutas or [RAIZ / ".env"]
    for ruta in rutas:
        ruta = Path(ruta)
        if not ruta.is_file():
            continue
        with ruta.open("r", encoding="utf-8", errors="replace") as f:
            for linea in f:
                linea = linea.strip().lstrip("\ufeff")
                if not linea or linea.startswith("#") or "=" not in linea:
                    continue
                clave, valor = linea.split("=", 1)
                clave = clave.strip()
                valor = valor.strip().strip('"').strip("'")
                if clave and clave.replace("_", "").isalnum():
                    valores.setdefault(clave, valor)
    for clave, valor in os.environ.items():
        if clave.isupper():
            valores[clave] = valor
    return valores


def endpoint_mediciones(env: dict):
    return (env.get("RESULTS_ENDPOINT") or "").strip().rstrip("/") or None


def endpoint_capacidad(env: dict):
    """Se deriva de RESULTS_ENDPOINT: cambiar solo el dominio del VPS en .env."""
    explicito = (env.get("CAPACITY_ENDPOINT") or "").strip()
    if explicito:
        return normalizar_capacidad(explicito)
    base = endpoint_mediciones(env)
    if not base:
        return None
    if base.endswith("/v1/mediciones"):
        return base[: -len("/mediciones")] + "/capacidad"
    return normalizar_capacidad(base)


def normalizar_capacidad(url):
    """Acepta http://host:puerto, .../v1/capacidad o .../v1/mediciones y devuelve la de capacidad."""
    limpio = (url or "").strip().rstrip("/")
    if not limpio:
        return None
    if limpio.endswith("/v1/capacidad"):
        return limpio
    if limpio.endswith("/v1/mediciones"):
        return limpio[: -len("/v1/mediciones")] + "/v1/capacidad"
    return limpio + "/v1/capacidad"


def es_equipo_local(url) -> bool:
    """¿La URL apunta a este mismo equipo? Medir el tramo local contra sí mismo no vale."""
    if not url:
        return False
    host = (host_de_url(url) or (None, None))[0]
    if not host:
        return False
    if host.lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    propias = {"127.0.0.1", "::1"}
    try:
        propias.add(socket.gethostbyname(socket.gethostname()))
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(1.0)
            s.connect(("8.8.8.8", 53))
            propias.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        return socket.gethostbyname(host) in propias
    except OSError:
        return False


def host_de_url(url: str):
    """(host, puerto) de una URL http(s), sin dependencias externas."""
    partes = urlparse(url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        return None
    return partes.hostname, partes.port or (443 if partes.scheme == "https" else 80)
