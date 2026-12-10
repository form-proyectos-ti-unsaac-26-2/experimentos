# script-mediciones-pens-ia — el experimento de medición

Mide la red del pabellón de la EPIIS separando **tramo local** de **salida a
Internet**, para que el resultado pueda contradecir el diagnóstico del informe. El
diseño y su justificación están en `../README.md`; aquí está la operación.

Un solo punto de entrada: `./medir.sh`.

## Instalación

No hay instalación: el script crea su `.venv` la primera vez. Requiere Python 3.8+.

- **Windows (entorno real del laboratorio)**: Git para Windows y ejecutar desde
  **Git Bash**. Las sondas usan `ipconfig`, `netsh` y `ping -n`, que ya están en el
  sistema. No hace falta instalar nada global ni tener permisos de administrador.
- **Linux**: `ip`, `ping` y, si está, `iw` para datos del Wi-Fi.

Cada muestra registra la identidad de la red desde la que se midió (IP, puerta de
enlace, tipo de enlace, SSID, señal y tasa negociada), así una muestra tomada en una
red personal o con datos móviles se reconoce y se descarta. Con `--ssid-esperado` la
guarda es activa: si el equipo no está en la red institucional, no se mide.

Configuración (una sola vez por equipo):

```bash
cp .env.example .env
$EDITOR .env        # RESULTS_ENDPOINT=https://<tu-dominio>/v1/mediciones
```

De `RESULTS_ENDPOINT` se deriva también el extremo de la prueba de capacidad
(mismo host, `/v1/capacidad`). Si el VPS no responde, los resultados se guardan
igual en `resultados/` y se reenvían después.

## Antes de ir al laboratorio

```bash
./medir.sh --autoprueba     # 31 comprobaciones, sin tocar la red del laboratorio
./medir.sh --plan           # imprime el protocolo pre-registrado y los comandos
```

`--autoprueba` levanta un servidor de referencia en `127.0.0.1`, mide contra él,
verifica el esquema de las muestras, comprueba que sin salida el veredicto es
`no_concluyente`, simula la caída del VPS y —con datos sintéticos— comprueba que el
motor **puede falsar** el diagnóstico declarado. No mide la red del laboratorio ni
Internet.

## Rol opcional: servidor de referencia del laboratorio

Sin un extremo local no hay forma de separar el tramo local de la salida. Un equipo
del laboratorio cumple ese rol:

```bash
./medir.sh --servidor-local --puerto 8080
```

Deja ese equipo conectado a la misma red (misma VLAN, mismos AP y switch) que se va
a medir, y anota su IP: el script la imprime al arrancar. No almacena mediciones;
solo entrega y recibe bytes para que el otro extremo mida.

> El script **rechaza** un servidor de referencia en `127.0.0.1`: medir el tramo local
> contra la propia máquina no mide la red. Solo la autoprueba lo permite.

## Medir en 1 máquina

```bash
./medir.sh --clientes 6                             # sin referencia local: solo salida
./medir.sh --clientes 6 --servidor-local http://192.168.10.20:8080   # con tramo local
```

`--clientes` son las transferencias simultáneas de esa máquina: con `--clientes 6` el
script lanza 6 transferencias a la vez contra el VPS (y contra el servidor de
referencia si se pasa), y mide latencia al primer salto **mientras** ocurren.

Laboratorio, equipo, condición y nombre de la corrida **no se escriben**: se derivan
de la subred (`config/redes.json`), de la IPv4, de la hora y de `--clientes` (ver
«Identidad de la muestra» más abajo).

## Medir en N máquinas

La misma línea en todos los equipos del mismo segmento; el script la ordena solo:

```bash
# en las N máquinas, idéntico
./medir.sh --clientes 6 --servidor-local http://192.168.10.20:8080
```

Cada equipo se identifica por su IPv4 (`segmento-<último octeto>`), la condición y el
`--run` se derivan iguales en todas, y la concurrencia del grupo se cuenta de los
datos al analizar (pares `equipo, índice de cliente`), no de una declaración. Si una
máquina no llega, el informe muestra la observada, no la que se pretendía.

Para separar dos intentos de la misma franja el mismo día, pasar `--run` explícito.

## Identidad de la muestra: qué se deriva

| Campo | De dónde sale |
| --- | --- |
| `laboratorio` | subred del equipo según `config/redes.json`; `192.168.0.*` = 309-310, `192.168.100.*` = 311-312. Si la subred no está en el mapa, la corrida se detiene |
| `etiqueta_equipo` | `segmento-<último octeto de la IPv4>`; único aunque las imágenes del laboratorio compartan hostname |
| `condicion` | hora (punta 09:00–11:00 y 16:00–18:00) y `--clientes`: `punta_1`, `linea_base`, `punta_concurrente` o `valle_concurrente` |
| `franja_horaria` | la hora, contra las ventanas de `config/diseno.json` |
| `run` | `segmento-franja-fecha`, igual en todos los equipos de la sesión |
| `segmento_red` | el segmento físico; `laboratorio_declarado` guarda lo que se haya pasado a mano |

`--condicion` y `--laboratorio` siguen existiendo solo para forzar algo distinto (una
clase real, por ejemplo, con `--condicion uso_real`), y un laboratorio declarado que
no coincide con la subred produce un aviso.

## Condiciones (derivadas; no se improvisan)

| Condición | Cuándo | Clientes |
| --- | --- | --- |
| `linea_base` | hora valle | 1 |
| `punta_1` | 09:00-11:00 o 16:00-18:00 | 1 |
| `punta_concurrente` | hora punta | 2 o más |
| `valle_concurrente` | hora valle | 2 o más |
| `uso_real` | durante una clase | se declara a mano |
| `autoprueba` | solo local, sin salida | 1-2 |

La hora real se registra junto a la condición; si alguien declara punta fuera de la
ventana, la muestra queda marcada con la franja real y aparece un aviso.

## Opciones útiles

```
--repeticiones N           repeticiones por corrida (por defecto 5)
--clientes N               transferencias simultáneas de este equipo
--servidor-local URL       servidor de referencia del tramo local (habilita la atribución)
--servidor-salida URL      extremo de capacidad de la salida (por defecto del .env)
--laboratorio N            fuerza el laboratorio (por defecto: subred del equipo)
--etiqueta-equipo TEXTO    fuerza la etiqueta (por defecto: segmento-último octeto)
--condicion NOMBRE         fuerza la condición (por defecto: hora + --clientes)
--run NOMBRE               fuerza la corrida (por defecto: segmento-franja-fecha)
--clientes-totales M       solo como intención; la cifra que manda es la observada
--catalogo nucleo|completo transacciones del núcleo o todas las de las guías
--solo id1,id2             filtra transacciones por id
--sin-salida               no medir nada fuera de la red local
--sin-envio                no enviar al VPS (solo guardar en local)
--pocas-muestras           corrida corta: 1 repetición y topes pequeños
--dhcp-renovar             intrusivo: release/renew y mide el tiempo hasta obtener IP
                           (en Windows requiere consola como administrador)
--ssid-esperado NOMBRE     exige estar en esa red Wi-Fi; si no, la corrida se detiene
--tls-inseguro             no verificar certificados (solo con inspección TLS institucional)
--permitir-localhost       solo para autopruebas
--paquetes N               paquetes ICMP por objetivo (20 por defecto)
--tope-bytes N             tope por transacción
--tiempo-espera S          espera por prueba, en segundos
```

Códigos de salida: `0` correcto, `1` fallo durante la medición (lo medido se
conserva), `2` argumentos o diseño inválidos, `130` interrumpido por el usuario.

## Leer los resultados

Cada muestra es una línea JSON con fecha y hora UTC y local, zona horaria,
laboratorio, ambiente, condición, franja real, run, repetición, fase, equipo, SO,
clientes concurrentes, estado de red del equipo, tipo de prueba, tramo y resultado.
Nada se sobrescribe: cada corrida escribe `resultados/<run>.jsonl`.

La evidencia del VPS se versiona en el repositorio: `resultados/vps-<fecha>.jsonl`
es la copia cruda de lo que llegó al almacén, tal como lo entrega la API, sin
correcciones ni interpretación. El análisis corre sobre ese archivo, así que
cualquiera puede recontar los datos sin depender de que el VPS esté arriba:

```bash
./medir.sh --traer resultados/vps-2026-12-03.jsonl      # refresca la copia
./medir.sh --analizar resultados/vps-2026-12-03.jsonl   # informe desde el crudo
```

```bash
./medir.sh --analizar resultados/309-punta-2026-12-02.jsonl
```

El informe tiene siete secciones: control de la corrida, tramo local contra salida
(medianas), detalle con p10-p90 y agregados, transacciones reales del curso, estado
de DHCP y enlace por equipo, **atribución con el veredicto por grupo**, y el
contraste de las cifras declaradas en el informe del proyecto.

Para los resultados que están en el VPS:

```bash
./medir.sh --traer resultados/vps.jsonl --run 309-punta-2026-12-02
./medir.sh --analizar resultados/vps.jsonl
```

Si una corrida se hizo sin red, se reenvía después:

```bash
./medir.sh --reenviar resultados/309-punta-2026-12-02.jsonl
```

El servidor deduplica por `id_medicion`, así que reenviar lo ya enviado no infla el
conteo.

### Cómo se lee el veredicto

| Veredicto | Lectura |
| --- | --- |
| `salida_limitada` | el tramo local rinde y la salida no: el cuello está fuera del alcance del proyecto |
| `local_degradado_en_primer_salto` | primer salto con latencia o pérdida: la degradación empieza en AP/switch/cableado |
| `local_degradado_por_concurrencia` | el caudal local cae a menos de la mitad al pasar de 1 a N clientes |
| `local_con_capacidad_baja` | el tramo local entrega mucho menos que la tasa de enlace negociada |
| `mixto` | la diferencia no alcanza para atribuir: repetir en otra franja |
| `sin_degradacion_detectada` | el problema declarado no se reproduce en esa condición y hora |
| `no_concluyente` | falta la medición de uno de los dos tramos |

Un veredicto vale **para la condición, la hora y el laboratorio medidos**. No se
extrapola a otros ambientes ni a otras horas.

## Límites declarados

- Las transacciones se miden **sin sesión**: dan DNS, TCP, TLS, primer byte y
  caudal, no el recurso autenticado. Cada entrada del catálogo lo dice en `limite`.
- ICMP puede estar filtrado en un destino. Un 100 % de pérdida entonces no significa
  caída: la muestra lo anota y se complementa con latencia TCP.
- No se miden cortes: son muestras puntuales. Un corte entre dos corridas no aparece.
- No se mide la cobertura de ambientes donde no se corrió el script.
- El caudal del tramo local solo es válido si el servidor de referencia está en
  **otro** equipo de la misma red.
- Si el sistema no puede leer el SSID (por ejemplo, Linux sin `iw`), la guarda
  `--ssid-esperado` no puede confirmar la red y detiene la corrida: es preferible
  detenerse a medir en la red equivocada.

## Estructura

```
medir.sh                    punto de entrada único
src/medir.py                orquestación, CLI y envío al VPS
src/comun.py                tiempo, estadística, JSONL, .env
src/red.py                  sondas del SO: ping, DNS, ipconfig/ip, netsh/iw, DHCP
src/pruebas.py              transacciones HTTP por fases, capacidad, latencia TCP
src/analisis.py             informe, veredictos, traer y reenviar
src/servidor_referencia.py  rol servidor de referencia del tramo local
config/diseno.json          protocolo y reglas de atribución pre-registradas
config/redes.json           subred -> segmento (identifica el laboratorio sin preguntar)
config/transacciones.json   catálogo de transacciones reales con su fuente
tests/autoprueba.py         autoprueba local del flujo completo
resultados/vps-*.jsonl      evidencia cruda del VPS (sí se versiona)
```

`config/diseno.json` es el contrato del experimento: si se cambian sus umbrales
después de ver los datos, la prueba deja de ser una prueba. Cualquier cambio se hace
antes de la corrida y queda registrado por el equipo.
