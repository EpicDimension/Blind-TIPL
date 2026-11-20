# Servicio PID en una máquina

El servidor atiende clientes concurrentes y ejecuta los scripts en puestos
locales. Está disponible en Linux y Windows. Para el motor GMP, compila
`make build/d0` en Linux o `./build.ps1 -D0` en Windows. Si omites `--gmp`,
el servicio usa el motor Python.

## Arranque

Configura `PID_SERVICE_TOKEN` en el entorno del servidor y de cada cliente.
Para varios proyectos, usa `--tokens` en el servidor con un archivo privado
JSON que asocie nombres de proyecto a tokens distintos. Cada cliente usa el
token de su proyecto en su entorno.

Para uso local, el servicio escucha de forma predeterminada en
`127.0.0.1:8080`. Este ejemplo indica el ejecutable de Windows. En Linux usa
`build/d0`.

```text
python -m pid_service serve --db build/jobs.sqlite --gmp build/d0.exe --slots 4 --cache-dir build/engine-cache
```

## Clientes por HTTPS

Selecciona la interfaz IPv4 del servidor. `--port` admite valores de 0 a
65.535. El valor 0 deja que el sistema elija el puerto. Configura un
certificado cuyo nombre cubra la dirección que usarán los clientes. El
certificado y la clave se cargan desde archivos PEM.

La negociación TLS y la lectura de la línea de petición y sus cabeceras
comparten un plazo total de 5 segundos por conexión. Un envío autenticado
dispone de otros 10 segundos para entregar el cuerpo completo.

```text
python -m pid_service serve --db build/jobs.sqlite --gmp build/d0.exe --slots 4 --cache-dir build/engine-cache --host 0.0.0.0 --port 8443 --tls-cert cert.pem --tls-key key.pem
```

Desde un cliente en la red, usa el nombre del certificado y el token del
proyecto. Para una CA privada configura su confianza en el cliente o
indica el certificado de la CA mediante `SSL_CERT_FILE`.

```text
python -m pid_service run programa.xd --include lib/auxiliar.xd --url https://pid.ejemplo:8443
```

`run` devuelve la salida y el código de retorno del script. Usa `submit`
para obtener de inmediato un ID, y `job`, `result` o `cancel` para seguirlo.
Si la respuesta llega incompleta o pierdes la conexión después del envío,
el resultado del envío queda pendiente de confirmar. Repite el mismo paquete con la misma clave
`--key` para recuperar su ID. Los errores del compilador nombran los
archivos según su ruta en el paquete. `/healthz` sirve para comprobar la
disponibilidad y la versión de la API.

`GET /v1/jobs/<id>/result` acepta `wait_ms` entre 0 y 1.000. `run` usa la
espera para reducir el sondeo. Cuando el puesto local confirma el resultado,
el servidor lo entrega directamente a los clientes que ya están esperando.
Para un trabajo recién admitido por ese servidor, la espera concede hasta
50 ms al aviso local antes de hacer la primera consulta SQLite. El servidor
usa esta espera breve para una sola petición a la vez.
Si vence la espera, consulta de nuevo la cola durable y puede devolver un
resultado que haya confirmado otro proceso.

`GET /v1/jobs/<id>/result-page` usa la misma espera e identidad de proyecto.
Acepta `stdout_offset` y `stderr_offset` desde cero, o `null` para omitir un
canal. `limit` limita los caracteres por canal. Los resultados terminales
incluyen los tramos y sus dos cursores. La CLI sigue usando `/result` para
recibir la salida completa.

## MCP por stdio

Instala el extra opcional en el Python 3.11 o posterior que usará el cliente MCP.

```text
python -m pip install ".[mcp]"
python -m pid_service mcp --url https://pid.ejemplo:8443
```

Configura el cliente MCP para lanzar ese comando por `stdio`. Pasa
`PID_SERVICE_TOKEN` al proceso mediante el entorno. Con una CA privada,
indica también `SSL_CERT_FILE`. El adaptador envía cada trabajo al servicio
PID de esa URL y usa su cola, puestos y caché compartidos.

| Herramienta | Uso |
| --- | --- |
| `pid_submit` | Envía `entry`, `files` y, opcionalmente, `optimize` y `key`. `files` asocia cada ruta relativa al texto de su archivo `.xd`. Devuelve el ID del trabajo. |
| `pid_status` | Consulta el estado por `job_id`. |
| `pid_result` | Consulta por `job_id` con una espera de hasta 1.000 ms. Devuelve el estado mientras queda trabajo y, al terminar, el código de retorno y las salidas. |
| `pid_cancel` | Solicita la cancelación por `job_id`. |

Conserva el ID para seguir consultando el trabajo desde otra conexión del
mismo proyecto. Si se pierde la respuesta al envío, el mismo paquete y la
misma `key` recuperan el ID. Cerrar el cliente MCP deja el trabajo en la cola.
Las salidas se entregan como texto. Para leer más, envía
`stdout_next_offset` y `stderr_next_offset` como `stdout_offset` y
`stderr_offset` respectivamente. Pasa `null` para omitir una salida cuyo
cursor llegó al final. El parámetro `limit` admite de 1 a 8.192 caracteres
por salida y vale 4.096 por defecto. Cada llamada MCP recibe solo la página
pedida al servicio. Si el servicio aún usa una versión anterior, actualízalo
para habilitar `pid_result`. Un fallo del script aparece en el resultado del
trabajo, con su código de retorno y el motivo si el servicio lo proporciona.

## Datos durables y caché

La cola SQLite y las cachés SQLite del motor usan archivos separados.
El servicio mantiene una conexión de escritura para la cola y reúne las
operaciones pendientes en orden de llegada. Conserva `synchronous=FULL` y
confirma el trabajo o publica el resultado después del commit. Las colas
nuevas usan el journal de rollback de SQLite.
Los lectores SQLite ociosos se cierran tras 10 segundos. Al usar el almacén
desde Python, el contexto de lectores y SQLiteStore.close() permiten liberar
sus conexiones y terminar las escrituras pendientes.

Los resultados grandes pueden incluir un índice auxiliar de posiciones en el
mismo archivo de la cola. El índice acelera las lecturas por página y el JSON
original sigue disponible para la CLI y las versiones anteriores. El primer
acceso paginado a un resultado histórico grande puede construir ese índice.
Para servidores que ya usen MariaDB, `--mariadb-config` selecciona esa cola
opcional con un JSON privado de parámetros de conexión. El extra de
instalación `.[mariadb]` proporciona el conector de Python. Una lectura
MariaDB de un resultado histórico devuelve la página aunque la escritura
de su índice auxiliar agote el plazo de bloqueo o encuentre un deadlock.
Una lectura posterior puede volver a intentar guardar el índice.

`--cache-dir` conserva los checkpoints GMP por puesto y proyecto. Mantén
el mismo `--worker-id` al reiniciar si lo cambiaste del valor predeterminado.
`--checkpoint-every` controla la frecuencia de guardado y `--max-jobs`
cuándo se recicla un puesto. El motor nativo guarda solo el aprendizaje nuevo
tras el primer checkpoint. Cada puesto GMP con persistencia se retira después
de 60 segundos ociosos si confirma su checkpoint y lo recupera al volver a
ocuparse. Ajusta el plazo con `--idle-seconds`.

Entre puestos libres, el servicio prefiere el que ya conoce la estructura del
script dentro del mismo proyecto. Un puesto disponible puede aceptar trabajo
cuando los que conocen el script están ocupados. El orden de admisión de la
cola sigue siendo el orden de llegada.

```text
python -m pid_service backup --db build/jobs.sqlite build/jobs-backup.sqlite
python -m pid_service cache --catalog build/catalog publish ruta/al/engine.sqlite
```

Para comprobar una restauración, abre la copia de la cola en otro servicio
local con los mismos identificadores de proyecto y consulta un resultado
confirmado. El catálogo identifica cada instantánea del motor por SHA-256.
Para iniciar un puesto frío desde una instantánea, combina `--cache-dir`
con `--cache-catalog` y `--cache-seeds`. El archivo de semillas es un JSON
que asocia el proyecto con su digest. Un puesto con un checkpoint propio
lo reutiliza. Las copias de una cola o caché activa permiten a SQLite
recuperar el journal de rollback cuando el origen admite escritura.
El archivo de origen y sus auxiliares SQLite deben ser archivos regulares.

El puesto permite recuperar el journal caliente de su checkpoint bajo el
lock de propiedad. Si SQLite confirma corrupción o que el archivo privado
carece de la tabla d0_meta, el servicio guarda el archivo y sus auxiliares
en una carpeta hermana `*.sqlite.corrupt-*`. El puesto intenta arrancar
de nuevo con la semilla configurada o con una caché vacía. Si el worker GMP
identifica un registro inválido durante la carga de un checkpoint cuyo
formato y tablas reconoce el servicio, el puesto conserva esa copia en la
misma clase de carpeta y arranca en frío. La semilla original puede contener
el mismo registro. El siguiente checkpoint guarda el aprendizaje nuevo.
Si el worker GMP
sale al cargar un checkpoint, el puesto puede arrancar en frío y conserva
ese archivo para un próximo arranque. Si faltaba el archivo principal,
los auxiliares huérfanos se conservan en cuarentena antes de materializar
la semilla. Los formatos futuros y los errores de permisos o bloqueo
conservan el checkpoint para poder abrirlo más adelante.

## Cierre y recuperación

Interrumpe el servidor con Ctrl+C para iniciar un drenaje. Los puestos dejan
de reclamar trabajo y disponen de `--drain-seconds` para terminar lo activo.
Durante ese mismo plazo, la puerta rechaza nuevas escrituras y deja responder
a las que ya se admitieron. Cada respuesta HTTP comparte un máximo de cinco
segundos de escritura entre cabeceras y cuerpo.
Tras una interrupción, el servidor reanudado abre la misma cola y reclama
los trabajos cuyos leases han vencido. Los resultados ya confirmados se
recuperan por su ID. Los fallos de asignación dentro de GMP conservan el
aprendizaje confirmado por el supervisor y la consulta posterior sigue
disponible. Si el worker pierde la respuesta a una consulta, el intento
termina con `worker_lost`. Un trabajo posterior abre una sesión nueva desde
el último checkpoint confirmado. Los puestos renuevan el lease durante el
reciclado y la reparación de la sesión. La cola comprueba el lease al
confirmar el resultado.
Una renovación de lease pendiente permite terminar el proceso del puesto por
cancelación o al vencer el plazo del trabajo. El puesto espera a que termine
esa operación de la cola antes de cerrar el intento. Configura los plazos de
conexión y E/S del conector en `--mariadb-config` cuando el servidor use MariaDB.

`--slot-memory-mb` limita la memoria de cada proceso del puesto. En Windows
se aplica mediante Job Objects y en Linux mediante `RLIMIT_AS`. Un puesto
GMP puede tener tres procesos con consumo simultáneo. Para acotar la memoria
total del servicio, configura una cuota agregada en el entorno de
despliegue.

Para registrar el puesto, el ID y el resultado de cada intento, arranca con
`python -m pid_service --verbose serve …`.

Para medir la latencia por tramo, fija `PID_SERVICE_TRACE` a un prefijo
de archivo en una carpeta local existente antes de iniciar el servicio.
El servicio y sus puestos escriben archivos `<prefijo>.<pid>.jsonl` con
tiempos monotónicos, IDs de trabajos y fases de SQLite, HTTPS, IPC y GMP.
Cada petición HTTPS tiene su propio ID en la traza y las lecturas SQLite
distinguen apertura, consulta y decodificación.
La traza está acotada y excluye el contenido de los scripts y los tokens.
