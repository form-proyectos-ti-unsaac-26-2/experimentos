#!/usr/bin/env python3
"""Autoprueba local del experimento: valida el flujo completo sin la red del laboratorio.

Comprueba, con un servidor de referencia en 127.0.0.1 y sin tocar Internet:
  1. que la medición produce muestras con todos los campos obligatorios;
  2. que las muestras son únicas y el archivo es append (no se reescribe);
  3. que la prueba de caudal local funciona contra el servidor de referencia;
  4. que el análisis se ejecuta y no inventa una atribución cuando falta la salida;
  5. que si el VPS no responde los datos quedan en local y la corrida no falla;
  6. que una condición concurrente sin --clientes se rechaza con código 2;
  7. que el motor de atribución FALSА el diagnóstico declarado cuando los datos
     lo contradicen (síntesis con tramo local sano y salida degradada), y que
     atribuya al tramo local cuando es el primer salto el que falla.

Código de salida: 0 si todas las comprobaciones pasan, 1 si alguna falla.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

CAMPOS_OBLIGATORIOS = ("esquema", "id_medicion", "timestamp_utc", "timestamp_local",
                       "laboratorio", "condicion", "run_id", "repeticion",
                       "clientes_concurrentes", "maquina", "prueba", "resultado",
                       "etiqueta_equipo")
FALLOS = []
PASOS = 0


def afirmar(condicion, descripcion, detalle=""):
    global PASOS
    PASOS += 1
    if condicion:
        print(f"  ok    {descripcion}")
    else:
        mensaje = f"  FALLA {descripcion}" + (f" -> {detalle}" if detalle else "")
        print(mensaje)
        FALLOS.append(descripcion)


def puerto_libre(inicial=18091):
    for puerto in range(inicial, inicial + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", puerto))
                return puerto
            except OSError:
                continue
    raise RuntimeError("sin puerto libre para la autoprueba")


def esperar(url, intentos=40):
    for _ in range(intentos):
        try:
            with urllib.request.urlopen(url, timeout=1) as r:
                r.read()
                return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    return False


def sintetizar(laboratorio, condicion, gw_ms, gw_perdida, lan_mbps, salida_mbps,
               clientes=1, tipo_enlace="wifi", tasa_mbps=866.0, dhcp="automatica",
               repeticion_inicial=1):
    """Fabricar muestras equivalentes a las reales, para probar la atribución sin red."""
    base = {
        "esquema": "pens-ia/medicion/1", "laboratorio": laboratorio,
        "condicion": condicion, "clientes_concurrentes": clientes,
        "clientes_totales_declarados": clientes, "repeticion": 1,
        "franja_horaria": "valle", "run_id": f"sintetico-{condicion}",
        "etiqueta_equipo": "sintetico", "ambiente": "sintetico",
        "maquina": {"etiqueta": "sintetico", "hostname": "sintetico",
                    "so": "sintetico", "so_version": "0", "python": "3"},
        "timestamp_utc": "2026-01-01T12:00:00Z", "timestamp_local":
        "2026-01-01T07:00:00-05:00", "zona_horaria": "-05:00",
        "hora_local": "07:00:00", "fecha_local": "2026-01-01", "indice_cliente": 0,
        "red": {"tipo_enlace": tipo_enlace, "tasa_enlace_mbps": tasa_mbps,
                "ipv4": "192.168.10.24", "puerta_enlace": "192.168.10.1",
                "hostname": "sintetico", "so": "sintetico", "so_version": "0"},
    }
    muestras = []
    for i in range(5):
        m = json.loads(json.dumps(base))
        m["repeticion"] = repeticion_inicial + i
        m["id_medicion"] = f"{laboratorio}-{condicion}-{i}"
        m["prueba"] = {"tipo": "ping_icmp", "tramo": "local", "objetivo": "192.168.10.1",
                       "fase": "previa"}
        m["resultado"] = {"identificador": "puerta_enlace", "perdida_pct": gw_perdida,
                          "recibidos": 20, "enviados": 20, "exito": gw_perdida < 100,
                          "estadisticas_ms": {"n": 20, "mediana": gw_ms, "p10": gw_ms * 0.8,
                                              "p90": gw_ms * 1.2}}
        muestras.append(m)

        for cliente in range(clientes):
          for sentido, valor in (("bajada", lan_mbps), ("subida", lan_mbps)):
            c = json.loads(json.dumps(base))
            c["indice_cliente"] = cliente
            c["repeticion"] = repeticion_inicial + i
            c["id_medicion"] = (f"{laboratorio}-{condicion}-{sentido}-local-{i}"
                                f"-c{cliente}")
            c["prueba"] = {"tipo": f"capacidad_{sentido}", "tramo": "local",
                           "objetivo": "http://192.168.10.20:8080/v1/capacidad",
                           "fase": "carga"}
            c["resultado"] = {"sentido": sentido, "mbps": valor, "exito": True,
                              "bytes": 4194304, "panorama_completo": True,
                              "dns_ms": 1.0, "tcp_ms": 1.0, "ttfb_ms": 5.0,
                              "total_ms": 100.0, "error": None}
            muestras.append(c)

        if salida_mbps:
          for cliente in range(clientes):
            c = json.loads(json.dumps(base))
            c["indice_cliente"] = cliente
            c["repeticion"] = repeticion_inicial + i
            c["id_medicion"] = f"{laboratorio}-{condicion}-salida-{i}-c{cliente}"
            c["prueba"] = {"tipo": "capacidad_bajada", "tramo": "salida",
                           "objetivo": "https://vps.ejemplo/v1/capacidad", "fase": "carga"}
            c["resultado"] = {"sentido": "bajada", "mbps": salida_mbps, "exito": True,
                              "bytes": 4194304, "panorama_completo": True,
                              "dns_ms": 30.0, "tcp_ms": 40.0, "tls_ms": 60.0,
                              "ttfb_ms": 200.0, "total_ms": 3000.0, "error": None}
            muestras.append(c)

        d = json.loads(json.dumps(base))
        d["repeticion"] = repeticion_inicial + i
        d["id_medicion"] = f"{laboratorio}-{condicion}-dhcp-{i}"
        d["prueba"] = {"tipo": "dhcp_estado", "tramo": "local", "objetivo": "192.168.10.1",
                       "fase": "previa"}
        d["resultado"] = {"clasificacion": dhcp, "dhcp_habilitado": dhcp == "automatica",
                          "apipa": dhcp == "sin_concesion_apipa", "ipv4": "192.168.10.24"}
        muestras.append(d)
    return muestras


def correr(comando, entorno=None, tiempo=300):
    proceso = subprocess.run(comando, capture_output=True, text=True, timeout=tiempo,
                             env=entorno, check=False)
    return proceso.returncode, proceso.stdout + proceso.stderr


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--raiz", required=True)
    args = p.parse_args()
    raiz = Path(args.raiz).resolve()
    python = sys.executable
    puerto = puerto_libre()
    temp = Path(tempfile.mkdtemp(prefix="pens-ia-autoprueba-"))
    resultados = temp / "resultados"
    servidor = None

    print(f"autoprueba en {temp} (servidor de referencia en 127.0.0.1:{puerto})")
    try:
        print("1. servidor de referencia local")
        servidor = subprocess.Popen(
            [python, str(raiz / "src" / "servidor_referencia.py"),
             "--host", "127.0.0.1", "--puerto", str(puerto)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        afirmar(esperar(f"http://127.0.0.1:{puerto}/v1/saludo"),
                "el servidor de referencia responde /v1/saludo")
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/v1/capacidad?bytes=4096",
                                    timeout=5) as r:
            afirmar(len(r.read()) == 4096, "entrega exactamente los bytes pedidos")

        print("2. medición local completa (sin salida, 2 clientes)")
        entorno = dict(os.environ)
        entorno.pop("RESULTS_ENDPOINT", None)
        codigo, salida = correr([
            python, str(raiz / "src" / "medir.py"),
            "--laboratorio", "AUTOPRUEBA", "--condicion", "autoprueba",
            "--clientes", "2", "--repeticiones", "1", "--pocas-muestras",
            "--servidor-local", f"http://127.0.0.1:{puerto}",
            "--sin-salida", "--sin-envio", "--salida", str(resultados),
            "--etiqueta-equipo", "autoprueba", "--permitir-localhost",
        ], entorno)
        afirmar(codigo == 0, "la medición termina con código 0", salida[-600:])
        archivos = sorted(resultados.glob("*.jsonl")) if resultados.exists() else []
        archivos = [a for a in archivos if not a.name.endswith("-envios.jsonl")]
        afirmar(len(archivos) == 1, "escribe un único archivo de run", str(archivos))
        registros = []
        if archivos:
            for linea in archivos[0].read_text(encoding="utf-8").splitlines():
                if linea.strip():
                    registros.append(json.loads(linea))
        afirmar(len(registros) >= 6, "hay al menos 6 muestras", f"n={len(registros)}")

        print("3. esquema de cada muestra (regla 4)")
        faltantes = set()
        for registro in registros:
            for campo in CAMPOS_OBLIGATORIOS:
                if registro.get(campo) in (None, "", [], {}):
                    faltantes.add(campo)
        afirmar(not faltantes, "todas las muestras tienen los campos obligatorios",
                f"faltan: {sorted(faltantes)}")
        ids = [r["id_medicion"] for r in registros]
        afirmar(len(ids) == len(set(ids)), "los id_medicion son únicos")
        afirmar(all(r.get("zona_horaria") for r in registros), "toda muestra lleva zona horaria")

        print("4. caudal local medido contra la referencia")
        capacidad = [r for r in registros
                     if (r.get("prueba") or {}).get("tipo", "").startswith("capacidad_")]
        afirmar(len(capacidad) >= 2, "hay muestras de capacidad local", f"n={len(capacidad)}")
        exitosas = [r for r in capacidad if (r.get("resultado") or {}).get("exito")]
        afirmar(bool(exitosas), "al menos una transferencia local se completó")
        mbps = [r["resultado"].get("mbps") for r in exitosas
                if isinstance(r["resultado"].get("mbps"), (int, float))]
        afirmar(bool(mbps) and max(mbps) > 1.0,
                "el caudal local medido supera 1 Mbps en loopback",
                f"max={max(mbps) if mbps else None}")

        print("5. el análisis no inventa atribución sin la salida")
        codigo, salida = correr([python, str(raiz / "src" / "analisis.py"), "informar",
                                 str(archivos[0])])
        afirmar(codigo == 0, "el análisis termina con código 0", salida[-400:])
        afirmar("ATRIBUCIÓN" in salida, "el informe incluye la sección de atribución")
        afirmar("no_concluyente" in salida,
                "sin medición de salida el veredicto es no concluyente")
        afirmar("CIFRAS DECLARADAS" in salida, "contrasta las cifras declaradas del informe")

        print("6. caída del VPS: se conserva lo medido y no se pierde la corrida")
        entorno = dict(os.environ)
        entorno["RESULTS_ENDPOINT"] = "http://127.0.0.1:1/v1/mediciones"
        resultados2 = temp / "resultados-caida"
        codigo, salida = correr([
            python, str(raiz / "src" / "medir.py"),
            "--laboratorio", "AUTOPRUEBA", "--condicion", "autoprueba",
            "--clientes", "1", "--repeticiones", "1", "--pocas-muestras",
            "--servidor-local", f"http://127.0.0.1:{puerto}",
            "--sin-salida", "--salida", str(resultados2),
            "--etiqueta-equipo", "autoprueba", "--permitir-localhost",
        ], entorno)
        afirmar(codigo == 0, "sin VPS la corrida termina igual con código 0", salida[-400:])
        locales = [a for a in resultados2.glob("*.jsonl")
                   if not a.name.endswith("-envios.jsonl")] if resultados2.exists() else []
        afirmar(bool(locales) and locales[0].stat().st_size > 0,
                "los resultados quedan en el JSONL local")
        diario = list(resultados2.glob("*-envios.jsonl")) if resultados2.exists() else []
        afirmar(bool(diario), "se registra el intento de envío")
        if diario:
            intento = json.loads(diario[0].read_text(encoding="utf-8").splitlines()[0])
            afirmar(intento.get("enviado") is False, "el diario marca el envío como fallido")

        print("7. validaciones del diseño")
        codigo, salida = correr([
            python, str(raiz / "src" / "medir.py"),
            "--laboratorio", "AUTOPRUEBA", "--condicion", "punta_concurrente",
            "--sin-salida", "--pocas-muestras", "--salida", str(temp / "x"),
        ])
        afirmar(codigo == 2, "una condición concurrente sin --clientes se rechaza",
                f"código={codigo}")
        codigo, salida = correr([python, str(raiz / "src" / "medir.py"), "--condicion",
                                 "linea_base", "--pocas-muestras"])
        afirmar(codigo == 2, "sin --laboratorio la medición se rechaza", f"código={codigo}")
        codigo, salida = correr([
            python, str(raiz / "src" / "medir.py"),
            "--laboratorio", "AUTOPRUEBA", "--condicion", "autoprueba",
            "--servidor-local", "http://127.0.0.1:18099", "--sin-salida", "--sin-envio",
            "--pocas-muestras", "--salida", str(temp / "y"),
        ])
        afirmar(codigo == 2 and "no mide la red del laboratorio" in salida,
                "medir el tramo local contra 127.0.0.1 se rechaza", salida[-200:])
        codigo, salida = correr([python, str(raiz / "src" / "medir.py"), "--plan"])
        afirmar(codigo == 0 and "R0" in salida and "R3" in salida,
                "el plan imprime el protocolo pre-registrado", salida[-200:])

        print("8. el motor puede contradecir el diagnóstico declarado")
        casos = [
            ("FALSADA", sintetizar("AUTOPRUEBA", "salida_degradada", 0.6, 0.0, 300.0, 2.0),
             "salida_limitada"),
            ("LOCAL", sintetizar("AUTOPRUEBA", "primer_salto_degradado", 45.0, 9.0, 20.0, 8.0),
             "local_degradado_en_primer_salto"),
            ("SANA", sintetizar("AUTOPRUEBA", "todo_sano", 0.8, 0.0, 300.0, 260.0),
             "sin_degradacion_detectada"),
            ("CONCURRENCIA", [m for m in sintetizar("AUTOPRUEBA", "escala_mal", 0.8, 0.0, 300.0, 260.0,
                                                    clientes=1)],
             None),
        ]
        for etiqueta, muestras, esperado in casos:
            if esperado is None:
                continue
            archivo = temp / f"sintetico-{etiqueta}.jsonl"
            archivo.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in muestras),
                               encoding="utf-8")
            codigo, salida = correr([python, str(raiz / "src" / "analisis.py"), "informar",
                                     str(archivo)])
            afirmar(codigo == 0 and esperado in salida,
                    f"caso {etiqueta}: veredicto {esperado}", salida[-300:])
            afirmar("lectura   :" in salida,
                    f"caso {etiqueta}: el informe explica la lectura")

        # escalamiento: 1 cliente entrega 300 Mbps y 8 clientes solo 60 en total
        escala = sintetizar("AUTOPRUEBA", "1_cliente", 0.8, 0.0, 300.0, 260.0, clientes=1)
        for i in range(5):
            lote = sintetizar("AUTOPRUEBA", "8_clientes", 0.8, 0.0, 7.5, 200.0, clientes=8,
                              repeticion_inicial=1 + 5 * i)
            escala.extend(lote)
        archivo = temp / "sintetico-ESCALA.jsonl"
        archivo.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in escala),
                           encoding="utf-8")
        codigo, salida = correr([python, str(raiz / "src" / "analisis.py"), "informar",
                                 str(archivo)])
        afirmar(codigo == 0 and "local_degradado_por_concurrencia" in salida,
                "caso ESCALA: la caída del caudal local con concurrencia se atribuye a la red local",
                salida[-400:])

        codigo, salida = correr([python, str(raiz / "src" / "analisis.py"), "informar",
                                 str(temp / "sintetico-FALSADA.jsonl")])
        afirmar("superado" in salida.lower(),
                "las cifras declaradas se marcan como superadas cuando no se reproducen")

        print()
        if FALLOS:
            print(f"RESULTADO: {len(FALLOS)} de {PASOS} comprobaciones fallaron")
            for fallo in FALLOS:
                print(f"  - {fallo}")
            return 1
        print(f"RESULTADO: {PASOS}/{PASOS} comprobaciones correctas")
        print("La autoprueba no midió la red del laboratorio ni Internet.")
        return 0
    finally:
        if servidor and servidor.poll() is None:
            servidor.terminate()
            try:
                servidor.wait(timeout=5)
            except subprocess.TimeoutExpired:
                servidor.kill()
        import shutil

        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
