#!/usr/bin/env python3
"""Orquestador de la medición de conectividad — EPIIS UNSAAC.

Diseño: cuatro casillas (hora valle/punta x 1/N clientes) más una observación en
uso real. En cada repetición se mide, en este orden:

  fase "previa"  latencia al primer salto, a la red de la UNSAAC y al VPS; estado
                 de DHCP; transacciones reales del curso (una sesión de usuario)
  fase "carga"   N clientes simultáneos transfiriendo contra el servidor de
                 referencia del laboratorio y contra el VPS; mientras tanto, un
                 cliente mide latencia al primer salto y al VPS

Cada muestra es una línea JSON con fecha, hora, laboratorio, máquina, condición,
run y número de clientes concurrentes. Nunca se sobrescribe nada: el archivo del
run se abre en modo append y cada muestra lleva su propio id.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from comun import (ESQUEMA, RAIZ, ahora, aviso, cargar_json, endpoint_capacidad,
                   etiqueta_desde_ip, red_del_laboratorio,
                   endpoint_mediciones, error, escribir_jsonl, es_equipo_local,
                   host_de_url, leer_env, msg, normalizar_capacidad, nuevo_id)
from pruebas import capacidad_bajada, capacidad_subida, latencia_tcp, peticion_http
from red import estado_dhcp, info_enlace, ping_icmp, renovar_dhcp

CONDICIONES = ("linea_base", "punta_1", "punta_concurrente", "valle_concurrente",
               "uso_real", "autoprueba")
CONDICIONES_CONCURRENTES = ("punta_concurrente", "valle_concurrente")


# --------------------------------------------------------------------------- #
# Contexto de la corrida
# --------------------------------------------------------------------------- #
def franja_actual(ventanas: list) -> str:
    hora = time.strftime("%H:%M")
    for ventana in ventanas:
        if ventana["inicio"] <= hora <= ventana["fin"]:
            return "punta"
    return "valle"


def construir_contexto(args, diseno: dict, red: dict) -> dict:
    marcas = ahora()
    return {
        "esquema": ESQUEMA,
        "run_id": args.run,
        "repeticion": args.repeticion_actual,
        "laboratorio": args.laboratorio,
        "segmento_red": getattr(args, "segmento", ""),
        "laboratorio_declarado": getattr(args, "laboratorio_declarado", ""),
        "ambiente": args.ambiente,
        "condicion": args.condicion,
        "condicion_origen": getattr(args, "condicion_origen", "declarada"),
        "franja_horaria": franja_actual(diseno.get("ventanas_punta", [])),
        "clientes_concurrentes": args.clientes,
        "clientes_totales_declarados": args.clientes_totales,
        "etiqueta_equipo": args.etiqueta_equipo,
        "maquina": {
            "etiqueta": args.etiqueta_equipo,
            "hostname": red.get("hostname"),
            "so": red.get("so"),
            "so_version": red.get("so_version"),
            "python": platform.python_version(),
        },
        "timestamp_utc": marcas["timestamp_utc"],
        "timestamp_local": marcas["timestamp_local"],
        "zona_horaria": marcas["zona_horaria"],
        "hora_local": marcas["hora_local"],
        "fecha_local": marcas["fecha_local"],
    }


def muestra(contexto: dict, tipo: str, tramo: str, objetivo: str,
            resultado: dict, fase: str = "previa", repeticion: int = 1,
            indice_cliente: int = 0, red: dict = None) -> dict:
    marcas = ahora()
    registro = {
        "esquema": ESQUEMA,
        "id_medicion": f"{contexto['run_id']}-{nuevo_id()}",
        "run_id": contexto["run_id"],
        "repeticion": repeticion,
        "fase": fase,
        "laboratorio": contexto["laboratorio"],
        "ambiente": contexto["ambiente"],
        "condicion": contexto["condicion"],
        "franja_horaria": contexto["franja_horaria"],
        "clientes_concurrentes": contexto["clientes_concurrentes"],
        "clientes_totales_declarados": contexto["clientes_totales_declarados"],
        "etiqueta_equipo": contexto["etiqueta_equipo"],
        "maquina": contexto["maquina"],
        "timestamp_utc": marcas["timestamp_utc"],
        "timestamp_local": marcas["timestamp_local"],
        "zona_horaria": marcas["zona_horaria"],
        "hora_local": marcas["hora_local"],
        "fecha_local": marcas["fecha_local"],
        "indice_cliente": indice_cliente,
        "prueba": {"tipo": tipo, "tramo": tramo, "objetivo": objetivo, "fase": fase},
        "resultado": resultado,
        "red": red or {},
    }
    return registro


# --------------------------------------------------------------------------- #
# Envío al VPS con respaldo local
# --------------------------------------------------------------------------- #
def subir(endpoint: str, registros: list, tiempo_espera: float = 20.0) -> dict:
    if not endpoint:
        return {"enviado": False, "motivo": "RESULTS_ENDPOINT no configurado"}
    cuerpo = json.dumps({"mediciones": registros}, ensure_ascii=False).encode("utf-8")
    peticion = urllib.request.Request(
        endpoint, data=cuerpo, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8",
                 "User-Agent": "pens-ia-mediciones/1.0"})
    try:
        with urllib.request.urlopen(peticion, timeout=tiempo_espera) as respuesta:
            detalle = json.loads(respuesta.read() or b"{}")
            return {"enviado": True, "estado_http": respuesta.status,
                    "respuesta": detalle}
    except urllib.error.HTTPError as exc:
        return {"enviado": False, "estado_http": exc.code,
                "motivo": f"HTTP {exc.code}: {exc.reason}"}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"enviado": False, "motivo": f"{type(exc).__name__}: {exc}"}


def registrar_envio(ruta: Path, registros: list, envio: dict) -> None:
    escribir_jsonl(ruta, [{
        "timestamp_utc": ahora()["timestamp_utc"],
        "mediciones": [r["id_medicion"] for r in registros],
        "cantidad": len(registros),
        "endpoint": envio.get("endpoint"),
        "enviado": envio["enviado"],
        "detalle": {k: v for k, v in envio.items() if k != "enviado"},
    }])


# --------------------------------------------------------------------------- #
# Bloques de medición
# --------------------------------------------------------------------------- #
def bloque_previa(ctx, red, args, diseno, catalogo, objetivos, registrar):
    """Sesión de un usuario sin carga sintética: latencia, DHCP y transacciones."""
    paquetes = args.paquetes

    def emitir(tipo, tramo, objetivo, resultado, fase="previa"):
        registrar(muestra(ctx, tipo, tramo, objetivo, resultado,
                          fase=fase, repeticion=ctx["repeticion"], red=red))

    for objetivo in objetivos:
        if objetivo["tramo"] == "salida" and args.sin_salida:
            continue
        destino = _resolver_destino(objetivo, red, args)
        if not destino:
            aviso(f"sin destino para {objetivo['id']}: se omite")
            continue
        resultado = ping_icmp(destino, paquetes=paquetes, espera_ms=args.espera_ms)
        emitir("ping_icmp", objetivo["tramo"], destino,
               dict(resultado, identificador=objetivo["id"], nombre=objetivo["nombre"],
                    fuente=objetivo["fuente"], mide=objetivo["mide"],
                    limite=objetivo["limite"]))

    estado = estado_dhcp(red)
    emitir("dhcp_estado", "local", red.get("puerta_enlace") or "sin_puerta", estado)

    if args.dhcp_renovar:
        msg("renovando DHCP (intrusivo): el equipo quedará sin red unos segundos")
        emitir("dhcp_renovar", "local", red.get("interfaz") or "sin_interfaz",
               renovar_dhcp(red.get("interfaz")))
        red = info_enlace()

    servicios = catalogo["servicios"]
    if args.catalogo == "nucleo":
        permitidos = set(catalogo["nucleo"])
        servicios = [s for s in servicios if s["id"] in permitidos]
    if args.solo:
        servicios = [s for s in servicios if s["id"] in args.solo]

    for servicio in servicios:
        if args.sin_salida:
            continue
        for _ in range(max(1, diseno["defaults"]["repeticiones_transaccion"])):
            resultado = peticion_http(
                servicio["url"],
                tope_bytes=min(servicio.get("tope_bytes", args.tope_bytes), args.tope_bytes),
                tiempo_espera=args.tiempo_espera,
                verificar_tls=not args.tls_inseguro)
            emitir("transaccion_web", servicio["tramo"], servicio["url"],
                   dict(resultado, servicio=servicio["id"], nombre=servicio["nombre"],
                        accion=servicio["accion"], fuente=servicio["fuente"],
                        servicio_externo=servicio["servicio_externo"],
                        requiere_sesion=servicio["requiere_sesion"],
                        limite=servicio["limite"]))

    if args.paquetes_latencia_tcp > 0:
        for servicio in servicios:
            if args.sin_salida:
                continue
            host = host_de_url(servicio["url"])
            if not host:
                continue
            resultado = latencia_tcp(host[0], host[1],
                                     intentos=args.paquetes_latencia_tcp,
                                     tiempo_espera=min(5.0, args.tiempo_espera))
            emitir("latencia_tcp", "salida", host[0],
                   dict(resultado, servicio=servicio["id"]))


def _resolver_destino(objetivo: dict, red: dict, args):
    destino = objetivo.get("destino", "")
    if destino == "PUERTA_ENLACE":
        return red.get("puerta_enlace") or red.get("puerta_enlace_inferida")
    if destino == "HOST_VPS":
        base = args.servidor_salida or endpoint_capacidad(leer_env())
        if not base:
            return None
        host = host_de_url(base)
        return host[0] if host else None
    return destino


def _capacidad_de(objetivo: dict, args, diseno):
    """Devuelve (base_url, es_local) para un extremo de capacidad."""
    if objetivo == "local":
        return args.servidor_local, True
    base = args.servidor_salida or endpoint_capacidad(leer_env())
    return base, False


def bloque_carga(ctx, red, args, registrar, repeticion):
    """N clientes simultáneos: caudal agregado del tramo local y de la salida.

    Mientras los clientes transfieren, este equipo mide latencia al primer salto y
    al VPS: es la latencia que el usuario percibe con el aula llena, no en reposo.
    """
    base_local = args.servidor_local
    base_salida = None if args.sin_salida else (
        args.servidor_salida or endpoint_capacidad(leer_env()))
    if not base_local and not base_salida:
        aviso("sin servidor de referencia ni VPS configurado: no hay prueba de caudal")
        return

    def emitir(tipo, tramo, objetivo, resultado, indice=0):
        registrar(muestra(ctx, tipo, tramo, objetivo, resultado, fase="carga",
                          repeticion=repeticion, indice_cliente=indice, red=red))

    def cliente(indice: int):
        for base, tramo in ((base_local, "local"), (base_salida, "salida")):
            if not base:
                continue
            emitir("capacidad_bajada", tramo, base,
                   capacidad_bajada(base, args.tope_bytes_capacidad, args.tiempo_espera,
                                    verificar_tls=not args.tls_inseguro), indice)
            emitir("capacidad_subida", tramo, base,
                   capacidad_subida(base, args.tope_bytes_capacidad_subida,
                                    args.tiempo_espera,
                                    verificar_tls=not args.tls_inseguro), indice)

    with ThreadPoolExecutor(max_workers=max(1, args.clientes)) as ejecutor:
        futuros = [ejecutor.submit(cliente, i) for i in range(max(1, args.clientes))]
        if args.paquetes_carga > 0:
            destinos = [("puerta_enlace", "local",
                         red.get("puerta_enlace") or red.get("puerta_enlace_inferida"))]
            if not args.sin_salida:
                destinos.append(("salida_vps", "salida",
                                 _resolver_destino({"destino": "HOST_VPS"}, red, args)))
            for nombre, tramo, destino in destinos:
                if not destino:
                    continue
                resultado = ping_icmp(destino, paquetes=args.paquetes_carga,
                                      espera_ms=args.espera_ms)
                emitir("ping_icmp", tramo, destino,
                       dict(resultado, identificador=f"{nombre}_bajo_carga",
                            nota="medido mientras N clientes transfieren"))
        for futuro in futuros:
            futuro.result()


# --------------------------------------------------------------------------- #
# Plan y validaciones
# --------------------------------------------------------------------------- #
def imprimir_plan(diseno: dict) -> None:
    print("Protocolo pre-registrado (config/diseno.json)\n")
    print(f"{'ID':<4}{'condición':<20}{'franja':<16}{'clientes':<26}")
    for paso in diseno["protocolo"]:
        print(f"{paso['id']:<4}{paso['condicion']:<20}{paso['franja']:<16}"
              f"{str(paso['clientes']):<26}")
        print(f"    propósito: {paso['proposito']}")
        print(f"    comando  : {paso['comando']}\n")

    reglas = diseno["reglas_atribucion"]
    print("Reglas de atribución, en orden (la primera que se cumple manda):")
    for numero, nombre in enumerate(reglas.get("orden", []), 1):
        regla = reglas.get(nombre) or {}
        valores = {k: v for k, v in regla.items() if k != "justificacion"}
        print(f"  {numero}. {nombre}  {valores}")
        if regla.get("justificacion"):
            print(f"     {regla['justificacion']}")

    print("\nCifras declaradas que el experimento puede contradecir:")
    for cifra in diseno.get("cifras_declaradas_a_contrastar", []):
        objeto = cifra.get("valor_mbps") or cifra.get("afirmacion")
        print(f"  - {cifra['id']}: {objeto}")
        print(f"    fuente: {cifra['fuente']}")
    print("\nControles del diseño:")
    for control in diseno.get("controles", []):
        print(f"  - {control}")
    print()


def validar_red_institucional(args, red: dict) -> bool:
    """Regla 8: solo red institucional. Si se declara el SSID esperado, se exige."""
    esperado = args.ssid_esperado
    if not esperado:
        return True
    ssid = red.get("ssid")
    if red.get("tipo_enlace") == "wifi" and ssid != esperado:
        error(f"el equipo está en la red Wi-Fi '{ssid or 'sin SSID'}', no en "
              f"'{esperado}'.")
        error("Regla del experimento: solo red institucional, nunca datos móviles ni "
              "redes personales. Conecta el equipo a la red de la institución.")
        return False
    return True


def run_por_defecto(laboratorio: str, condicion: str) -> str:
    """Nombre de corrida que coincide en todos los equipos sin escribirlo.

    Con la hora en el nombre, dos equipos que empiezan en minutos distintos
    quedaban en runs separados y el análisis no los sumaba; con laboratorio,
    condición y fecha, todos los equipos de la misma franja caen en el mismo
    grupo. Para distinguir dos intentos el mismo día, pasa --run.
    """
    fecha = time.strftime("%Y-%m-%d")
    etiqueta = condicion.replace("_concurrente", "").replace("_", "-")
    return f"{laboratorio}-{etiqueta}-{fecha}"


def condicion_derivada(diseno: dict, clientes: int) -> str:
    """La condición sale de la hora y de la concurrencia, no de la memoria de nadie.

    Punta 09:00-11:00 y 16:00-18:00 (config/diseno.json). Con más de un cliente la
    condición es la variante concurrente; con uno, la de sesión única.
    """
    franja = franja_actual(diseno.get("ventanas_punta", []))
    if clientes > 1:
        return "punta_concurrente" if franja == "punta" else "valle_concurrente"
    return "punta_1" if franja == "punta" else "linea_base"


def validar(args, diseno):
    for etiqueta, url in (("--servidor-local", args.servidor_local),
                          ("--servidor-salida", args.servidor_salida)):
        if url and es_equipo_local(url) and not args.permitir_localhost:
            error(f"{etiqueta} apunta a este mismo equipo ({url}).")
            error("Medir el tramo local contra la propia máquina no mide la red del "
                  "laboratorio: el tráfico no sale de la interfaz.")
            error("Ejecuta el servidor de referencia en otro equipo del mismo laboratorio, "
                  "o usa --permitir-localhost solo para probar el flujo.")
            return False
    if args.condicion in CONDICIONES_CONCURRENTES and args.clientes < 2:
        error(f"la condición {args.condicion} exige --clientes N con N >= 2")
        error("N sale del inventario de equipos de la Fase 1; el aforo declarado de 24 "
              "alumnos es solo un techo (data-adicional/1-requisitos.md, ficha 5)")
        return False
    if args.clientes_totales < args.clientes:
        error("--clientes-totales no puede ser menor que --clientes de este equipo")
        return False
    if args.condicion == "autoprueba" and not args.sin_salida:
        error("la autoprueba es local: se ejecuta con --sin-salida y laboratorio AUTOPRUEBA")
        return False
    if not args.servidor_local and not args.sin_salida:
        aviso("sin --servidor-local no se puede separar el tramo local de la salida:")
        aviso("el veredicto de atribución quedará como no concluyente. Ejecuta")
        aviso("./medir.sh --servidor-local en otro equipo del mismo laboratorio.")
    if args.sin_salida and args.condicion != "autoprueba":
        aviso("--sin-salida: solo se mide el tramo local; la salida queda sin evaluar")
    return True


# --------------------------------------------------------------------------- #
# Principal
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Medición de conectividad EPIIS: tramo local contra salida a Internet.")
    p.add_argument("--laboratorio", help="código del laboratorio o ambiente (ej. 309)")
    p.add_argument("--ambiente", default="", help="descripción libre del punto de medida")
    p.add_argument("--condicion", choices=CONDICIONES, default=None,
                   help="por defecto se deriva de la hora (punta/valle) y de --clientes")
    p.add_argument("--run", default=None,
                   help="por defecto <laboratorio>-<franja>-<fecha>, igual en todos los "
                        "equipos; pásalo para separar dos corridas de la misma franja")
    p.add_argument("--repeticiones", type=int, default=None)
    p.add_argument("--clientes", type=int, default=1,
                   help="clientes concurrentes de ESTE equipo")
    p.add_argument("--clientes-totales", type=int, default=None,
                   help="clientes concurrentes sumados entre todos los equipos")
    p.add_argument("--etiqueta-equipo", default=None, help="ej. PC-309-07")
    p.add_argument("--servidor-local", default=None,
                   help="URL del servidor de referencia del laboratorio (tramo local)")
    p.add_argument("--servidor-salida", default=None,
                   help="URL de capacidad de la salida (por defecto se deriva del .env)")
    p.add_argument("--salida", default=str(RAIZ / "resultados"))
    p.add_argument("--paquetes", type=int, default=None, help="paquetes ICMP por objetivo")
    p.add_argument("--paquetes-carga", type=int, default=None,
                   help="paquetes ICMP medidos mientras N clientes transfieren")
    p.add_argument("--paquetes-latencia-tcp", type=int, default=None,
                   help="intentos de latencia TCP por servicio (0 desactiva)")
    p.add_argument("--espera-ms", type=int, default=1000, help="espera por paquete ICMP")
    p.add_argument("--tope-bytes", type=int, default=None, help="tope por transacción")
    p.add_argument("--tope-bytes-capacidad", type=int, default=None)
    p.add_argument("--tope-bytes-capacidad-subida", type=int, default=None)
    p.add_argument("--tiempo-espera", type=float, default=None, help="espera por prueba (s)")
    p.add_argument("--catalogo", choices=("nucleo", "completo"), default="nucleo")
    p.add_argument("--solo", default=None,
                   help="ids de servicios separados por coma (filtro de transacciones)")
    p.add_argument("--sin-salida", action="store_true",
                   help="no medir nada fuera de la red local")
    p.add_argument("--sin-envio", action="store_true", help="no enviar a la API del VPS")
    p.add_argument("--tls-inseguro", action="store_true",
                   help="no verificar certificados (solo si hay inspección TLS institucional)")
    p.add_argument("--dhcp-renovar", action="store_true",
                   help="intrusivo: fuerza release/renew y mide el tiempo hasta obtener IP")
    p.add_argument("--ssid-esperado", default=None,
                   help="nombre exacto de la red institucional; si el equipo Wi-Fi está en "
                        "otra red, la corrida se detiene")
    p.add_argument("--permitir-localhost", action="store_true",
                   help="permite medir contra 127.0.0.1 (solo para autopruebas)")
    p.add_argument("--pocas-muestras", action="store_true",
                   help="corrida corta para humo o uso real: 1 repetición, pocas pruebas")
    p.add_argument("--plan", action="store_true", help="imprime el protocolo y sale")
    p.add_argument("--version", action="store_true")
    args = p.parse_args(argv)

    diseno = cargar_json(RAIZ / "config" / "diseno.json")
    catalogo = cargar_json(RAIZ / "config" / "transacciones.json")

    if args.version:
        print(f"mediciones pens-ia {diseno['version']}")
        return 0
    if args.plan:
        imprimir_plan(diseno)
        return 0
    if not args.laboratorio:
        # Se infiere de la subred más abajo, cuando ya se conoce la IPv4 del equipo.
        pass
    if args.solo:
        args.solo = {s.strip() for s in args.solo.split(",") if s.strip()}

    defaults = diseno["defaults"]
    args.repeticiones = args.repeticiones or defaults["repeticiones"]
    args.paquetes = args.paquetes or defaults["paquetes_ping"]
    args.paquetes_latencia_tcp = (defaults.get("paquetes_latencia_tcp", 5)
                                  if args.paquetes_latencia_tcp is None
                                  else args.paquetes_latencia_tcp)
    args.paquetes_carga = (defaults.get("paquetes_ping_transaccion", 5)
                           if args.paquetes_carga is None else args.paquetes_carga)
    args.tope_bytes = args.tope_bytes or defaults["tope_bytes"]
    args.tope_bytes_capacidad = args.tope_bytes_capacidad or defaults["tope_bytes_capacidad"]
    args.tope_bytes_capacidad_subida = (args.tope_bytes_capacidad_subida
                                       or defaults["tope_bytes_capacidad_subida"])
    args.tiempo_espera = args.tiempo_espera or defaults["tiempo_espera_s"]
    args.clientes_totales = args.clientes_totales or args.clientes
    args.servidor_local = normalizar_capacidad(args.servidor_local)
    args.servidor_salida = normalizar_capacidad(args.servidor_salida) \
        if args.servidor_salida else None

    if args.pocas_muestras:
        args.repeticiones = 1
        args.paquetes = min(5, args.paquetes)
        args.paquetes_carga = 3
        args.paquetes_latencia_tcp = min(3, args.paquetes_latencia_tcp)
        args.tope_bytes = min(262144, args.tope_bytes)
        args.tope_bytes_capacidad = min(1048576, args.tope_bytes_capacidad)
        args.tope_bytes_capacidad_subida = min(524288, args.tope_bytes_capacidad_subida)

    if not validar(args, diseno):
        return 2

    env = leer_env()
    endpoint = None if args.sin_envio else endpoint_mediciones(env)
    if not args.sin_envio and not endpoint:
        aviso("RESULTS_ENDPOINT no está configurado en .env: los resultados se guardan "
              "solo en local (JSONL). Copia .env.example a .env y pon el dominio del VPS")

    args.repeticion_actual = 0
    red = info_enlace()
    if not validar_red_institucional(args, red):
        return 2

    args.laboratorio_declarado = args.laboratorio or ""
    entrada = red_del_laboratorio(red.get("ipv4"))
    if entrada:
        args.segmento = str(entrada.get("segmento") or entrada.get("laboratorio") or "")
        labs = [str(x) for x in entrada.get("labs", [])]
        if args.laboratorio and labs and str(args.laboratorio) not in labs:
            aviso(f"declaraste el laboratorio {args.laboratorio}, pero la subred del equipo "
                  f"({red.get('ipv4')}) es el segmento {args.segmento}: revisa dónde estás "
                  "conectado")
    else:
        args.segmento = ""
        if not args.laboratorio:
            error("no se pudo inferir el segmento por la subred del equipo "
                  f"({red.get('ipv4') or 'sin IPv4'}): no está en config/redes.json.")
            error("Pasa --laboratorio N o agrega la subred al mapa antes de medir.")
            return 2

    if args.segmento:
        msg(f"segmento {args.segmento} inferido por la subred "
            f"({red.get('ipv4')} -> {entrada.get('ambiente') or 'config/redes.json'})")
    args.laboratorio = args.segmento or str(args.laboratorio)

    if not args.etiqueta_equipo:
        args.etiqueta_equipo = (etiqueta_desde_ip(red.get("ipv4"), args.laboratorio)
                               or f"{platform.node()}")

    if not args.condicion:
        args.condicion = condicion_derivada(diseno, args.clientes)
        args.condicion_origen = "derivada"
        msg(f"condición {args.condicion} derivada de la hora y de --clientes "
            f"({args.clientes}); usa --condicion para declararla explícitamente")
    else:
        args.condicion_origen = "declarada"

    args.run = args.run or run_por_defecto(args.laboratorio, args.condicion)
    ctx = construir_contexto(args, diseno, red)

    carpeta = Path(args.salida)
    carpeta.mkdir(parents=True, exist_ok=True)
    archivo = carpeta / f"{args.run}.jsonl"
    diario = carpeta / f"{args.run}-envios.jsonl"

    pendientes = []
    candado = threading.Lock()

    def registrar(registro):
        with candado:
            pendientes.append(registro)

    envios = {"aceptadas": 0, "lotes_ok": 0, "pendientes": 0, "motivo": ""}

    def volcar():
        with candado:
            lote, pendientes[:] = list(pendientes), []
        escribir_jsonl(archivo, lote)
        if lote and not args.sin_envio:
            if endpoint:
                envio = subir(endpoint, lote)
                envio["endpoint"] = endpoint
            else:
                envio = {"enviado": False, "endpoint": None,
                         "motivo": "RESULTS_ENDPOINT no configurado en .env"}
            registrar_envio(diario, lote, envio)
            if envio["enviado"]:
                envios["aceptadas"] += len(lote)
                envios["lotes_ok"] += 1
            else:
                envios["pendientes"] += len(lote)
                envios["motivo"] = str(envio.get("motivo") or envio.get("estado_http")
                                        or "sin detalle")
                aviso(f"no se pudo enviar el lote ({envio.get('motivo')}); "
                      f"queda en {archivo.name} para --reenviar")
        return len(lote)

    msg(f"run {args.run} · laboratorio {args.laboratorio} · condición {args.condicion} · "
        f"{args.clientes} cliente(s) en este equipo de {args.clientes_totales} declarados")
    msg(f"franja detectada: {ctx['franja_horaria']} (ventanas de punta: "
        + ", ".join(f"{v['inicio']}-{v['fin']}" for v in diseno['ventanas_punta']) + ")")
    if args.condicion == "punta_1" and ctx["franja_horaria"] != "punta":
        aviso("la condición declara hora punta pero la hora actual cae fuera de la "
              "ventana: la muestra queda marcada con la franja real")
    if args.condicion in ("valle_concurrente", "linea_base") and ctx["franja_horaria"] == "punta":
        aviso("la condición declara hora valle pero la hora actual es de punta")
    msg(f"tramo local: {args.servidor_local or 'sin servidor de referencia'}")
    msg(f"salida: {args.servidor_salida or endpoint_capacidad(env) or 'sin extremo de salida'}")
    msg(f"archivo: {archivo}")

    registrar(muestra(ctx, "configuracion_red", "local", "equipo", red,
                      fase="contexto", repeticion=0, red=red))
    volcar()

    objetivos = catalogo["objetivos_icmp"]
    inicio = time.monotonic()
    try:
        for repeticion in range(1, args.repeticiones + 1):
            msg(f"repetición {repeticion}/{args.repeticiones}")
            red = info_enlace()
            args.repeticion_actual = repeticion
            ctx = construir_contexto(args, diseno, red)
            ctx["franja_horaria"] = franja_actual(diseno["ventanas_punta"])
            bloque_previa(ctx, red, args, diseno, catalogo, objetivos, registrar)
            volcar()
            bloque_carga(ctx, red, args, registrar, repeticion)
            volcar()
    except KeyboardInterrupt:
        aviso("interrumpido: se conserva lo medido hasta aquí")
        volcar()
        return 130
    except Exception as exc:  # noqa: BLE001 — no perder evidencia por un fallo inesperado
        error(f"fallo durante la medición: {type(exc).__name__}: {exc}")
        volcar()
        return 1
    volcar()

    duracion = time.monotonic() - inicio
    total = len([l for l in archivo.open(encoding="utf-8") if l.strip()]) if archivo.exists() else 0
    msg(f"fin: {total} muestras en {archivo} ({duracion/60:.1f} min)")

    # Qué llegó al VPS, sin que nadie tenga que revisar archivos a mano.
    if args.sin_envio:
        aviso("corrida sin envío (--sin-envio): nada salió de este equipo")
    elif not endpoint:
        aviso("no se envió nada: falta RESULTS_ENDPOINT en .env")
        aviso(f"el respaldo local queda en {archivo.name}; reenvíalo con "
              f"./medir.sh --reenviar {archivo}")
    elif envios["pendientes"]:
        aviso(f"al VPS llegaron {envios['aceptadas']} muestras en {envios['lotes_ok']} lote(s); "
              f"quedaron {envios['pendientes']} muestras sin enviar ({envios['motivo']})")
        aviso(f"reenvía con: ./medir.sh --reenviar {archivo}")
    else:
        msg(f"al VPS llegaron {envios['aceptadas']} muestras en {envios['lotes_ok']} lote(s); "
            "nada pendiente")
    msg(f"análisis: ./medir.sh --analizar {archivo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
