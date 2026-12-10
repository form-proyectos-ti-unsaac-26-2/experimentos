# experimentos — medición de conectividad, EPIIS UNSAAC

Evidencia reproducible para el proyecto **«Mejora en la conectividad de red, EPIIS
UNSAAC»** (IF483BIN). Este repositorio no reescribe el informe: produce mediciones
fechadas y las analiza con reglas fijadas **antes** de medir. Su valor está en que
puede **contradecir** lo que el informe declara.

Dos proyectos autocontenidos:

| Carpeta | Qué es | Punto de entrada |
| --- | --- | --- |
| `api-pens-ia/` | API recolectora que se despliega en el VPS | `./deploy.sh` |
| `script-mediciones-pens-ia/` | El experimento de medición | `./medir.sh` |

Documentación operativa: `api-pens-ia/README.md` y
`script-mediciones-pens-ia/README.md`. Este archivo explica **por qué** el
experimento está diseñado así. Las reglas de operación para quien toque el código
están en `AGENTS.md`.

---

## 0. Cómo usar este repositorio

Dos mitades y una regla: **la evidencia es el dato crudo; el análisis se calcula
desde él**. Ningún cambio de código reescribe lo ya medido.

| Ruta | Qué hay |
| --- | --- |
| `api-pens-ia/` | API recolectora (biblioteca estándar) y su `deploy.sh` para el VPS |
| `script-mediciones-pens-ia/` | El medidor, sus configuraciones y su análisis |
| `…/config/diseno.json` | Protocolo y reglas de atribución, fijados antes de medir |
| `…/config/redes.json` | Subred → segmento: `192.168.0.*` = 309-310, `192.168.100.*` = 311-312 |
| `…/resultados/vps-*.jsonl` | **Evidencia cruda** del VPS, versionada tal como la entrega la API |
| `AGENTS.md` | Invariantes, mapa completo, cómo verificar, pendientes |

### Uso normal

```bash
cd script-mediciones-pens-ia
./medir.sh --autoprueba                              # 31/31 sin tocar la red
./medir.sh --clientes 6                              # medir: el resto se deriva
./medir.sh --traer resultados/vps-2026-12-03.jsonl   # refrescar la copia del almacén
./medir.sh --analizar resultados/vps-2026-12-03.jsonl
```

En la medición solo importan dos flags: `--clientes N` (transferencias simultáneas
de esa PC) y, si hay un equipo de referencia en la misma VLAN,
`--servidor-local http://<ip>:8080`. Lo demás se calcula:

- **laboratorio** ← subred del equipo según `config/redes.json`; si la subred no
  está en el mapa, el script se detiene en vez de adivinar;
- **equipo** ← `segmento-<último octeto de la IPv4>`, único aunque las imágenes del
  laboratorio estén clonadas con el mismo hostname;
- **condición** ← hora (punta 09:00–11:00 y 16:00–18:00) y `--clientes`;
- **run** ← `segmento-franja-fecha`, idéntico en todos los equipos de la sesión.

### Despliegue vivo

`https://script.daferprieto.com` sirve las instrucciones, el paquete descargable
(`/descargas/`), el informe regenerable (`/informe/`) y la API (`/v1/*`). Los
scripts de operación están en `~/bin/` del servidor `ssh acuare` (ver `AGENTS.md`).

### Qué está medido hoy

`resultados/vps-2026-12-03.jsonl`: 1 045 muestras, 4 corridas, dos segmentos
(309-310 y 311-312). Todos los grupos dan `no_concluyente` por `sin_medicion_local`:
sin equipo de referencia no hay tramo local y por tanto no hay atribución.

---

## 1. Qué se intenta demostrar (y qué se puede falsar)

El informe declara, en estado D/H, que en el pabellón hay lentitud, cortes y falta
de acceso, y atribuye la lentitud a la red inalámbrica de cuatro laboratorios
(`informe/src/main/sections/4.alternativas.tex:7`) y la falta de IP automática a
fallas de DHCP en ocho laboratorios. La solución elegida (Alternativa B) compra
Access Points y switches para los cuatro laboratorios lentos.

De ahí sale la hipótesis operativa que este experimento pone a prueba:

> **H1.** La degradación que sufren los estudiantes se origina en el tramo que el
> proyecto interviene (WLAN, switch de acceso, cableado, DHCP del laboratorio).

H1 es falsable porque el proyecto **excluye** el enlace troncal y la salida a
Internet (`5.alcance.tex:33`). Si el cuello está más allá del switch de acceso,
comprar AP no lo resuelve: hay que escalar a TI central (R-02, `7.costos.tex:52`).
El propio equipo ya lo escribió como condición en
`informe/data-adicional/1-requisitos.md:169-171`:

> «Si la prueba interna cumple y la de Internet no, el problema está en el enlace
> de la UNSAAC (R-02) y RF-02 no falla.»

Este experimento produce exactamente ese par de pruebas, con el mismo instrumento,
y lo deja registrado de forma que la conclusión no dependa de la interpretación de
quien la lea.

### Cómo se separa un tramo del otro

Tres caminos medidos con el mismo cliente HTTP y la misma transferencia:

| Tramo | Destino | Qué representa |
| --- | --- | --- |
| `local` | puerta de enlace del equipo + servidor de referencia dentro de la misma VLAN | lo que el proyecto interviene: AP, switch de acceso, cableado, DHCP |
| `campus` | `200.48.82.6`, el destino que pide la guía 02 del curso | red institucional, fuera del alcance |
| `salida` | VPS del proyecto + los servicios que el curso exige | enlace de salida a Internet, fuera del alcance |

Como el cliente y el tamaño de transferencia son idénticos contra el servidor de
referencia y contra el VPS, la diferencia entre ambos **es** la diferencia entre la
red local y el resto del camino. Esa comparación pareada es la que permite atribuir.

### Los cuatro resultados posibles

El análisis (`src/analisis.py`) aplica un árbol de decisión pre-registrado en
`config/diseno.json` y solo puede emitir estos veredictos:

| Veredicto | Cuándo | Qué implica para H1 |
| --- | --- | --- |
| `salida_limitada` | primer salto sano y la salida entrega ≤ 20 % de lo que entrega el tramo local | **H1 falsada en esa condición**: el cuello está fuera del alcance; los AP no lo arreglan |
| `local_degradado_en_primer_salto` | latencia > 5 ms o pérdida > 1 % al primer salto | H1 apoyada: la degradación empieza en el tramo del proyecto |
| `local_degradado_por_concurrencia` | el caudal agregado local cae a menos de la mitad al pasar de 1 a N clientes | H1 apoyada por otra vía: la WLAN/switch no sostiene la concurrencia |
| `local_con_capacidad_baja` | caudal local muy por debajo de la tasa de enlace que reporta el sistema operativo | H1 apoyada |
| `mixto` | razón entre 20 % y 50 % | no atribuible con una sola corrida: repetir en otra franja |
| `sin_degradacion_detectada` | ni primer salto ni salida degradados | el problema declarado **no se reproduce** en esa condición y hora |
| `no_concluyente` | falta la medición local o la de salida | sin ambos tramos no se atribuye nada |

El orden de las reglas y sus valores están en `config/diseno.json`; cambiarlos
después de ver los datos invalida la prueba, por eso se versionan con el código.

### Además: contraste de las cifras declaradas

El informe apoya su diagnóstico en dos capturas del anexo: 0,14 Mbps por Wi-Fi y
8,63 Mbps por cable (`8.anexos.tex:5-7`). El análisis contrasta esas cifras con lo
medido y las marca como **reproducidas** o **superadas**, con una tolerancia de
1,5× declarada de antemano, y siempre con el límite explícito: son pruebas de
speedtest.net en Windows, sin fecha, hora ni laboratorio, y la de Wi-Fi muestra un
operador móvil —no consta que sea la red institucional
(`data-adicional/1-requisitos.md:141`).

---

## 2. Decisiones tomadas y por qué

### 2.1 Stack: Python de biblioteca estándar + Bash, sin dependencias

- **Qué**: dos scripts de entrada (`deploy.sh`, `medir.sh`) que crean su propio
  `.venv` y llaman a módulos Python que solo usan la biblioteca estándar.
  Almacenamiento en JSONL append-only, una línea por medición.
- **Por qué**:
  - El material del curso exige que el experimento se despliegue y se repita
    («prueba o demostración», «prueba de carga o de conectividad»,
    `material/slides/2026-10-15_presentacion_viabilidad_ti_15oct2026.md:139`). Un
    despliegue con cero dependencias se puede repetir en cualquier equipo del
    laboratorio sin permisos de administrador y sin acceso a PyPI.
  - La API queda expuesta sin autenticación (regla del curso): menos superficie y
    menos versiones instaladas es más auditable que un framework.
  - El análisis debe poder correr **sin red** sobre los JSONL ya recogidos, para que
    la evidencia se pueda revisar meses después sin depender de servicios.
- **Alternativas descartadas**:
  - *Página web que mida desde el navegador*: mide el navegador y no el equipo; no
    puede leer `ipconfig`/`netsh`, ni la tasa de enlace, ni el estado de DHCP, y no
    puede sostener 24 clientes concurrentes reales. Sería un instrumento ciego
    justo en las variables que el informe pone en duda (DHCP, enlace, IP manual).
  - *speedtest.net u otro medidor de terceros como instrumento principal*: es una
    caja negra, usa varios flujos y servidores que no controlamos, y no permite
    comparar el tramo local con la salida porque no existe un extremo local. Es
    justamente el instrumento de las Figuras 1 y 2 del informe, cuya debilidad este
    experimento documenta.
  - *iperf3*: excelente para el tramo local, pero exige instalar un binario en cada
    equipo y no sirve para medir transacciones reales del curso. Se reemplaza por un
    servidor de referencia HTTP mínimo que habla el mismo contrato que la API, de
    modo que el cliente sea idéntico en los dos caminos.

### 2.2 Sistema operativo objetivo: Windows primero, Linux soportado

- **Evidencia leída**:
  - La guía 02 del curso enseña el diagnóstico de red con `ipconfig` y `ping` en una
    consola de Windows (`material/pensamiento-ia-labos/md/grupo-a/unidad-1/guia-02.md`,
    sección «Aplicación de la guía» y Figura 02: «Consola de Windows»).
  - Las dos evidencias del informe son capturas de `speedtest.net` en Windows
    (`informe/img/figura1-conexion-inalambrica.png` y
    `figura2-conexion-cableada.png`).
  - El perfil de usuarios declara equipos de laboratorio con Google Classroom, Colab
    y Drive (`informe/src/main/sections/5.alcance.tex:14`): escritorios de aula.
- **Decisión**: Windows es el objetivo primario porque es el entorno real del
  laboratorio y de las evidencias existentes. `medir.sh` corre en **Git Bash**
  (viene con Git for Windows) y las sondas usan herramientas nativas
  (`ipconfig`, `netsh wlan show interfaces`, `ping -n`). Linux se soporta con `ip`,
  `iw` y `ping -c` porque es el SO del VPS y el de los equipos de apoyo; no se
  agrega macOS más allá de un camino degradado que registra `no_soportado`.
- **Por qué no solo Linux**: obligaría a arrancar los equipos del laboratorio con
  otro SO o con un live USB. Eso cambia el objeto de estudio —la red institucional
  tal como se usa— y agrega fricción de despliegue. La fidelidad al entorno real
  manda sobre la comodidad del que programa.
- **Cómo se sostiene la fidelidad sin depender del SO**: todo lo específico del
  sistema está en un solo módulo (`src/red.py`) y cada dato queda con su método de
  obtención; si una sonda falla, se registra `None` con el motivo, nunca un valor
  supuesto.

### 2.3 Diseño de la medición

**Qué se mide.** Cuatro familias, ninguna genérica:

1. **Latencia y pérdida ICMP** al primer salto, a la red de la UNSAAC y al VPS. Los
   destinos salen del material: `ping 200.48.82.6` es literalmente una actividad de
   la guía 02.
2. **Caudal** de bajada y subida con el mismo cliente HTTP contra el servidor de
   referencia del laboratorio y contra el VPS.
3. **Transacciones reales del curso**: abrir Classroom, Colab y Drive
   (`5.alcance.tex:14`), consultar el Portal Nacional de Datos Abiertos y descargar
   su búsqueda (`guia-07`), el portal de la UNSAAC (`guia-02`), ChatGPT y Copilot
   (`guia-03`), Google Académico, Scopus, IEEE Xplore y Redalyc (`guia-05`),
   Plagiarism Checker X (`guia-06`, grupo D). Cada una mide DNS, TCP, TLS, primer
   byte, tiempo total y caudal, y cada entrada de
   `script-mediciones-pens-ia/config/transacciones.json` cita la guía o la línea del
   informe que la exige.
4. **Estado de DHCP y del enlace**: si el equipo recibió configuración automática,
   si quedó en 169.254.x.x, qué servidor DHCP, qué concesión, tipo de enlace, SSID,
   señal y tasa negociada. Con `--dhcp-renovar` (intrusivo, apagado por defecto) se
   mide el tiempo real hasta obtener una IPv4 válida, que es lo que RF-01 pide.

**Cómo se controla.** Cuatro casillas más observación real, con repeticiones:

| Run | Condición | Clientes | Para qué |
| --- | --- | --- | --- |
| R0 | `linea_base` (hora valle) | 1 | referencia sin concurrencia ni hora punta |
| R1 | `punta_1` (hora punta) | 1 | control de hora: aísla el efecto de la hora del de la concurrencia |
| R2 | `punta_concurrente` | N del inventario | condición declarada como problemática |
| R3 | `valle_concurrente` | N | control de concurrencia: misma carga sin hora punta |
| R4 | `uso_real` | 1 | observación durante una clase real, sin carga sintética |

- **Repeticiones**: 5 por run por defecto; **cada cifra se reporta como mediana con
  p10 y p90**, nunca como dato único ni como promedio solo.
- **N**: N sale del inventario de equipos de la Fase 1; el aforo declarado de 24
  alumnos se usa solo como techo (`data-adicional/1-requisitos.md`, ficha 5). Por eso
  las condiciones concurrentes **exigen** `--clientes` explícito: no se puede medir
  «concurrencia» sin declarar cuántos.
- **Control de coherencia**: la hora real se registra junto a la condición declarada.
  Si alguien pide «punta» a las 21:00, la muestra queda con la franja real y un
  aviso; el análisis no la cuenta como hora punta silenciosamente.
- **Un servidor de referencia nunca en el mismo equipo**: si `--servidor-local`
  apunta a `127.0.0.1`, el script se detiene: medir el tramo local contra sí mismo no
  mide la red (el tráfico no sale de la interfaz). Solo la autoprueba lo permite con
  `--permitir-localhost`.

---

## 3. Qué **no** mide este experimento

Declararlo es parte del rigor:

- **Cobertura Wi-Fi por ambiente.** Mide desde equipos ubicados en un punto concreto.
  Para hablar de «aulas sin señal» hay que recorrer los ambientes y correr el script
  en cada uno con `--ambiente`; el análisis solo afirma lo de los puntos medidos.
- **Sesiones autenticadas.** Classroom, Drive, Colab, Scopus e IEEE se miden sin
  sesión: se obtiene DNS, TCP, TLS, primer byte y el inicio del cuerpo, no el recurso
  privado. Cada transacción lo declara en su campo `limite`.
- **Cortes y su duración.** Requiere observación continua; aquí son muestras
  puntuales. Un episodio de corte que ocurra entre dos corridas no se registra.
- **El lado servidor de DHCP** (concesiones, agotamiento del rango). Se mide el
  efecto observable en el equipo, no la configuración del servidor.
- **Disponibilidad** como porcentaje en el tiempo. Con muestras puntuales no se
  calcula un uptime.
- **Datos móviles.** Prohibidos como fuente: la lentitud en datos personales no
  demuestra nada sobre la red institucional (`2.problema.tex:17`).

---

## 4. Reglas de operación

1. **Solo red institucional.** Nada de datos móviles ni de compartir conexión. Cada
   muestra registra IP, puerta de enlace, tipo de enlace, SSID, señal y tasa
   negociada, así que una muestra tomada en otra red se detecta y se descarta.
   `--ssid-esperado <nombre>` convierte la regla en guarda activa: si el equipo no
   está en esa red Wi-Fi, la corrida se detiene con código 2.
2. **El experimento no interviene la red.** No cambia VLAN, ni DHCP, ni ACL. La
   única acción intrusiva es `--dhcp-renovar`, que corta la red del equipo unos
   segundos y exige autorización de quien administra el laboratorio.
3. **Los servicios externos se declaran.** Medir contra Google, Microsoft, Elsevier o
   el portal estatal es una elección informada: son las herramientas que el curso
   exige, y cada entrada del catálogo lo dice.
4. **Nada se sobrescribe.** Cada corrida escribe su propio archivo
   `resultados/<run>.jsonl`; el JSONL se abre en modo append y cada muestra lleva su
   `id_medicion`. El envío al VPS se registra aparte en `<run>-envios.jsonl`.
5. **Si el VPS no responde, no se pierde nada**: los datos quedan en local y se
   reenvían con `./medir.sh --reenviar`. El servidor deduplica por `id_medicion`, así
   que reenviar no infla el conteo.

---

## 5. Orden de ejecución recomendado

```bash
# 1. En el VPS (una sola vez)
git clone <repo> && cd experimentos/api-pens-ia
cp .env.example .env && $EDITOR .env       # API_HOST=127.0.0.1, puerto y carpeta de datos
sudo ./deploy.sh                           # unidad systemd + verificación de salud
./deploy.sh --probar                       # 26/26 en el propio VPS

# 2. En cada PC del laboratorio (Windows: Git Bash, no PowerShell)
git clone <repo>  # o el instalador de la web, que trae solo el medidor
cd experimentos/script-mediciones-pens-ia
cp .env.example .env && $EDITOR .env       # RESULTS_ENDPOINT=https://<dominio>/v1/mediciones
./medir.sh --autoprueba                     # 31/31, sin medir la red
./medir.sh --plan                           # protocolo pre-registrado y comandos

# 3. Equipo de referencia del tramo local (misma VLAN, se deja corriendo)
./medir.sh --servidor-local --puerto 8080

# 4. En las PCs que miden — la misma línea en todas
./medir.sh --clientes 6 --servidor-local http://<ip-del-referencia>:8080

# 5. Análisis, desde el dato crudo
./medir.sh --traer resultados/vps-<fecha>.jsonl
./medir.sh --analizar resultados/vps-<fecha>.jsonl
```

El paso 4 imprime al final cuántas muestras llegaron al VPS y cuántas quedaron
pendientes; si algo no subió, `./medir.sh --reenviar resultados/<run>.jsonl`.

## 6. Supuestos pendientes de confirmar

Nada de esto se asume resuelto; cada punto tiene dueño en la Fase 1 del proyecto:

1. **N por laboratorio.** Cuántos equipos cableados y dispositivos inalámbricos hay
   realmente. El aforo de 24 alumnos es un techo, no un inventario.
2. **Qué laboratorios son los críticos.** El informe identifica 309-312 para
   lentitud y «8 laboratorios» para DHCP, con conteos que no cuadran
   (`5.alcance.tex:7` frente a `:23`). El experimento mide los que se le indiquen.
3. **Si el portal de datos abiertos y los servicios del curso son alcanzables desde
   el pabellón.** La lista de transacciones se validó por HTTP, no desde la red del
   laboratorio. Si un servicio está bloqueado, la muestra lo mostrará como fallo de
   transporte: eso también es evidencia, no un error del script.
4. **Si ICMP está filtrado** hacia `200.48.82.6` o hacia el VPS. Si lo está, la
   pérdida al 100 % no significa caída: el script lo advierte en el campo `nota` y el
   experimento complementa con latencia TCP.
5. **Ventanas horarias reales.** Las 09:00-11:00 y 16:00-18:00 son declaradas por el
   equipo, no medidas (`5.alcance.tex:13`). Si el horario real difiere, se ajusta
   `config/diseno.json` **antes** de la corrida.
6. **Autorización para la renovación DHCP** y para ejecutar pruebas durante clase.
7. **Dominio y certificado del VPS.** La API no tiene autenticación: la protección del
   canal depende de HTTPS y del dominio.

---

## 7. Estado

- Autopruebas al día: `./deploy.sh --probar` 26/26 y `./medir.sh --autoprueba` 31/31.
- Desplegado y en uso: `https://script.daferprieto.com` (API recolectora, paquete
  descargable e informe regenerable).
- Evidencia versionada: `script-mediciones-pens-ia/resultados/vps-2026-12-03.jsonl`
  (1 045 muestras crudas); el análisis se reproduce desde el repo, sin red.
- Veredictos actuales: `no_concluyente` en todos los grupos, por
  `sin_medicion_local` — falta la medición del tramo local con equipo de referencia.
- Pendiente conocido: la sonda de red en Windows no captura el SSID
  (`src/red.py:46` decodifica como UTF-8 una salida que Windows emite en la página
  OEM), así que `--ssid-esperado` todavía no puede usarse como guarda.
