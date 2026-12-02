# api-pens-ia — API recolectora de mediciones

Servicio mínimo que recibe las mediciones del experimento de conectividad de la
EPIIS y las guarda en un JSONL append-only. Corre en el VPS del equipo.

Sin dependencias de terceros (biblioteca estándar de Python 3.8+), sin token ni
autenticación, según las reglas del curso (`../README.md`).

## Despliegue en el VPS

```bash
git clone git@github.com:form-proyectos-ti-unsaac-26-2/experimentos.git
cd experimentos/api-pens-ia

cp .env.example .env
$EDITOR .env            # API_PUERTO, API_HOST y API_DATOS

sudo ./deploy.sh        # crea .venv, instala el servicio systemd y verifica salud
```

`sudo ./deploy.sh` hace, en este orden y de forma idempotente:

1. crea `.venv` si no existe (sin instalar nada global);
2. instala dependencias solo si `requirements.txt` las declara y cambiaron (hoy no
   hay ninguna);
3. escribe `/etc/systemd/system/pens-ia-api.service`, habilita y reinicia;
4. espera a que `GET /v1/saludo` responda y avisa si no lo hace.

Sin root, el mismo script arranca la API en primer plano (útil para probar en un
equipo de escritorio). Nunca escribe fuera de `.venv/` y de la carpeta de datos,
salvo la unidad de systemd cuando se ejecuta como root.

### Otros usos del mismo script

```bash
./deploy.sh --probar       # autoprueba completa de la API en local (26 comprobaciones)
./deploy.sh --estado       # estado del servicio, salud y tamaño del almacén
./deploy.sh --detener      # detiene el servicio
./deploy.sh --primer-plano # arranca en consola aunque se ejecute como root
./deploy.sh --ayuda
```

### Pasos que el script no puede hacer por ti

1. **Abrir el puerto** en el cortafuegos del VPS (por ejemplo
   `ufw allow 8080/tcp`).
2. **Poner HTTPS delante.** La API no tiene autenticación: sin TLS el canal viaja en
   claro. Con Caddy es una línea:
   ```
   api.midominio.pe {
       reverse_proxy 127.0.0.1:8080
   }
   ```
   y en ese caso conviene `API_HOST=127.0.0.1` para que la API no escuche afuera.
3. **Anotar la URL** que se usará en el medidor:
   `RESULTS_ENDPOINT=https://api.midominio.pe/v1/mediciones`.

## Rutas

| Método y ruta | Qué hace |
| --- | --- |
| `GET /v1/saludo` | versión, hora UTC y lista de rutas (sirve de health check) |
| `GET /v1/salud` | alias de lo anterior para monitores |
| `POST /v1/mediciones` | recibe una medición o `{"mediciones": [...]}`; anexa al JSONL |
| `GET /v1/mediciones` | devuelve JSONL; filtros `run`, `laboratorio`, `desde`, `hasta` y `formato=json` |
| `GET /v1/resumen` | conteos por run, laboratorio, condición y tipo de prueba |
| `GET /v1/capacidad?bytes=N` | N bytes pseudoaleatorios: prueba de bajada de la salida |
| `POST /v1/capacidad` | consume el cuerpo y confirma los bytes recibidos: prueba de subida |

`/v1/capacidad` existe para que el medidor pueda comparar el tramo local contra la
salida **con el mismo instrumento**: el servidor de referencia del laboratorio
implementa el mismo contrato.

### Comportamiento de la ingesta

- Cada medición válida se anexa con `_recibido_utc` del servidor: la evidencia no se
  reescribe nunca.
- Una medición con `id_medicion` ya almacenado **no se vuelve a escribir** y se
  informa como `duplicada`. Así un reenvío no infla el conteo.
- Lo inválido se rechaza con el motivo: `207` si el lote venía parcialmente bien,
  `400` si el JSON no se puede leer, `413` si excede el máximo.
- Límites: 8 MiB por lote de mediciones, 64 MiB por transferencia de capacidad.

Ejemplo:

```bash
curl -s https://api.midominio.pe/v1/saludo
curl -s https://api.midominio.pe/v1/resumen | python3 -m json.tool
curl -s "https://api.midominio.pe/v1/mediciones?run=309-punta-2026-12-02" > run.jsonl
```

## Dónde quedan los datos

```
<API_DATOS>/mediciones.jsonl    # una línea JSON por medición, solo se agrega
```

Respáldalo con `rsync`/`scp` después de cada jornada. No hay base de datos a
propósito: un archivo de texto se puede revisar, citar y archivar sin herramientas.

## Autoprueba

```bash
./deploy.sh --probar
```

Levanta un servidor real en `127.0.0.1:18080` con datos temporales y verifica:
salud, ingesta válida, lote mixto con rechazo auditado, JSON corrupto, append sin
sobrescritura, resumen, reenvío sin duplicar, capacidad de bajada con tamaño exacto,
capacidad de subida y 404. No toca el almacén de producción ni la red del
laboratorio.

## Problemas frecuentes

| Síntoma | Causa probable | Qué hacer |
| --- | --- | --- |
| `deploy.sh` no encuentra Python | VPS sin Python 3.8+ | instalar `python3` y `python3-venv` del sistema |
| El servicio arranca y muere | puerto ocupado o carpeta de datos sin permiso | `journalctl -u pens-ia-api -n 50` |
| `--probar` falla en el puerto 18080 | otro proceso lo ocupa | `API_PUERTO_PRUEBA=18081 ./deploy.sh --probar` |
| El medidor dice «no se pudo enviar el lote» | URL, DNS o cortafuegos | probar `curl <RESULTS_ENDPOINT>` desde el laboratorio |
