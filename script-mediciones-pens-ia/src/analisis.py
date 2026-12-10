#!/usr/bin/env python3
"""Análisis y atribución del experimento de conectividad.

Tres ideas gobiernan este módulo:

1. Se reportan medianas con p10 y p90, no promedios solos (regla 5).
2. La atribución se aplica con reglas declaradas ANTES de medir, en
   config/diseno.json. Aquí no se eligen umbrales: se leen.
3. El informe puede contradecir al informe del proyecto. Cada cifra declarada
   (0,14 Mbps, 8,63 Mbps, "hay que configurar la IP a mano") se contrasta y se
   marca como reproducida, superada o no evaluada, con su límite explícito.

Subcomandos:
  informar  ARCHIVO...        informe legible + veredictos
  traer     --endpoint --run  descarga las mediciones del VPS a un JSONL local
  reenviar  ARCHIVO           reintenta la subida de un JSONL local
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from comun import (RAIZ, aviso, cargar_json, endpoint_mediciones, escribir_jsonl,
                   etiqueta_desde_ip, red_del_laboratorio,
                   estadisticas, leer_env, leer_jsonl, msg)

DISENO = cargar_json(RAIZ / "config" / "diseno.json")


# --------------------------------------------------------------------------- #
# Lectura y agrupación
# --------------------------------------------------------------------------- #
def cargar(rutas) -> list:
    registros = []
    for ruta in rutas:
        candidatos = []
        if any(c in ruta for c in "*?["):
            candidatos = sorted(Path(p) for p in glob.glob(ruta))
        else:
            p = Path(ruta)
            if p.is_dir():
                candidatos = sorted(p.glob("*.jsonl"))
            elif p.exists():
                candidatos = [p]
        if not candidatos:
            aviso(f"sin archivos en {ruta}")
        for candidato in candidatos:
            if candidato.name.endswith("-envios.jsonl"):
                continue
            registros.extend(leer_jsonl(candidato))
    return registros


def corregir_por_subred(registros: list) -> dict:
    """Reetiqueta laboratorio y equipo con la IPv4 guardada y config/redes.json.

    Las imágenes clonadas comparten hostname, y una persona puede escribir el
    laboratorio equivocado al pegar el comando. La muestra ya lleva su IPv4, así
    que la subred identifica el ambiente sin depender de nadie. El almacén no se
    toca: el cambio ocurre en memoria y el informe deja constancia.
    """
    resumen = {}
    for registro in registros:
        red = registro.get("red") or {}
        entrada = red_del_laboratorio(red.get("ipv4"))
        if not entrada:
            continue
        laboratorio = str(entrada.get("segmento") or entrada.get("laboratorio") or "")
        if not laboratorio:
            continue
        etiqueta = etiqueta_desde_ip(red.get("ipv4"), laboratorio) or registro.get(
            "etiqueta_equipo")
        if (registro.get("laboratorio") == laboratorio
                and registro.get("etiqueta_equipo") == etiqueta):
            continue
        registro["_laboratorio_original"] = registro.get("laboratorio")
        registro["_etiqueta_original"] = registro.get("etiqueta_equipo")
        registro["laboratorio"] = laboratorio
        registro["etiqueta_equipo"] = etiqueta
        resumen[laboratorio] = resumen.get(laboratorio, 0) + 1

    return resumen


def clientes_de(registro) -> int:
    """Clientes concurrentes de la condición: el total declarado manda sobre el local."""
    total = registro.get("clientes_totales_declarados") or registro.get("clientes_concurrentes")
    return int(total or 1)


def concurrencia_observada(registros: list) -> dict:
    """Pares (equipo, índice de cliente) vistos por (laboratorio, condición, run).

    Cada muestra de capacidad lleva el índice del cliente que la produjo, así que
    la concurrencia real se cuenta de lo que llegó: no hace falta declararla ni
    suponer cuántas máquinas estaban prendidas.
    """
    pares = {}
    for registro in registros:
        if not (registro.get("prueba") or {}).get("tipo", "").startswith("capacidad_"):
            continue
        if registro.get("indice_cliente") is None:
            continue
        clave = (registro.get("laboratorio") or "?",
                 registro.get("condicion") or "?",
                 str(registro.get("run_id") or "?"))
        pares.setdefault(clave, set()).add(
            (registro.get("etiqueta_equipo"), registro.get("indice_cliente")))
    return {clave: len(valor) for clave, valor in pares.items() if valor}


def agrupar(registros: list) -> dict:
    """Clave: (laboratorio, condición, clientes de la condición, run).

    El run entra en la clave para no mezclar corridas distintas: si se repite el
    protocolo otro día, son dos filas comparables, no una sola muestra inflada.
    """
    observado = concurrencia_observada(registros)
    grupos = {}
    for registro in registros:
        clave3 = (registro.get("laboratorio") or "?",
                  registro.get("condicion") or "?",
                  str(registro.get("run_id") or "?"))
        clave = (clave3[0], clave3[1], observado.get(clave3) or clientes_de(registro),
                 clave3[2])
        grupos.setdefault(clave, []).append(registro)
    return grupos


def por_tipo(registros: list, tipo: str, filtro=None) -> list:
    salida = []
    for registro in registros:
        prueba = registro.get("prueba") or {}
        if prueba.get("tipo") != tipo:
            continue
        if filtro and not filtro(registro):
            continue
        salida.append(registro)
    return salida


def valores(registros, ruta: str) -> list:
    """Extrae una lista de valores numéricos desde una ruta con puntos."""
    salida = []
    for registro in registros:
        actual = registro
        for parte in ruta.split("."):
            if not isinstance(actual, dict):
                actual = None
                break
            actual = actual.get(parte)
        if isinstance(actual, (int, float)) and not isinstance(actual, bool):
            salida.append(float(actual))
    return salida


def mediana_de(registros, ruta: str):
    return estadisticas(valores(registros, ruta))["mediana"]


def resumen_de(registros, ruta: str) -> dict:
    return estadisticas(valores(registros, ruta))


# --------------------------------------------------------------------------- #
# Métricas por grupo
# --------------------------------------------------------------------------- #
def _resultado(registro):
    return registro.get("resultado") or {}


def _prueba(registro):
    return registro.get("prueba") or {}


def metrica_ping(registros, identificador):
    muestras = por_tipo(registros, "ping_icmp",
                        lambda r: str(_resultado(r).get("identificador") or "")
                        .startswith(identificador))
    return {
        "latencia": resumen_de(muestras, "resultado.estadisticas_ms.mediana"),
        "perdida": resumen_de(muestras, "resultado.perdida_pct"),
        "n": len(muestras),
    }


def metrica_capacidad(registros, sentido: str, tramo: str) -> dict:
    muestras = por_tipo(registros, f"capacidad_{sentido}",
                        lambda r: _prueba(r).get("tramo") == tramo
                        and bool(_resultado(r).get("exito")))
    individual = resumen_de(muestras, "resultado.mbps")

    # Agregado por repetición: lo que entrega el camino con la carga completa.
    porgrupo = {}
    for registro in muestras:
        clave = registro.get("repeticion")
        porgrupo.setdefault(clave, []).append((registro.get("resultado") or {}).get("mbps") or 0.0)
    agregados = [sum(v) for v in porgrupo.values() if v]
    return {
        "individual": individual,
        "agregado": estadisticas(agregados),
        "clientes": max([len(v) for v in porgrupo.values()], default=0),
        "n": len(muestras),
        "fallidas": len(por_tipo(registros, f"capacidad_{sentido}",
                                 lambda r: _prueba(r).get("tramo") == tramo
                                 and not _resultado(r).get("exito"))),
    }


def metrica_transacciones(registros) -> dict:
    por_servicio = {}
    for registro in por_tipo(registros, "transaccion_web"):
        resultado = registro.get("resultado") or {}
        servicio = resultado.get("servicio") or "?"
        por_servicio.setdefault(servicio, []).append(resultado)
    salida = {}
    for servicio, muestras in por_servicio.items():
        exitos = [m for m in muestras if m.get("exito_contenido")]
        salida[servicio] = {
            "n": len(muestras),
            "nombre": muestras[0].get("nombre", servicio),
            "ttfb": estadisticas([m.get("ttfb_ms") for m in muestras]),
            "total": estadisticas([m.get("total_ms") for m in muestras]),
            "mbps": estadisticas([m.get("mbps_total") for m in exitos]),
            "tasa_exito": round(100.0 * len(exitos) / len(muestras), 1) if muestras else None,
            "redirecciones": sum(1 for m in muestras if m.get("redirecciones")),
            "error": next((m.get("error") for m in muestras if m.get("error")), None),
        }
    return salida


def metrica_enlace(registros) -> dict:
    """Tipo de enlace, SSID, tasa negociada y DHCP por equipo."""
    equipos = {}
    for registro in registros:
        red = registro.get("red") or {}
        etiqueta = registro.get("etiqueta_equipo") or red.get("hostname") or "?"
        datos = equipos.setdefault(etiqueta, {"clasificaciones": [], "tipo_enlace": set(),
                                              "ssid": set(), "tasa": [], "ipv4": set(),
                                              "puerta": set()})
        if red.get("tipo_enlace"):
            datos["tipo_enlace"].add(red["tipo_enlace"])
        if red.get("ssid"):
            datos["ssid"].add(red["ssid"])
        if isinstance(red.get("tasa_enlace_mbps"), (int, float)):
            datos["tasa"].append(float(red["tasa_enlace_mbps"]))
        if red.get("ipv4"):
            datos["ipv4"].add(red["ipv4"])
        if red.get("puerta_enlace"):
            datos["puerta"].add(red["puerta_enlace"])
        for dhcp in por_tipo([registro], "dhcp_estado"):
            clasificacion = (dhcp.get("resultado") or {}).get("clasificacion")
            if clasificacion:
                datos["clasificaciones"].append(clasificacion)
    salida = {}
    for etiqueta, datos in equipos.items():
        clasificaciones = datos["clasificaciones"]
        salida[etiqueta] = {
            "dhcp": max(set(clasificaciones), key=clasificaciones.count) if clasificaciones else None,
            "dhcp_muestras": len(clasificaciones),
            "tipo_enlace": sorted(datos["tipo_enlace"]) or ["desconocido"],
            "ssid": sorted(datos["ssid"]),
            "tasa_enlace_mbps": max(datos["tasa"]) if datos["tasa"] else None,
            "ipv4": sorted(datos["ipv4"]),
            "puerta": sorted(datos["puerta"]),
        }
    return salida


# --------------------------------------------------------------------------- #
# Atribución
# --------------------------------------------------------------------------- #
def atribuir(metricas: dict, escalamiento, reglas: dict) -> dict:
    """Aplica el árbol de decisión pre-registrado. La primera regla que cumple manda."""
    lan = metricas["lan_bajada"]["individual"]["mediana"]
    wan = metricas["salida_bajada"]["individual"]["mediana"]
    gw_lat = metricas["gw"]["latencia"]["mediana"]
    gw_perd = metricas["gw"]["perdida"]["mediana"]
    tasa = metricas.get("tasa_enlace_mbps")
    eficiencia = (lan / tasa) if (lan and tasa) else None
    razon = (wan / lan) if (wan and lan) else None

    contexto = {
        "lan_bajada_mbps": lan, "salida_bajada_mbps": wan, "razon_salida_local": razon,
        "gw_latencia_ms": gw_lat, "gw_perdida_pct": gw_perd, "eficiencia_lan": eficiencia,
        "escalamiento_local": escalamiento, "tasa_enlace_mbps": tasa,
    }

    if lan is None:
        return dict(contexto, veredicto="no_concluyente", regla="sin_medicion_local",
                    implicacion="No hubo servidor de referencia alcanzable en este grupo: "
                                "sin tramo local medido no se puede atribuir la causa.")
    if wan is None:
        return dict(contexto, veredicto="no_concluyente", regla="sin_medicion_de_salida",
                    implicacion="Solo se midió el tramo local. Caracteriza la red del "
                                "laboratorio, pero no permite distinguirla de la salida.")
    r = reglas
    if escalamiento is not None and escalamiento < r["escalamiento"]["caida_relativa_max"]:
        return dict(contexto, veredicto="local_degradado_por_concurrencia",
                    regla="escalamiento_local",
                    implicacion="El caudal agregado del tramo local cayó a menos de la mitad "
                                "al pasar de 1 a N clientes. La red del laboratorio pierde "
                                "capacidad con la concurrencia; el enlace de salida no puede "
                                "explicar esa caída.")
    if gw_lat is not None and gw_lat > r["primer_salto"]["latencia_mediana_ms_max"] or \
            gw_perd is not None and gw_perd > r["primer_salto"]["perdida_pct_max"]:
        return dict(contexto, veredicto="local_degradado_en_primer_salto",
                    regla="primer_salto",
                    implicacion="El primer salto (AP, switch de acceso o cableado) ya muestra "
                                "latencia o pérdida por encima de lo esperable en un enlace "
                                "local. La degradación empieza dentro del tramo que el "
                                "proyecto interviene.")
    if razon is not None and razon <= r["salida_limitada"]["razon_salida_local_max"]:
        return dict(contexto, veredicto="salida_limitada", regla="salida_limitada",
                    implicacion="Con el mismo instrumento y la misma carga, la salida entrega "
                                "una fracción pequeña de lo que entrega el tramo local. El "
                                "cuello de botella está más allá del switch de acceso: en el "
                                "tramo institucional o en el enlace de salida, que están "
                                "fuera del alcance del proyecto.")
    if eficiencia is not None and eficiencia < r["local_limitado"]["eficiencia_lan_min"]:
        return dict(contexto, veredicto="local_con_capacidad_baja", regla="local_limitado",
                    implicacion="El tramo local entrega mucho menos que la tasa de enlace que "
                                "el propio equipo reporta: la capacidad del segmento local es "
                                "baja incluso sin considerar la salida.")
    if razon is not None and razon < r["mixto"]["razon_max"]:
        return dict(contexto, veredicto="mixto", regla="mixto",
                    implicacion="El tramo local y la salida están ambos por debajo de lo "
                                "observable en un enlace sano y la diferencia entre ellos no "
                                "alcanza para atribuir el cuello a uno solo.")
    return dict(contexto, veredicto="sin_degradacion_detectada", regla="sin_degradacion",
                implicacion="Ni el primer salto ni la salida muestran degradación marcada en "
                            "esta condición y hora. El problema declarado no se reproduce en "
                            "esta medición; eso no prueba que no exista en otro momento.")


def escalamiento_de(grupos: dict, laboratorio: str, clientes: int):
    """Caudal agregado local con N clientes / con 1 cliente, mismo laboratorio.

    Compara promedios de agregados de todas las corridas de ese laboratorio con
    cada N, para que un run no decide solo.
    """
    if clientes == 1:
        return None
    referencia, actual = [], []
    for (lab, _, n, _), registros in grupos.items():
        if lab != laboratorio:
            continue
        agregado = metrica_capacidad(registros, "bajada", "local")["agregado"]["mediana"]
        if not agregado:
            continue
        if n == 1:
            referencia.append(agregado)
        elif n == clientes:
            actual.append(agregado)
    if not referencia or not actual:
        return None
    base = estadisticas(referencia)["mediana"]
    tope = estadisticas(actual)["mediana"]
    if not base:
        return None
    return round(tope / base, 3)


# --------------------------------------------------------------------------- #
# Cifras declaradas contra lo medido
# --------------------------------------------------------------------------- #
def contrastar_cifras(registros: list, reglas: dict) -> list:
    tolerancia = reglas.get("tolerancia_reproduccion", 1.5)
    salida = []

    for cifra in DISENO.get("cifras_declaradas_a_contrastar", []):
        if "valor_mbps" in cifra:
            tipo = cifra.get("tipo_enlace")
            equipos = metrica_enlace(registros)
            muestras = por_tipo(registros, "capacidad_bajada",
                                lambda r: _prueba(r).get("tramo") == "salida"
                                and bool(_resultado(r).get("exito")))
            muestras = [m for m in muestras
                        if tipo in (equipos.get(m.get("etiqueta_equipo"), {})
                                    .get("tipo_enlace") or [])]
            estadistica = estadisticas(valores(muestras, "resultado.mbps"))
            medido = estadistica["mediana"]
            if not medido:
                veredicto, lectura = "no_evaluado", (
                    "No hay muestras de salida para ese tipo de enlace: el equipo medido "
                    "no estaba conectado así.")
            elif medido <= cifra["valor_mbps"] * tolerancia:
                veredicto, lectura = "reproducido", (
                    f"La mediana de bajada por salida ({medido} Mbps) no supera "
                    f"{tolerancia} x {cifra['valor_mbps']}: la cifra declarada se sostiene "
                    "en esta condición.")
            else:
                factor = round(medido / cifra["valor_mbps"], 1)
                veredicto, lectura = "superado", (
                    f"La mediana de bajada por salida ({medido} Mbps) es {factor} veces la "
                    f"cifra declarada ({cifra['valor_mbps']} Mbps): en esta condición y hora "
                    "esa cifra no se reproduce.")
            salida.append({"id": cifra["id"], "declarado": cifra["valor_mbps"],
                           "medido": medido, "n": estadistica["n"], "p10": estadistica["p10"],
                           "p90": estadistica["p90"], "veredicto": veredicto,
                           "lectura": lectura, "fuente": cifra["fuente"],
                           "limite": cifra.get("limite")})

        elif cifra["id"] == "dhcp_manual":
            estados = [registro.get("resultado") or {}
                       for registro in por_tipo(registros, "dhcp_estado")]
            clasificaciones = [e.get("clasificacion") for e in estados if e.get("clasificacion")]
            automaticas = sum(1 for c in clasificaciones if c == "automatica")
            manuales = sum(1 for c in clasificaciones if c == "manual_o_estatica")
            apipa = sum(1 for c in clasificaciones if c == "sin_concesion_apipa")
            total = len(clasificaciones)
            if not total:
                veredicto, lectura = "no_evaluado", "No se registró estado de DHCP."
            elif automaticas == total:
                veredicto, lectura = "no_reproducido", (
                    f"Los {total} equipos registrados obtuvieron configuración automática en "
                    "esta condición; no se observó la necesidad de configurar la IP a mano.")
            elif manuales or apipa:
                veredicto, lectura = "reproducido", (
                    f"{manuales} equipos con configuración manual/estática y {apipa} con "
                    "dirección 169.254.x.x (sin concesión): la declaración se sostiene en los "
                    "puntos medidos.")
            else:
                veredicto, lectura = "indeterminado", (
                    f"{total} registros de DHCP sin clasificación concluyente: la sonda no "
                    "pudo determinar si la configuración fue automática.")
            salida.append({"id": cifra["id"], "declarado": cifra["afirmacion"],
                           "medido": {"automatica": automaticas, "manual": manuales,
                                      "apipa": apipa, "n": total},
                           "veredicto": veredicto, "lectura": lectura,
                           "fuente": cifra["fuente"]})

        elif cifra["id"] == "wifi_no_visible":
            equipos = metrica_enlace(registros)
            wifi = [e for e, d in equipos.items() if "wifi" in d["tipo_enlace"]]
            otros = [e for e, d in equipos.items() if "wifi" not in d["tipo_enlace"]]
            if not equipos:
                veredicto, lectura = "no_evaluado", "Sin registros de enlace."
            elif wifi and not otros:
                veredicto, lectura = "no_reproducido", (
                    f"Los equipos medidos ({', '.join(sorted(wifi))}) se asociaron a la red "
                    "inalámbrica y completaron sus pruebas en los puntos registrados. La "
                    "cobertura de otros ambientes no se midió aquí.")
            else:
                veredicto, lectura = "parcial", (
                    f"Equipos con enlace inalámbrico: {sorted(wifi) or 'ninguno'}; equipos "
                    f"sin enlace inalámbrico: {sorted(otros) or 'ninguno'}. La ausencia de "
                    "señal solo puede afirmarse de los ambientes recorridos.")
            salida.append({"id": cifra["id"], "declarado": cifra["afirmacion"],
                           "medido": {"equipos_wifi": sorted(wifi),
                                      "equipos_sin_wifi": sorted(otros)},
                           "veredicto": veredicto, "lectura": lectura,
                           "fuente": cifra["fuente"]})

        elif cifra["id"] == "ocho_laboratorios":
            laboratorios = sorted({r.get("laboratorio") for r in registros if r.get("laboratorio")})
            estados = [registro.get("resultado") or {}
                       for registro in por_tipo(registros, "dhcp_estado")]
            con_falla = {r.get("laboratorio") for r in por_tipo(registros, "dhcp_estado")
                         if (r.get("resultado") or {}).get("clasificacion") in
                         ("manual_o_estatica", "sin_concesion_apipa")}
            if not estados:
                veredicto, lectura = "no_evaluado", "Sin muestras de DHCP."
            else:
                veredicto = "parcial"
                lectura = (f"Se midieron {len(laboratorios)} laboratorio(s): "
                           f"{', '.join(laboratorios)}. Con falla observada: "
                           f"{', '.join(sorted(con_falla)) or 'ninguno'}. La afirmación "
                           "sobre 8 laboratorios solo puede sostenerse en los medidos.")
            salida.append({"id": cifra["id"], "declarado": cifra["afirmacion"],
                           "medido": {"laboratorios_medidos": laboratorios,
                                      "con_falla_dhcp": sorted(con_falla)},
                           "veredicto": veredicto, "lectura": lectura,
                           "fuente": cifra["fuente"]})
    return salida


# --------------------------------------------------------------------------- #
# Presentación
# --------------------------------------------------------------------------- #
def fmt(valor, unidad="", decimales=2, ancho=0):
    if valor is None:
        texto = "—"
    elif isinstance(valor, float):
        texto = f"{valor:.{decimales}f}{unidad}"
    else:
        texto = f"{valor}{unidad}"
    return texto.rjust(ancho) if ancho else texto


def rango(estadistica: dict, unidad="", decimales=2) -> str:
    if not estadistica or estadistica.get("n") in (None, 0):
        return "—"
    return (f"{fmt(estadistica['mediana'], '', decimales)} "
            f"[{fmt(estadistica['p10'], '', decimales)}–"
            f"{fmt(estadistica['p90'], '', decimales)}]{unidad}")


def linea(caracteres="-", ancho=100):
    print(caracteres * ancho)


def informar(registros: list, salida_json=None) -> int:
    if not registros:
        print("No hay mediciones que analizar.")
        return 1

    reglas = DISENO["reglas_atribucion"]
    correcciones = corregir_por_subred(registros)
    grupos = agrupar(registros)
    marcas = sorted(r.get("timestamp_utc", "") for r in registros if r.get("timestamp_utc"))
    runs = sorted({r.get("run_id") for r in registros})
    labs = sorted({r.get("laboratorio") for r in registros})

    print()
    linea("=")
    print("INFORME DE MEDICIÓN — Mejora en la conectividad de red, EPIIS UNSAAC")
    linea("=")
    print(f"Muestras: {len(registros)}   runs: {len(runs)}   laboratorios: {', '.join(labs)}")
    print(f"Periodo UTC: {marcas[0]} .. {marcas[-1]}")
    print(f"Reglas de atribución: {RAIZ / 'config' / 'diseno.json'} (pre-registradas)")

    if correcciones:
        print()
        print("0. CORRECCIONES POR SUBRED (el almacén no se modifica)")
        linea()
        for laboratorio, cuantas in sorted(correcciones.items()):
            print(f"   laboratorio {laboratorio}: {cuantas} muestras reetiquetadas; "
                  "equipo = laboratorio-<último octeto de la IPv4>")
        print("   Motivo: etiqueta repetida (imágenes clonadas) o laboratorio declarado "
              "a mano. La IPv4 guardada en cada muestra manda.")

    print()
    print("1. CONTROL DE LA CORRIDA")
    linea()
    print(f"{'laboratorio':<12} {'condición':<20}{'run':<24}{'cli':>4}{'eq.':>5}{'rep':>5}"
          f"{'muestras':>10}")
    for (lab, condicion, clientes, run), conjunto in sorted(grupos.items()):
        equipos = len({r.get("etiqueta_equipo") for r in conjunto})
        repeticiones = len({r.get("repeticion") for r in conjunto})
        print(f"{lab:<12} {condicion:<20}{run[:23]:<24}{clientes:>4}{equipos:>5}"
              f"{repeticiones:>5}{len(conjunto):>10}")

    declarados = {r.get("clientes_totales_declarados") for r in registros
                  if r.get("clientes_totales_declarados")}
    observados = {c for _, _, c, _ in grupos}
    if declarados and declarados != observados:
        print()
        print(f"   concurrencia: declarada {sorted(declarados)} · observada en los datos "
              f"{sorted(observados)} (manda la observada; la declaración quedó como "
              "intención, no como cifra)")

    print()
    print("2. TRAMO LOCAL CONTRA SALIDA (medianas)")
    linea()
    print(f"{'laboratorio':<12} {'condición':<20}{'cli':>4}{'gw ms':>9}{'gw %':>7}"
          f"{'LAN baj':>11}{'salida baj':>11}{'razón':>8}{'esc.':>7}")
    detalle = {}
    for (lab, condicion, clientes, run), conjunto in sorted(grupos.items()):
        metricas = {
            "gw": metrica_ping(conjunto, "puerta_enlace"),
            "gw_carga": metrica_ping(conjunto, "puerta_enlace_bajo_carga"),
            "campus": metrica_ping(conjunto, "campus_unsaac"),
            "vps": metrica_ping(conjunto, "salida_vps"),
            "vps_carga": metrica_ping(conjunto, "salida_vps_bajo_carga"),
            "lan_bajada": metrica_capacidad(conjunto, "bajada", "local"),
            "lan_subida": metrica_capacidad(conjunto, "subida", "local"),
            "salida_bajada": metrica_capacidad(conjunto, "bajada", "salida"),
            "salida_subida": metrica_capacidad(conjunto, "subida", "salida"),
            "tasa_enlace_mbps": (max([d["tasa_enlace_mbps"] for d in
                                      metrica_enlace(conjunto).values()
                                      if d["tasa_enlace_mbps"]] or [None])),
        }
        escalamiento = escalamiento_de(grupos, lab, clientes)
        veredicto = atribuir(metricas, escalamiento, reglas)
        detalle[(lab, condicion, clientes, run)] = {
            "metricas": metricas, "veredicto": veredicto,
            "transacciones": metrica_transacciones(conjunto),
            "enlace": metrica_enlace(conjunto),
        }
        print(f"{lab:<12} {condicion:<20}{clientes:>4}"
              f"{fmt(metricas['gw']['latencia']['mediana'], '', 1):>9}"
              f"{fmt(metricas['gw']['perdida']['mediana'], '', 1):>7}"
              f"{fmt(metricas['lan_bajada']['individual']['mediana'], '', 2):>11}"
              f"{fmt(metricas['salida_bajada']['individual']['mediana'], '', 2):>11}"
              f"{fmt(veredicto['razon_salida_local'], '', 3):>8}"
              f"{fmt(None if escalamiento is None else round(escalamiento, 2), '', 2):>7}")

    print()
    print("2b. DETALLE CON PERCENTILES (p10–p90) Y CLIENTES POR REPETICIÓN")
    linea()
    for (lab, condicion, clientes, run), datos in sorted(detalle.items()):
        m = datos["metricas"]
        print(f"— {lab} · {condicion} · {clientes} cliente(s) · run {run}")
        filas = [
            ("puerta de enlace (ms)", m["gw"]["latencia"], "pérdida", m["gw"]["perdida"]["mediana"], "%"),
            ("red UNSAAC (ms)", m["campus"]["latencia"], "pérdida", m["campus"]["perdida"]["mediana"], "%"),
            ("VPS (ms)", m["vps"]["latencia"], "pérdida", m["vps"]["perdida"]["mediana"], "%"),
            ("LAN bajada (Mbps)", m["lan_bajada"]["individual"], "agregado", m["lan_bajada"]["agregado"]["mediana"], " Mbps"),
            ("LAN subida (Mbps)", m["lan_subida"]["individual"], "agregado", m["lan_subida"]["agregado"]["mediana"], " Mbps"),
            ("salida bajada (Mbps)", m["salida_bajada"]["individual"], "agregado", m["salida_bajada"]["agregado"]["mediana"], " Mbps"),
            ("salida subida (Mbps)", m["salida_subida"]["individual"], "agregado", m["salida_subida"]["agregado"]["mediana"], " Mbps"),
        ]
        for etiqueta, estad, extra, valor_extra, unidad in filas:
            print(f"   {etiqueta:<24}{rango(estad, '', 2):<30}"
                  f"{extra} {fmt(valor_extra, unidad, 2)}")
        if m["gw_carga"]["n"]:
            print(f"   {'gw con carga (ms)':<24}{rango(m['gw_carga']['latencia'], '', 1):<30}"
                  f"pérdida {fmt(m['gw_carga']['perdida']['mediana'], '%', 1)}")
        if m["vps_carga"]["n"]:
            print(f"   {'VPS con carga (ms)':<24}{rango(m['vps_carga']['latencia'], '', 1):<30}"
                  f"pérdida {fmt(m['vps_carga']['perdida']['mediana'], '%', 1)}")

    print()
    print("3. TRANSACCIONES REALES DEL CURSO")
    linea()
    for (lab, condicion, clientes, run), datos in sorted(detalle.items()):
        if not datos["transacciones"]:
            continue
        print(f"— {lab} · {condicion} · {clientes} cliente(s) · run {run}")
        print(f"   {'servicio':<26}{'ttfb p50':>9}{'ttfb p90':>9}{'Mbps p50':>10}"
              f"{'Mbps p90':>10}{'éxito':>8}{'n':>4}")
        for servicio, m in sorted(datos["transacciones"].items()):
            print(f"   {servicio:<26}{fmt(m['ttfb']['mediana'], '', 0):>9}"
                  f"{fmt(m['ttfb']['p90'], '', 0):>9}"
                  f"{fmt(m['mbps']['mediana'], '', 2):>10}"
                  f"{fmt(m['mbps']['p90'], '', 2):>10}"
                  f"{fmt(m['tasa_exito'], '', 0):>8}{m['n']:>4}")

    print()
    print("4. ESTADO DE DHCP Y DEL ENLACE (por equipo)")
    linea()
    print(f"{'equipo':<24}{'enlace':<12}{'dhcp':<24}{'ipv4':<16}{'puerta':<16}{'SSID/tasa'}")
    for etiqueta, datos in sorted(metrica_enlace(registros).items()):
        extra = datos["ssid"][0] if datos["ssid"] else ""
        tasa = f" {datos['tasa_enlace_mbps']} Mbps" if datos["tasa_enlace_mbps"] else ""
        print(f"{etiqueta:<24}{'/'.join(datos['tipo_enlace']):<12}"
              f"{str(datos['dhcp']):<24}{','.join(datos['ipv4'])[:15]:<16}"
              f"{','.join(datos['puerta'])[:15]:<16}{extra}{tasa}")

    print()
    print("5. ATRIBUCIÓN: ¿DÓNDE ESTÁ EL CUELLO DE BOTELLA?")
    linea()
    for (lab, condicion, clientes, run), datos in sorted(detalle.items()):
        v = datos["veredicto"]
        print(f"— {lab} · {condicion} · {clientes} cliente(s) · run {run}")
        print(f"   veredicto : {v['veredicto']}   (regla: {v['regla']})")
        print(f"   evidencia : LAN {fmt(v['lan_bajada_mbps'], ' Mbps', 2)} · "
              f"salida {fmt(v['salida_bajada_mbps'], ' Mbps', 2)} · "
              f"razón {fmt(v['razon_salida_local'], '', 3)} · "
              f"gw {fmt(v['gw_latencia_ms'], ' ms', 1)}/{fmt(v['gw_perdida_pct'], '%', 1)}"
              + (f" · eficiencia {fmt(v['eficiencia_lan'] * 100, '%', 1)}"
                 if v["eficiencia_lan"] is not None else ""))
        print(f"   lectura   : {v['implicacion']}")

    print()
    print("6. CIFRAS DECLARADAS CONTRA LO MEDIDO")
    linea()
    cifras = contrastar_cifras(registros, reglas)
    for cifra in cifras:
        declarado = cifra.get("declarado")
        medido = cifra.get("medido")
        print(f"— {cifra['id']}: {cifra['veredicto'].upper()}")
        print(f"   declarado : {declarado}")
        if isinstance(medido, dict):
            print(f"   medido    : {json.dumps(medido, ensure_ascii=False)}")
        else:
            print(f"   medido    : {fmt(medido, ' Mbps', 3)} (n={cifra.get('n')}, "
                  f"p10={fmt(cifra.get('p10'), '', 3)}, p90={fmt(cifra.get('p90'), '', 3)})")
        print(f"   lectura   : {cifra['lectura']}")
        if cifra.get("limite"):
            print(f"   límite    : {cifra['limite']}")

    print()
    print("7. QUÉ PERMITE AFIRMAR ESTA MEDICIÓN")
    linea()
    veredictos = [d["veredicto"]["veredicto"] for d in detalle.values()]
    conteo = {v: veredictos.count(v) for v in sorted(set(veredictos))}
    for veredicto, cantidad in conteo.items():
        print(f"   {veredicto}: {cantidad} grupo(s)")
    print("   Regla de lectura: un veredicto vale para la condición, hora y laboratorio "
          "medidos.")
    print("   No se extrapola a otros ambientes ni a otras horas sin medirlos.")

    if salida_json:
        contenido = {
            "generado_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "muestras": len(registros), "runs": runs, "laboratorios": labs,
            "grupos": {f"{k[0]}|{k[1]}|{k[2]}|{k[3]}": {"veredicto": d["veredicto"],
                                                  "metricas": d["metricas"],
                                                  "transacciones": d["transacciones"]}
                       for k, d in detalle.items()},
            "cifras_declaradas": cifras,
            "reglas": reglas,
        }
        Path(salida_json).write_text(
            json.dumps(contenido, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")
        print(f"\n   veredictos también en JSON: {salida_json}")
    return 0


# --------------------------------------------------------------------------- #
# Subcomandos de operación
# --------------------------------------------------------------------------- #
def traer(endpoint: str, run, salida: Path) -> int:
    url = endpoint.rstrip("/")
    if run:
        url += f"?run={run}"
    msg(f"descargando {url}")
    try:
        with urllib.request.urlopen(url, timeout=60) as respuesta:
            crudo = respuesta.read().decode("utf-8")
    except (urllib.error.URLError, OSError) as exc:
        aviso(f"no se pudo descargar: {exc}")
        return 1
    lineas = [l for l in crudo.splitlines() if l.strip()]
    registros = []
    for linea in lineas:
        try:
            registros.append(json.loads(linea))
        except json.JSONDecodeError:
            aviso("línea inválida recibida; se omite")
    escribir_jsonl(salida, registros)
    msg(f"{len(registros)} mediciones guardadas en {salida}")
    return 0


def reenviar(archivo: Path, endpoint: str) -> int:
    registros = leer_jsonl(archivo)
    if not registros:
        aviso("el archivo no tiene mediciones")
        return 1
    msg(f"reenviando {len(registros)} mediciones a {endpoint}")
    cuerpo = json.dumps({"mediciones": registros}, ensure_ascii=False).encode("utf-8")
    peticion = urllib.request.Request(
        endpoint, data=cuerpo, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(peticion, timeout=60) as respuesta:
            detalle = json.loads(respuesta.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        aviso(f"envío fallido: {exc}; los datos siguen en {archivo}")
        return 1
    msg(f"respuesta del servidor: {json.dumps(detalle, ensure_ascii=False)}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Análisis de las mediciones de conectividad.")
    sub = p.add_subparsers(dest="comando")

    q = sub.add_parser("informar", help="informe legible y veredictos")
    q.add_argument("archivos", nargs="+")
    q.add_argument("--json", default=None)

    t = sub.add_parser("traer", help="descarga las mediciones del VPS")
    t.add_argument("--endpoint", default=None)
    t.add_argument("--run", default=None)
    t.add_argument("--salida", required=True)

    r = sub.add_parser("reenviar", help="reintenta la subida de un JSONL local")
    r.add_argument("archivo")
    r.add_argument("--endpoint", default=None)

    args = p.parse_args(argv)
    if args.comando == "informar":
        return informar(cargar(args.archivos), args.json)
    if args.comando == "traer":
        endpoint = args.endpoint or endpoint_mediciones(leer_env())
        if not endpoint:
            aviso("falta --endpoint o RESULTS_ENDPOINT en .env")
            return 2
        return traer(endpoint, args.run, Path(args.salida))
    if args.comando == "reenviar":
        endpoint = args.endpoint or endpoint_mediciones(leer_env())
        if not endpoint:
            aviso("falta --endpoint o RESULTS_ENDPOINT en .env")
            return 2
        return reenviar(Path(args.archivo), endpoint)
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
