#!/usr/bin/env python3
"""Pruebas de red: latencia TCP, transacciones HTTP reales y capacidad.

El instrumento es el mismo para el tramo local y para la salida a Internet: una
petición HTTP/1.1 medida por fases (DNS, TCP, TLS, primer byte, cuerpo). Cambia el
destino, no el instrumento; por eso las dos cifras son comparables.

No se usan servicios de medición de terceros (speedtest.net y similares): las
transacciones son las que el material del curso exige, y el caudal se mide contra
el servidor de referencia del laboratorio y contra el VPS del proyecto, que son
extremos del propio experimento.
"""

from __future__ import annotations

import os
import socket
import ssl
import time
from urllib.parse import urljoin, urlparse

from comun import estadisticas

AGENTE = "pens-ia-mediciones/1.0 (+experimento conectividad EPIIS)"
MAX_REDIRECCIONES = 5


# --------------------------------------------------------------------------- #
# Utilidades de socket
# --------------------------------------------------------------------------- #
def _resolver(host: str, puerto: int, tiempo_espera: float):
    inicio = time.monotonic()
    infos = socket.getaddrinfo(host, puerto, proto=socket.IPPROTO_TCP)
    ms = (time.monotonic() - inicio) * 1000.0
    familias = {socket.AF_INET6: "IPv6", socket.AF_INET: "IPv4"}
    elegido = infos[0]
    return elegido, ms, [{"familia": familias.get(i[0], str(i[0])), "direccion": i[4][0]}
                         for i in infos[:4]]


def _abrir(url: str, tiempo_espera: float, verificar_tls: bool = True) -> dict:
    """Abre la conexión y devuelve el socket con los tiempos de cada fase."""
    partes = urlparse(url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        return {"error": f"URL no soportada: {url}"}
    puerto = partes.port or (443 if partes.scheme == "https" else 80)
    tiempos = {"dns_ms": None, "tcp_ms": None, "tls_ms": None}

    try:
        (familia, tipo, proto, _, direccion), tiempos["dns_ms"], direcciones = \
            _resolver(partes.hostname, puerto, tiempo_espera)
    except OSError as exc:
        return {"error": f"DNS: {type(exc).__name__}: {exc}"}
    inicio = time.monotonic()
    try:
        sock = socket.socket(familia, tipo, proto)
        sock.settimeout(tiempo_espera)
        sock.connect(direccion)
    except OSError as exc:
        return {"error": f"TCP: {type(exc).__name__}: {exc}", "tiempos": tiempos,
                "direcciones": direcciones}
    tiempos["tcp_ms"] = (time.monotonic() - inicio) * 1000.0
    tiempos["ip_remota"] = direccion[0]

    tls = None
    if partes.scheme == "https":
        contexto = ssl.create_default_context()
        if not verificar_tls:
            contexto.check_hostname = False
            contexto.verify_mode = ssl.CERT_NONE
        inicio = time.monotonic()
        try:
            sock = contexto.wrap_socket(sock, server_hostname=partes.hostname)
        except (ssl.SSLError, OSError) as exc:
            sock.close()
            return {"error": f"TLS: {type(exc).__name__}: {exc}", "tiempos": tiempos,
                    "direcciones": direcciones}
        tiempos["tls_ms"] = (time.monotonic() - inicio) * 1000.0
        try:
            tls = sock.version()
            tiempos["tls_version"] = tls
        except OSError:
            pass
    else:
        tiempos["tls_ms"] = 0.0
    sock.settimeout(tiempo_espera)
    return {"socket": sock, "tiempos": tiempos, "direcciones": direcciones,
            "partes": partes, "puerto": puerto}


def _peticion(metodo: str, partes, puerto: int, cuerpo: bytes = None,
              tipo_contenido: str = None) -> bytes:
    ruta = partes.path or "/"
    if partes.query:
        ruta += "?" + partes.query
    host = partes.hostname if puerto in (80, 443) else f"{partes.hostname}:{puerto}"
    lineas = [f"{metodo} {ruta} HTTP/1.1", f"Host: {host}", f"User-Agent: {AGENTE}",
              "Accept: */*", "Accept-Encoding: identity", "Connection: close"]
    if cuerpo is not None:
        lineas.append(f"Content-Length: {len(cuerpo)}")
        lineas.append(f"Content-Type: {tipo_contenido or 'application/octet-stream'}")
    return ("\r\n".join(lineas) + "\r\n\r\n").encode("ascii") + (cuerpo or b"")


def _leer_cabeceras(sock, tiempo_espera: float, tope: int = 65536):
    """Devuelve (cabeceras, ttfb_ms, resto, instante_del_primer_byte)."""
    acumulado = b""
    primer_byte = None
    inicio = time.monotonic()
    while b"\r\n\r\n" not in acumulado:
        fragmento = sock.recv(4096)
        if not fragmento:
            break
        if primer_byte is None:
            primer_byte = time.monotonic()
        acumulado += fragmento
        if len(acumulado) > tope:
            break
    cabeceras, _, resto = acumulado.partition(b"\r\n\r\n")
    ttfb = (primer_byte - inicio) * 1000.0 if primer_byte else None
    return cabeceras.decode("iso-8859-1", errors="replace"), ttfb, resto, primer_byte


def _cabecera(cabeceras: str, nombre: str):
    for linea in cabeceras.splitlines()[1:]:
        if ":" in linea:
            clave, valor = linea.split(":", 1)
            if clave.strip().lower() == nombre.lower():
                return valor.strip()
    return None


def _estado_http(cabeceras: str):
    partes = cabeceras.split(" ")[1:2]
    return int(partes[0]) if partes and partes[0].isdigit() else None


def _vaciar(sock, tope: int, tiempo_espera: float):
    """Lee el cuerpo hasta `tope` bytes o hasta que se cierre la conexión."""
    recibidos = 0
    while recibidos < tope:
        try:
            fragmento = sock.recv(min(65536, tope - recibidos))
        except (socket.timeout, ssl.SSLError, OSError):
            break
        if not fragmento:
            break
        recibidos += len(fragmento)
    return recibidos


# --------------------------------------------------------------------------- #
# Transacción HTTP medida por fases (una sola vez, con redirecciones)
# --------------------------------------------------------------------------- #
def peticion_http(url: str, tope_bytes: int = 1572864, tiempo_espera: float = 15.0,
                  verificar_tls: bool = True) -> dict:
    resultado = {
        "url": url, "url_final": url, "metodo": "GET", "exito": False,
        "exito_contenido": False, "estado_http": None, "redirecciones": 0,
        "dns_ms": None, "tcp_ms": None, "tls_ms": None, "ttfb_ms": None,
        "total_ms": None, "bytes": 0, "mbps_total": None, "mbps_ventana": None,
        "content_type": None, "tls_version": None, "ip_remota": None, "error": None,
    }
    inicio_global = time.monotonic()
    actual = url
    for salto in range(MAX_REDIRECCIONES + 1):
        conexion = _abrir(actual, tiempo_espera, verificar_tls)
        if "error" in conexion:
            resultado["error"] = conexion["error"]
            resultado["total_ms"] = round((time.monotonic() - inicio_global) * 1000.0, 2)
            return resultado
        sock = conexion["socket"]
        tiempos = conexion["tiempos"]
        partes = conexion["partes"]
        if salto == 0:
            resultado.update({"dns_ms": round(tiempos["dns_ms"], 2) if tiempos["dns_ms"] else None,
                              "tcp_ms": round(tiempos["tcp_ms"], 2) if tiempos["tcp_ms"] else None,
                              "tls_ms": round(tiempos["tls_ms"], 2) if tiempos["tls_ms"] is not None else None,
                              "tls_version": tiempos.get("tls_version"),
                              "ip_remota": tiempos.get("ip_remota")})
        try:
            sock.sendall(_peticion("GET", partes, conexion["puerto"]))
            cabeceras, ttfb, resto, primer_byte = _leer_cabeceras(sock, tiempo_espera)
        except (socket.timeout, ssl.SSLError, OSError) as exc:
            resultado["error"] = f"envío/lectura: {type(exc).__name__}: {exc}"
            sock.close()
            resultado["total_ms"] = round((time.monotonic() - inicio_global) * 1000.0, 2)
            return resultado

        estado = _estado_http(cabeceras)
        if salto == 0:
            resultado["ttfb_ms"] = round(ttfb, 2) if ttfb is not None else None
            resultado["estado_http"] = estado
            resultado["content_type"] = _cabecera(cabeceras, "Content-Type")
        ubicacion = _cabecera(cabeceras, "Location")
        if estado in (301, 302, 303, 307, 308) and ubicacion:
            sock.close()
            actual = urljoin(actual, ubicacion)
            resultado["redirecciones"] += 1
            continue

        largo = _cabecera(cabeceras, "Content-Length")
        objetivo = tope_bytes
        if largo and largo.isdigit():
            objetivo = min(int(largo), tope_bytes)
        if resto:
            bytes_cuerpo = min(len(resto), objetivo)
            bytes_cuerpo += _vaciar(sock, max(0, objetivo - bytes_cuerpo), tiempo_espera)
        else:
            bytes_cuerpo = _vaciar(sock, objetivo, tiempo_espera)
        fin = time.monotonic()
        sock.close()

        total_ms = (fin - inicio_global) * 1000.0
        ventana_ms = ((fin - primer_byte) * 1000.0) if primer_byte else total_ms
        resultado.update({
            "url_final": actual,
            "estado_http": estado,
            "bytes": bytes_cuerpo,
            "total_ms": round(total_ms, 2),
            "mbps_total": round(bytes_cuerpo * 8 / 1e6 / (total_ms / 1000.0), 4) if total_ms > 0 else None,
            "mbps_ventana": round(bytes_cuerpo * 8 / 1e6 / (ventana_ms / 1000.0), 4) if ventana_ms > 0 else None,
            "exito": estado is not None,
            "exito_contenido": bool(estado and 100 <= estado < 400 and bytes_cuerpo > 0),
        })
        return resultado

    resultado["error"] = "demasiadas redirecciones"
    resultado["total_ms"] = round((time.monotonic() - inicio_global) * 1000.0, 2)
    return resultado


# --------------------------------------------------------------------------- #
# Capacidad (bajada y subida) contra un extremo del experimento
# --------------------------------------------------------------------------- #
def url_capacidad(base: str, bytes_objetivo: int, semilla: str = "pens-ia") -> str:
    separador = "&" if "?" in base else "?"
    return f"{base}{separador}bytes={int(bytes_objetivo)}&semilla={semilla}"


def capacidad_bajada(base: str, bytes_objetivo: int = 4194304,
                     tiempo_espera: float = 40.0, semilla: str = "pens-ia",
                     verificar_tls: bool = True) -> dict:
    url = url_capacidad(base, bytes_objetivo, semilla)
    crudo = peticion_http(url, tope_bytes=bytes_objetivo + 1, tiempo_espera=tiempo_espera,
                          verificar_tls=verificar_tls)
    resultado = {
        "sentido": "bajada",
        "url": base,
        "bytes_solicitados": bytes_objetivo,
        "bytes": crudo["bytes"],
        "panorama_completo": crudo["bytes"] >= bytes_objetivo,
        "dns_ms": crudo["dns_ms"], "tcp_ms": crudo["tcp_ms"], "tls_ms": crudo["tls_ms"],
        "ttfb_ms": crudo["ttfb_ms"], "total_ms": crudo["total_ms"],
        "mbps": crudo["mbps_total"], "mbps_ventana": crudo["mbps_ventana"],
        "estado_http": crudo["estado_http"], "ip_remota": crudo["ip_remota"],
        "error": crudo["error"],
        "exito": bool(crudo["exito"] and crudo["bytes"] >= bytes_objetivo),
        "nota": None if crudo["bytes"] >= bytes_objetivo else
                "transferencia incompleta: el caudal se calcula sobre lo recibido",
    }
    if resultado["mbps"] is None and resultado["bytes"]:
        resultado["mbps"] = 0.0
    return resultado


def capacidad_subida(base: str, bytes_objetivo: int = 2097152,
                     tiempo_espera: float = 60.0, verificar_tls: bool = True) -> dict:
    resultado = {"sentido": "subida", "url": base, "bytes_objetivo": bytes_objetivo,
                 "bytes_confirmados": None, "ms_envio": None, "total_ms": None,
                 "mbps": None, "error": None, "exito": False, "estado_http": None,
                 "dns_ms": None, "tcp_ms": None, "tls_ms": None, "ttfb_ms": None}
    bloque = os.urandom(min(65536, max(1024, bytes_objetivo)))
    cuerpo = (bloque * (bytes_objetivo // len(bloque) + 1))[:bytes_objetivo]

    conexion = _abrir(base, tiempo_espera, verificar_tls)
    if "error" in conexion:
        resultado["error"] = conexion["error"]
        return resultado
    sock, tiempos, partes = conexion["socket"], conexion["tiempos"], conexion["partes"]
    resultado.update({"dns_ms": round(tiempos["dns_ms"], 2) if tiempos["dns_ms"] else None,
                      "tcp_ms": round(tiempos["tcp_ms"], 2) if tiempos["tcp_ms"] else None,
                      "tls_ms": round(tiempos["tls_ms"], 2) if tiempos["tls_ms"] is not None else None})
    inicio = time.monotonic()
    try:
        sock.sendall(_peticion("POST", partes, conexion["puerto"], cuerpo))
        ms_envio = (time.monotonic() - inicio) * 1000.0
        cabeceras, ttfb, resto, _ = _leer_cabeceras(sock, tiempo_espera)
        respuesta = resto
        largo = _cabecera(cabeceras, "Content-Length")
        faltan = (int(largo) - len(resto)) if largo and largo.isdigit() else 4096
        while faltan > 0 and len(respuesta) < 65536:
            fragmento = sock.recv(min(4096, faltan))
            if not fragmento:
                break
            respuesta += fragmento
            faltan -= len(fragmento)
        fin = time.monotonic()
    except (socket.timeout, ssl.SSLError, OSError) as exc:
        sock.close()
        resultado["error"] = f"envío/lectura: {type(exc).__name__}: {exc}"
        return resultado
    finally:
        try:
            sock.close()
        except OSError:
            pass

    total_ms = (fin - inicio) * 1000.0
    cuerpo_respuesta = respuesta.decode("utf-8", errors="replace")
    resultado.update({
        "ms_envio": round(ms_envio, 2),
        "ttfb_ms": round(ttfb, 2) if ttfb is not None else None,
        "total_ms": round(total_ms, 2),
        "mbps": round(bytes_objetivo * 8 / 1e6 / (ms_envio / 1000.0), 4) if ms_envio > 0 else None,
        "estado_http": _estado_http(cabeceras),
        "exito": "bytes_recibidos" in cuerpo_respuesta,
        "respuesta_servidor": cuerpo_respuesta[:200],
    })
    import json  # local: solo se necesita aquí

    try:
        recibido = json.loads(cuerpo_respuesta).get("bytes_recibidos")
        resultado["bytes_confirmados"] = recibido
        resultado["exito"] = recibido == bytes_objetivo
    except (ValueError, AttributeError):
        resultado["exito"] = False
    return resultado


# --------------------------------------------------------------------------- #
# Latencia TCP (para destinos que filtran ICMP)
# --------------------------------------------------------------------------- #
def latencia_tcp(host: str, puerto: int = 443, intentos: int = 10,
                 tiempo_espera: float = 5.0) -> dict:
    tiempos, fallos = [], 0
    direccion = None
    for _ in range(intentos):
        try:
            (familia, tipo, proto, _, destino), _, _ = _resolver(host, puerto, tiempo_espera)
            direccion = destino[0]
            with socket.socket(familia, tipo, proto) as s:
                s.settimeout(tiempo_espera)
                inicio = time.monotonic()
                s.connect(destino)
                tiempos.append((time.monotonic() - inicio) * 1000.0)
        except OSError:
            fallos += 1
    return {
        "metodo": "tcp_conecta",
        "host": host, "puerto": puerto, "intentos": intentos,
        "exitos": len(tiempos),
        "perdida_pct": round(100.0 * fallos / intentos, 2) if intentos else None,
        "estadisticas_ms": estadisticas(tiempos),
        "ip_remota": direccion,
        "exito": bool(tiempos),
        "nota": "la latencia TCP incluye el apretón de manos: no es comparable con ICMP "
                "en valor absoluto, sí en tendencia",
    }
