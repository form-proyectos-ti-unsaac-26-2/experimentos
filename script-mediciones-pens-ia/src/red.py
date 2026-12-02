#!/usr/bin/env python3
"""Sondas del sistema operativo: ping, DNS, configuración de red y DHCP.

Todo lo que depende del SO está aquí y falla "cerrado": si un dato no se puede
obtener, se registra None con el motivo, nunca un valor supuesto. El laboratorio
usa Windows (las guías del curso enseñan `ipconfig` y `ping` en consola de
Windows), y el VPS y las máquinas de apoyo usan Linux; por eso hay dos caminos y
un tercero de respaldo.
"""

from __future__ import annotations

import platform
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from comun import estadisticas

TIEMPO_MAXIMO_CMD = 30
RE_TIEMPO = re.compile(r"(?:tiempo|time)\s*[=<]\s*([0-9]+(?:[.,][0-9]+)?)\s*ms", re.IGNORECASE)


def plataforma() -> str:
    sistema = platform.system().lower()
    if sistema.startswith("win"):
        return "windows"
    if sistema == "linux":
        return "linux"
    if sistema == "darwin":
        return "macos"
    return "otro"


def ejecutar(comando, tiempo=TIEMPO_MAXIMO_CMD):
    """Ejecuta un comando del sistema y devuelve (código, salida combinada)."""
    try:
        proceso = subprocess.run(comando, capture_output=True, timeout=tiempo,
                                 check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, f"{type(exc).__name__}: {exc}"
    salida = (proceso.stdout or b"") + (proceso.stderr or b"")
    return proceso.returncode, salida.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# Ping ICMP con la herramienta del curso (guía 02: ping en consola)
# --------------------------------------------------------------------------- #
def ping_icmp(destino: str, paquetes: int = 20, espera_ms: int = 1000) -> dict:
    sistema = plataforma()
    if sistema == "windows":
        argumentos = ["ping", "-n", str(paquetes), "-w", str(espera_ms), destino]
    else:
        intervalo = ["-i", "0.2"] if sistema == "linux" else []
        argumentos = ["ping", "-n", "-c", str(paquetes),
                      "-W", str(max(1, round(espera_ms / 1000)))] + intervalo + [destino]

    inicio = time.monotonic()
    codigo, salida = ejecutar(argumentos, tiempo=max(15, paquetes * 2))
    duracion = (time.monotonic() - inicio) * 1000.0

    tiempos = [float(t.replace(",", ".")) for t in RE_TIEMPO.findall(salida)]
    recibidos = len(tiempos)
    perdida = round(100.0 * (paquetes - recibidos) / paquetes, 3) if paquetes else None
    errores = []
    for marca in ("agotado", "inaccesible", "timed out", "unreachable",
                  "no se puede acceder", "100% packet loss", "100% perdidos"):
        if marca in salida.lower():
            errores.append(marca)

    return {
        "metodo": "ping_cli",
        "comando": " ".join(argumentos),
        "destino": destino,
        "enviados": paquetes,
        "recibidos": recibidos,
        "perdida_pct": perdida,
        "duracion_total_ms": round(duracion, 2),
        "estadisticas_ms": estadisticas(tiempos),
        "muestras_ms": [round(t, 3) for t in tiempos],
        "codigo_salida": codigo,
        "marcas_de_error": sorted(set(errores)),
        "exito": recibidos > 0,
        "nota": None if recibidos else "sin respuestas ICMP: puede ser filtrado, "
                                        "no necesariamente un enlace caído",
    }


# --------------------------------------------------------------------------- #
# DNS: el mismo resolutor que usan los estudiantes
# --------------------------------------------------------------------------- #
def resolver_dns(nombre: str, intentos: int = 3) -> dict:
    tiempos, errores, direcciones = [], [], []
    for _ in range(max(1, intentos)):
        inicio = time.monotonic()
        try:
            infos = socket.getaddrinfo(nombre, None)
            tiempos.append((time.monotonic() - inicio) * 1000.0)
            for familia, _, _, _, direccion in infos:
                if direccion and direccion[0] not in direcciones:
                    direcciones.append(direccion[0])
                    _ = familia
        except (socket.gaierror, OSError) as exc:
            errores.append(str(exc))
    return {
        "metodo": "getaddrinfo",
        "nombre": nombre,
        "intentos": intentos,
        "exitos": len(tiempos),
        "estadisticas_ms": estadisticas(tiempos),
        "direcciones": direcciones[:4],
        "error": errores[0] if errores else None,
        "exito": bool(tiempos),
    }


# --------------------------------------------------------------------------- #
# Configuración de red del equipo
# --------------------------------------------------------------------------- #
def _buscar(patron: str, texto: str):
    encontrado = re.search(patron, texto, re.IGNORECASE)
    return encontrado.group(1).strip() if encontrado else None


def _ipv4_local():
    """Dirección local usada para salir: no envía tráfico (UDP sin conectar de verdad)."""
    for objetivo in ("200.48.82.6", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(1.0)
                s.connect((objetivo, 53))
                return s.getsockname()[0]
        except OSError:
            continue
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return None


def _bloques_ipconfig_windows(salida: str) -> list:
    """Separa `ipconfig /all` en bloques por adaptador."""
    bloques, actual = [], None
    for linea in salida.splitlines():
        if not linea.strip():
            continue
        if linea[0] not in " \t" and linea.rstrip().endswith(":"):
            actual = {"adaptador": linea.strip().rstrip(":"), "lineas": []}
            bloques.append(actual)
            continue
        if actual is not None:
            actual["lineas"].append(linea)
    return bloques


def _red_windows() -> dict:
    datos = {"metodo": "ipconfig", "interfaz": None, "tipo_enlace": "desconocido"}
    codigo, salida = ejecutar(["ipconfig", "/all"])
    if codigo != 0 or not salida.strip():
        datos["error"] = "ipconfig /all no devolvió datos"
        return datos

    bloques = _bloques_ipconfig_windows(salida)
    elegido = None
    for bloque in bloques:
        texto = "\n".join(bloque["lineas"])
        puerta = _buscar(r"(?:Puerta de enlace predeterminada|Default Gateway)[^:]*:\s*([0-9.]+)",
                         texto)
        if puerta:
            elegido = (bloque, texto, puerta)
            break
    if elegido is None and bloques:
        elegido = (bloques[0], "\n".join(bloques[0]["lineas"]), None)
    if elegido is None:
        datos["error"] = "no se reconoció ningún adaptador en ipconfig /all"
        return datos

    bloque, texto, puerta = elegido
    adaptador = bloque["adaptador"]
    datos["interfaz"] = adaptador
    datos["puerta_enlace"] = puerta
    datos["ipv4"] = _buscar(r"(?:Dirección IPv4|IPv4 Address|Dirección IP)[^:]*:\s*([0-9.]+)",
                            texto) or _ipv4_local()
    datos["mascara"] = _buscar(r"(?:Máscara de subred|Subnet Mask)[^:]*:\s*([0-9.]+)", texto)
    dhcp_texto = _buscar(r"(?:DHCP habilitado|DHCP Enabled)[^:]*:\s*(\S+)", texto)
    datos["dhcp_habilitado"] = None if dhcp_texto is None else dhcp_texto.lower() in (
        "sí", "si", "yes", "true", "activado")
    datos["dhcp_servidor"] = _buscar(r"(?:Servidor DHCP|DHCP Server)[^:]*:\s*([0-9.]+)", texto)
    datos["concesion_obtenida"] = _buscar(
        r"(?:Concesión obtenida|Lease Obtained)[^:]*:\s*(.+)", texto)
    datos["concesion_expira"] = _buscar(
        r"(?:Concesión expira|Lease Expires)[^:]*:\s*(.+)", texto)
    datos["dns_servidores"] = re.findall(
        r"(?:Servidores DNS|DNS Servers)[^:]*:\s*([0-9a-fA-F:.]+)", texto)

    minusculas = adaptador.lower()
    if any(m in minusculas for m in ("inalámbric", "inalambric", "wireless", "wi-fi", "wifi")):
        datos["tipo_enlace"] = "wifi"
    elif "ethernet" in minusculas or "ethernet" in minusculas:
        datos["tipo_enlace"] = "ethernet"

    datos.update(_wifi_windows())
    if datos["tipo_enlace"] != "wifi":
        datos["tasa_enlace_mbps"] = _tasa_windows(adaptador)
    if datos.get("ipv4"):
        datos["apipa"] = datos["ipv4"].startswith("169.254.")
    return datos


def _wifi_windows() -> dict:
    codigo, salida = ejecutar(["netsh", "wlan", "show", "interfaces"])
    if codigo != 0 or not salida.strip():
        return {}
    interfaz = _buscar(r"^\s*(?:Nombre|Name)\s*:\s*(.+)$", salida)
    ssid = _buscar(r"^\s*SSID\s*:\s*(.+)$", salida)
    if ssid and ssid.strip().lower() in ("", "no asociado", "not associated"):
        ssid = None
    senal = _buscar(r"(?:Señal|Signal)\s*:\s*([0-9]+)\s*%", salida)
    rx = _buscar(r"(?:Velocidad de recepción|Receive rate)[^:]*:\s*([0-9.,]+)", salida)
    tx = _buscar(r"(?:Velocidad de transmisión|Transmit rate)[^:]*:\s*([0-9.,]+)", salida)
    datos = {}
    if ssid:
        datos["ssid"] = ssid
    if senal:
        datos["senal_pct"] = int(senal)
    if rx or tx:
        valores = []
        for v in (rx, tx):
            if v:
                try:
                    valores.append(float(v.replace(",", ".")))
                except ValueError:
                    pass
        if valores:
            datos["tasa_enlace_mbps"] = round(max(valores), 2)
    if interfaz:
        datos["interfaz_wifi"] = interfaz
    return datos


def _tasa_windows(adaptador: str):
    codigo, salida = ejecutar([
        "powershell", "-NoProfile", "-Command",
        "Get-NetAdapter | Select-Object Name,LinkSpeed | ConvertTo-Csv -NoTypeInformation"],
        tiempo=20)
    if codigo != 0 or not salida.strip():
        return None
    for linea in salida.splitlines():
        partes = [p.strip('"') for p in linea.split(",")]
        if len(partes) >= 2 and partes[0].strip().lower() == adaptador.strip().lower():
            coincide = re.search(r"([0-9.,]+)\s*(Gbps|Mbps|Kbps)", partes[1])
            if coincide:
                valor = float(coincide.group(1).replace(",", "."))
                factor = {"gbps": 1000.0, "mbps": 1.0, "kbps": 0.001}[coincide.group(2).lower()]
                return round(valor * factor, 2)
    return None


def _red_linux() -> dict:
    datos = {"metodo": "ip", "interfaz": None, "tipo_enlace": "desconocido"}
    codigo, ruta = ejecutar(["ip", "route", "show", "default"])
    interfaz = _buscar(r"default\s+via\s+\S+\s+dev\s+(\S+)", ruta) if codigo == 0 else None
    puerta = _buscar(r"default\s+via\s+([0-9.]+)", ruta) if codigo == 0 else None
    datos["interfaz"] = interfaz
    datos["puerta_enlace"] = puerta
    datos["proto_ruta"] = "dhcp" if re.search(r"proto\s+dhcp", ruta or "") else None

    if interfaz:
        codigo, direcciones = ejecutar(["ip", "-4", "addr", "show", "dev", interfaz])
        if codigo == 0:
            datos["ipv4"] = _buscar(r"inet\s+([0-9.]+)/", direcciones)
            datos["mascara"] = _buscar(r"inet\s+[0-9.]+/([0-9]+)", direcciones)
            datos["dhcp_por_marca_dynamic"] = bool(
                re.search(r"\binet\s+\S+\s+.*\bdynamic\b", direcciones))
            datos["dhcp_habilitado"] = datos["dhcp_por_marca_dynamic"] or None
        if Path(f"/sys/class/net/{interfaz}/wireless").exists() or interfaz.startswith(("wl", "wlan")):
            datos["tipo_enlace"] = "wifi"
            datos.update(_wifi_linux(interfaz))
        else:
            datos["tipo_enlace"] = "ethernet"
            datos["tasa_enlace_mbps"] = _tasa_linux(interfaz)
    else:
        datos["ipv4"] = _ipv4_local()

    if not datos.get("puerta_enlace") and datos.get("ipv4"):
        partes = datos["ipv4"].split(".")
        if len(partes) == 4:
            datos["puerta_enlace_inferida"] = ".".join(partes[:3] + ["1"])
    datos["dns_servidores"] = _dns_linux()
    if datos.get("ipv4"):
        datos["apipa"] = datos["ipv4"].startswith("169.254.")
    return datos


def _wifi_linux(interfaz: str) -> dict:
    datos = {}
    codigo, salida = ejecutar(["iw", "dev", interfaz, "link"], tiempo=10)
    if codigo == 0:
        ssid = _buscar(r"SSID:\s*(.+)", salida)
        senal = _buscar(r"signal:\s*(-[0-9]+)", salida)
        if ssid:
            datos["ssid"] = ssid.strip()
        if senal:
            datos["senal_dbm"] = int(senal)
        tasa = _buscar(r"tx bitrate:\s*([0-9.]+)\s*MBit/s", salida)
        if tasa:
            datos["tasa_enlace_mbps"] = float(tasa)
    return datos


def _tasa_linux(interfaz: str):
    try:
        return float(Path(f"/sys/class/net/{interfaz}/speed").read_text().strip())
    except (OSError, ValueError):
        return None


def _dns_linux() -> list:
    try:
        texto = Path("/etc/resolv.conf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return re.findall(r"^nameserver\s+(\S+)", texto, re.MULTILINE)[:3]


def info_enlace() -> dict:
    """Retrato de la configuración de red del equipo en este instante."""
    sistema = plataforma()
    try:
        if sistema == "windows":
            datos = _red_windows()
        elif sistema == "linux":
            datos = _red_linux()
        else:
            datos = {"metodo": "no_soportado", "interfaz": None,
                     "tipo_enlace": "desconocido", "ipv4": _ipv4_local(),
                     "nota": f"sistema {sistema} sin sonda específica"}
    except Exception as exc:  # noqa: BLE001 — una sonda rota no debe abortar la corrida
        datos = {"metodo": "error", "error": f"{type(exc).__name__}: {exc}",
                 "tipo_enlace": "desconocido"}
    datos.setdefault("ipv4", _ipv4_local())
    datos["so"] = platform.system()
    datos["so_version"] = platform.release()
    datos["hostname"] = socket.gethostname()
    datos["hora_sonda"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return datos


# --------------------------------------------------------------------------- #
# DHCP
# --------------------------------------------------------------------------- #
def estado_dhcp(info: dict) -> dict:
    """Evidencia pasiva para RF-01: ¿el equipo recibió IP automática o manual?"""
    ipv4 = info.get("ipv4")
    habilitado = info.get("dhcp_habilitado")
    apipa = bool(ipv4 and str(ipv4).startswith("169.254."))
    if apipa:
        clasificacion = "sin_concesion_apipa"
    elif habilitado is True:
        clasificacion = "automatica"
    elif habilitado is False:
        clasificacion = "manual_o_estatica"
    else:
        clasificacion = "indeterminada"
    return {
        "clasificacion": clasificacion,
        "dhcp_habilitado": habilitado,
        "servidor_dhcp": info.get("dhcp_servidor"),
        "concesion_obtenida": info.get("concesion_obtenida"),
        "concesion_expira": info.get("concesion_expira"),
        "apipa": apipa,
        "ipv4": ipv4,
        "puerta_enlace": info.get("puerta_enlace") or info.get("puerta_enlace_inferida"),
        "tipo_enlace": info.get("tipo_enlace"),
        "exito": clasificacion in ("automatica", "manual_o_estatica", "sin_concesion_apipa"),
        "nota": "clasificación derivada de la configuración observada; no prueba que "
                "DHCP haya fallado, solo el estado en este instante",
    }


def renovar_dhcp(interfaz) -> dict:
    """Renovación forzada (intrusiva). Solo con autorización explícita.

    Mide lo que RF-01 pide: tiempo desde que el puerto se activa hasta recibir una
    configuración IPv4 válida. Corta la red unos segundos: no se ejecuta por defecto.
    """
    sistema = plataforma()
    inicio = time.monotonic()
    if sistema == "windows":
        if not interfaz:
            return {"exito": False, "error": "sin adaptador identificado",
                    "metodo": "ipconfig"}
        ejecutar(["ipconfig", "/release", interfaz], tiempo=30)
        codigo, salida = ejecutar(["ipconfig", "/renew", interfaz], tiempo=60)
    elif sistema == "linux":
        if not Path("/sbin/dhclient").exists() and not Path("/usr/sbin/dhclient").exists():
            return {"exito": False, "error": "dhclient no disponible", "metodo": "dhclient"}
        if not interfaz:
            return {"exito": False, "error": "sin interfaz identificada", "metodo": "dhclient"}
        ejecutar(["dhclient", "-r", interfaz], tiempo=30)
        codigo, salida = ejecutar(["dhclient", interfaz], tiempo=60)
    else:
        return {"exito": False, "error": f"sistema {sistema} no soportado",
                "metodo": "no_soportado"}

    duracion = (time.monotonic() - inicio) * 1000.0
    despues = info_enlace()
    valida = bool(despues.get("ipv4")) and not str(despues.get("ipv4")).startswith("169.254.")
    return {
        "metodo": "release_renew",
        "ms_hasta_configuracion": round(duracion, 1),
        "ipv4_obtenida": despues.get("ipv4"),
        "concesion_obtenida": despues.get("concesion_obtenida"),
        "dhcp_servidor": despues.get("dhcp_servidor"),
        "exito": bool(valida),
        "codigo_salida": codigo,
        "nota": "medición intrusiva: el equipo quedó sin red durante la renovación",
        "salida_recortada": (salida or "")[:400],
    }


if __name__ == "__main__":  # sonda manual rápida
    from json import dumps

    print(dumps(info_enlace(), ensure_ascii=False, indent=2))
    if len(sys.argv) > 1:
        print(dumps(ping_icmp(sys.argv[1], paquetes=4), ensure_ascii=False, indent=2))
