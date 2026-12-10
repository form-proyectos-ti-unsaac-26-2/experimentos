# AGENTS.md

Contrato operativo para agentes (y para cualquiera que toque el repo sin leer el
README entero). El README raíz explica **por qué** el experimento está diseñado
así; el README de cada carpeta explica su operación. Este archivo dice qué se
puede tocar, qué no, y cómo se verifica que no rompiste nada.

## Qué es este repositorio

Dos proyectos autocontenidos, sin dependencias de terceros (Python 3.8+ y Bash):

| Carpeta | Qué es | Punto de entrada | Autoprueba |
|---|---|---|---|
| `script-mediciones-pens-ia/` | El medidor: mide tramo local y salida, guarda evidencia y envía al VPS | `./medir.sh` | `./medir.sh --autoprueba` (31 comprobaciones) |
| `api-pens-ia/` | API recolectora: recibe mediciones y las anexa a un JSONL | `sudo ./deploy.sh` | `./deploy.sh --probar` (26 comprobaciones) |

Ambos se verifican **solo** con sus autopruebas: no hay CI, ni linter, ni
formateador, ni `requirements.txt`. Si tocás algo, el criterio de "no rompí nada"
es que las dos autopruebas den 31/31 y 26/26.

## Invariantes — no negociables

1. **La evidencia no se reescribe.** El almacén (`api-pens-ia/datos/mediciones.jsonl`)
   es append-only; cada muestra lleva `_recibido_utc` del servidor. Nunca editar,
   reordenar ni "corregir" ese archivo. Las etiquetas equivocadas se arreglan al
   analizar (`src/analisis.py: corregir_por_subred`), no en el almacén.
2. **El diseño es pre-registrado.** `config/diseno.json` fija umbrales y ventanas
   de punta *antes* de medir. Cambiarlo después de ver datos invalida la prueba.
3. **`--lab`/`--condicion` no se inventan.** `config/redes.json` mapea subred →
   segmento; la condición y el `--run` se derivan. Si algo no se puede derivar, el
   script falla con mensaje, no adivina.
4. **Nada de secretos en el repo.** `.env` está ignorado; las credenciales del VPS
   viven en `ssh acuare` (`/etc/hermes/`), fuera del alcance del agente.
5. **Commits**: Conventional Commits en español, impersonales (`se agrega`, `se
   corrige`), ≤72 caracteres de asunto. Sin firmas de IA. No usar `--no-verify`.

## Mapa del repositorio

```
README.md                       por qué del experimento, decisiones, límites
AGENTS.md                       este archivo (operación para agentes)
script-mediciones-pens-ia/
  medir.sh                      punto de entrada único (bash; en Windows Git Bash)
  src/medir.py                  motor: contexto, pruebas, envío al VPS
  src/red.py                    sondas del SO: ping, DNS, ipconfig/netsh
  src/pruebas.py                transacciones HTTP, capacidad, latencia TCP
  src/analisis.py               informe, veredictos, traer, reenviar, corrección por subred
  src/comun.py                  tiempo, estadística, JSONL, .env, mapa de subredes
  src/servidor_referencia.py    rol servidor de referencia del tramo local
  config/diseno.json            protocolo y reglas de atribución (pre-registrado)
  config/redes.json             subred → segmento (192.168.0.* y 192.168.100.*)
  config/transacciones.json     catálogo de transacciones reales
  tests/autoprueba.py           31 comprobaciones locales, sin red del laboratorio
  resultados/vps-*.jsonl        evidencia cruda del VPS (versionada)
api-pens-ia/
  app/servidor.py               HTTP stdlib: /v1/* + almacén JSONL
  deploy.sh                     venv, unidad systemd, salud; --probar, --estado
  .env.example                  API_HOST, API_PUERTO, API_DATOS
```

## Cómo se ejecuta

```bash
cd script-mediciones-pens-ia
./medir.sh --autoprueba                      # 31/31, sin red del laboratorio
./medir.sh --plan                            # protocolo pre-registrado y comandos
./medir.sh --clientes 6                      # medir (laboratorio, condición y run se derivan)
./medir.sh --analizar resultados/vps-2026-12-03.jsonl

cd ../api-pens-ia
./deploy.sh --probar                         # 26/26
./deploy.sh --estado
```

En Windows, todo desde **Git Bash** (no PowerShell): `ipconfig`/`netsh` son las
sondas y el venv vive en `.venv/Scripts/python.exe`.

## Despliegue real (servidor `ssh acuare`)

El sitio y la API viven en `https://script.daferprieto.com` (nginx + certificado
wildcard de `daferprieto.com`; servicio systemd `pens-ia-api` en 127.0.0.1:8080).
Los scripts de operación están en `~/bin/` del servidor, no en el repo, porque
dependen de rutas y certificados de esa máquina:

| Script | Quién | Qué hace |
|---|---|---|
| `deploy-script-daferprieto.sh` | root | vhost, directorios y servicio; llama a publicar |
| `publicar-script-daferprieto.sh` | fer | empaqueta la carpeta del medidor, publica en `/descargas/` |
| `informe-script-daferprieto.sh` | fer | regenera `https://script.daferprieto.com/informe/` desde el almacén |
| `instalar-script.daferprieto.sh` | — | el instalador que sirve la web (descarga solo esa carpeta) |

Rutas públicas: `/` (instrucciones), `/descargas/`, `/informe/`, `/v1/saludo`,
`/v1/resumen`, `/v1/mediciones`, `/v1/capacidad`.

## Estado de verificación

- Autoprueba del medidor: 31/31 · Autoprueba de la API: 26/26.
- Evidencia versionada: `script-mediciones-pens-ia/resultados/vps-2026-12-03.jsonl`
  (1 045 muestras, copia cruda de la API).

## Pendientes conocidos

- **Sonda de red en Windows**: `src/red.py:46` decodifica la salida de
  `ipconfig`/`netsh` como UTF-8 y Windows la emite en la página OEM, así que el
  SSID no se captura (`ssid: null`) y `--ssid-esperado` no puede usarse todavía.
- **Atribución**: sin `--servidor-local` el veredicto es `no_concluyente`
  (`sin_medicion_local`). Requiere un equipo de referencia en la misma VLAN.
- **Laboratorios 308 y 313**: caen en las mismas dos subredes que 309-310 y
  311-312; falta confirmar qué IP usa cada aula si deben separarse.
