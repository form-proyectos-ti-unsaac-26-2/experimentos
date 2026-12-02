#!/usr/bin/env python3
"""Autoprueba de la API recolectora (sin red del laboratorio).

Verifica el contrato completo con aserciones explícitas: salud, ingesta válida,
rechazo auditado de lo inválido, append sin sobrescritura, descarga y subida de
capacidad, y 404. Se ejecuta contra un servidor real levantado por autoprueba.sh.

Uso: verificar_api.py --base http://127.0.0.1:18080 --datos /ruta/datos
Código de salida: 0 si todo pasa, 1 si algo falla.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

FALLOS = []
PASOS = 0


def afirmar(condicion, descripcion, detalle=""):
    global PASOS
    PASOS += 1
    if condicion:
        print(f"  ok   {descripcion}")
    else:
        print(f"  FALLA {descripcion}" + (f" -> {detalle}" if detalle else ""))
        FALLOS.append(descripcion)


def pedir(base, ruta, metodo="GET", cuerpo=None, tiempo=10):
    datos = None
    cabeceras = {}
    if cuerpo is not None:
        datos = json.dumps(cuerpo).encode("utf-8")
        cabeceras["Content-Type"] = "application/json"
    peticion = urllib.request.Request(base + ruta, data=datos, method=metodo,
                                      headers=cabeceras)
    try:
        with urllib.request.urlopen(peticion, timeout=tiempo) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def medicion_de_prueba(ident, run="autoprueba-run", lab="AUTOPRUEBA"):
    return {
        "esquema": "pens-ia/medicion/1",
        "id_medicion": ident,
        "timestamp_utc": "2026-01-01T00:00:00+00:00",
        "timestamp_local": "2025-12-31T19:00:00-05:00",
        "zona_horaria": "America/Lima",
        "run_id": run,
        "repeticion": 1,
        "laboratorio": lab,
        "condicion": "autoprueba",
        "clientes_concurrentes": 1,
        "maquina": {"etiqueta": "autoprueba", "so": "linux", "hostname": "autoprueba"},
        "prueba": {"tipo": "ping_puerta_enlace", "tramo": "local", "objetivo": "127.0.0.1"},
        "resultado": {"exito": True, "ms_mediana": 1.0, "p10": 0.5, "p90": 2.0, "n": 5},
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--datos", required=True, help="carpeta de datos del servidor de prueba")
    args = p.parse_args()
    base = args.base.rstrip("/")

    print("1. salud y versión")
    estado, cuerpo = pedir(base, "/v1/saludo")
    saludo = json.loads(cuerpo or b"{}")
    afirmar(estado == 200, "/v1/saludo responde 200", f"estado={estado}")
    afirmar(saludo.get("servicio") == "pens-ia-api", "el servicio se identifica",
            str(saludo.get("servicio")))
    afirmar(bool(saludo.get("rutas")), "publica su lista de rutas")

    print("2. ingesta de una medición válida")
    estado, cuerpo = pedir(base, "/v1/mediciones", "POST", medicion_de_prueba("auto-1"))
    respuesta = json.loads(cuerpo or b"{}")
    afirmar(estado == 202, "responde 202 al aceptar", f"estado={estado} cuerpo={cuerpo[:200]}")
    afirmar(respuesta.get("aceptadas") == 1, "acepta 1", str(respuesta.get("aceptadas")))
    afirmar(respuesta.get("total_acumulado") == 1, "acumulado = 1",
            str(respuesta.get("total_acumulado")))

    print("3. lote mixto: lo inválido se rechaza y se informa por qué")
    lote = {"mediciones": [medicion_de_prueba("auto-2"), {"esquema": "x", "id_medicion": "malo"}]}
    estado, cuerpo = pedir(base, "/v1/mediciones", "POST", lote)
    respuesta = json.loads(cuerpo or b"{}")
    afirmar(estado == 207, "responde 207 en lote parcialmente válido", f"estado={estado}")
    afirmar(respuesta.get("aceptadas") == 1, "acepta la válida")
    rechazadas = respuesta.get("rechazadas") or []
    afirmar(len(rechazadas) == 1, "rechaza la inválida")
    afirmar(bool(rechazadas and rechazadas[0].get("motivo")),
            "explica el motivo del rechazo", json.dumps(rechazadas, ensure_ascii=False))

    print("4. JSON corrupto se rechaza con 400")
    peticion = urllib.request.Request(base + "/v1/mediciones", data=b"{no es json",
                                      method="POST",
                                      headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(peticion, timeout=10) as r:
            estado = r.status
    except urllib.error.HTTPError as exc:
        estado = exc.code
    afirmar(estado == 400, "responde 400 ante JSON inválido", f"estado={estado}")

    print("5. append sin sobrescritura (regla 4)")
    estado, cuerpo = pedir(base, "/v1/mediciones?run=autoprueba-run")
    lineas = [l for l in cuerpo.decode("utf-8").splitlines() if l.strip()]
    afirmar(estado == 200, "GET /v1/mediciones responde 200", f"estado={estado}")
    afirmar(len(lineas) == 2, "conserva las 2 mediciones previas", f"líneas={len(lineas)}")
    try:
        with open(args.datos.rstrip("/") + "/mediciones.jsonl", encoding="utf-8") as f:
            en_disco = [l for l in f if l.strip()]
        afirmar(len(en_disco) == 2, "el JSONL en disco tiene 2 líneas",
                f"líneas={len(en_disco)}")
        afirmar(all("_recibido_utc" in json.loads(l) for l in en_disco),
                "cada línea lleva la marca de tiempo del servidor")
    except OSError as exc:
        afirmar(False, "pudo leer el JSONL del servidor", str(exc))

    print("6. resumen")
    estado, cuerpo = pedir(base, "/v1/resumen")
    resumen = json.loads(cuerpo or b"{}")
    afirmar(estado == 200 and resumen.get("mediciones") == 2,
            "el resumen cuadra con lo ingerido", json.dumps(resumen.get("por_run")))

    print("7. capacidad de bajada (mismo contrato que el servidor de referencia)")
    for pedido in (1024, 262144):
        with urllib.request.urlopen(base + f"/v1/capacidad?bytes={pedido}", timeout=15) as r:
            datos = r.read()
            largo_cabecera = int(r.headers.get("Content-Length", "0"))
        afirmar(len(datos) == pedido, f"bajada entrega exactamente {pedido} bytes",
                f"recibidos={len(datos)}")
        afirmar(largo_cabecera == pedido, f"cabecera Content-Length = {pedido}",
                f"cabecera={largo_cabecera}")
    estado, _ = pedir(base, "/v1/capacidad?bytes=0")
    afirmar(estado == 400, "rechaza bytes=0", f"estado={estado}")

    print("8. capacidad de subida")
    carga = b"x" * 1048576
    peticion = urllib.request.Request(base + "/v1/capacidad", data=carga, method="POST",
                                      headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(peticion, timeout=20) as r:
        resultado = json.loads(r.read() or b"{}")
    afirmar(resultado.get("bytes_recibidos") == len(carga),
            "el servidor confirma 1 MiB recibido", json.dumps(resultado))

    print("9. reenvío sin duplicar evidencia")
    estado, cuerpo = pedir(base, "/v1/mediciones", "POST", medicion_de_prueba("auto-1"))
    respuesta = json.loads(cuerpo or b"{}")
    afirmar(respuesta.get("aceptadas") == 0, "no vuelve a escribir un id ya recibido",
            json.dumps(respuesta))
    afirmar(respuesta.get("duplicadas") == 1, "informa la duplicada", str(respuesta.get("duplicadas")))
    afirmar(respuesta.get("total_acumulado") == 2, "el acumulado no se infla",
            str(respuesta.get("total_acumulado")))

    print("10. ruta inexistente")
    estado, _ = pedir(base, "/v1/no-existe")
    afirmar(estado == 404, "responde 404", f"estado={estado}")

    print()
    if FALLOS:
        print(f"RESULTADO: {len(FALLOS)} de {PASOS} comprobaciones fallaron")
        for f in FALLOS:
            print(f"  - {f}")
        return 1
    print(f"RESULTADO: {PASOS}/{PASOS} comprobaciones correctas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
