# Validación diferencial y sanitizadores

El punto de entrada local compila y comprueba los ejecutables de la copia
actual. En Windows con MSVC se usa `./check.ps1`. En Linux se usa
`make check-d0`. Ambos descubren el perfil diferencial rápido y comprueban
que no falten los ejecutables de prueba requeridos.

```sh
python -m pip install ".[dev,gmp]"
python -m ruff check .
python -B UTests/test_pid_differential.py --mode long --require-native
```

`gmpy2` es opcional para el motor Python. La compilación habitual de
Windows usa los encabezados y bibliotecas GMP de su rueda. Linux enlaza
con los paquetes nativos GMP y SQLite. El códec Python también se puede
importar desde `pid_system`. El mínimo declarado es Python 3.10.

## AddressSanitizer en Windows

Instala las herramientas C++ x64 de Visual Studio 2022 con el componente
AddressSanitizer. Desde la raíz del checkout se puede comprobar la suite
completa con ambos perfiles:

```powershell
.\check.ps1
.\check.ps1 -Sanitize
```

El perfil corregido predeterminado usa `build/*.exe`. Con `-Sanitize`, MSVC compila el
motor, el códec, la consola y los demás ejecutables de prueba con
`/fsanitize=address` en `build/msvc-asan/`. El script copia la DLL de ASan
del compilador junto a los binarios. El runner comprueba esos ejecutables
antes de descubrir las pruebas y aplica la misma lista cerrada de omisiones.
Cada ejecución guarda los diagnósticos en su propio subdirectorio
`diagnostics-*`. La comprobación falla si ASan informa de un error, incluso
cuando un test captura la salida del subproceso. El motor enlaza con las
bibliotecas GMP y SQLite sin instrumentar. Para usar WinSQLite, pasa
`-SqliteProfile normal`, que añade `sqlite-normal` al directorio del perfil.

`./build.ps1 -D0 -Sanitize` compila solo el motor en
`build/msvc-asan/d0.exe`. ASan y PGO requieren perfiles separados. Se
puede seleccionar Clang para diagnosticar con
`./check.ps1 -Compiler clang -Sanitize`, que escribe en `build/clang-asan/`.
Clang 19.1.5 reprodujo un fallo al lanzar y capturar excepciones de C++
bajo ASan en este host. Para esa versión, usa MSVC para validar esas rutas.
[Referencia de ASan de Microsoft](https://learn.microsoft.com/en-us/cpp/sanitizers/asan-building?view=msvc-170)

## Banco diferencial

Las semillas fijas cubren 103 casos en el perfil rápido y 1.399 en el largo,
incluidas repeticiones de un PID. Los dos perfiles contrastan estado, fecha
de STOP y estado en el instante de STOP para cada variable, con flujos L0,
llamadas, hermanos y anidamiento. El códec nativo se contrasta con los
árboles y la traducción entre límites planos y numeración canónica. Los
casos dirigidos incluyen horizontes cercanos a 2^96, entradas de hasta 4.097
bits y raíces SQLite de hasta 535 bits.

El oráculo observa cada pasada completa y verifica exactamente un ciclo
cuando reaparece el estado entero. Un horizonte literal finito puede
descartar un `NEVER` si encuentra un cero posterior en el tramo comprobado.
Cuando no aparece un cero ni un ciclo, ese tramo solo verifica la ausencia
de cero hasta su límite. Los casos de gran horizonte usan resultados
analíticos. La prueba SQLite guarda con un motor, reabre y amplía con el
otro, y comprueba al volver que se reutilizan sucesores aprendidos.

## Protocolo nativo y compilador

El [banco de protocolo](../UTests/test_d0_protocol.py) intercala órdenes válidas y
mal formadas en sesiones de `d0 --batch`. Comprueba el encuadre JSON, que
una orden rechazada deja utilizable la sesión, los estados y STOP mediante
el oráculo literal y la reapertura selectiva de SQLite entre los dos
motores. La suite descubre el perfil rápido, de 48 raíces y 1.299 órdenes
no vacías en el corpus mixto. El perfil largo prueba 540 raíces y 14.583
órdenes, además de la reapertura. Para repetirlo con los binarios normales:

```sh
python -B UTests/test_d0_protocol.py --mode long --require-native
```

En Windows, apunta `D0_CPP_EXE` a `build/msvc-asan/d0.exe` para ejecutar
ese perfil directamente con ASan. Para el banco diferencial de estados
con este perfil, apunta también `PID_C_EXE` a `build/msvc-asan/pid.exe`.

Las [pruebas del compilador](../UTests/test_compiler.py) pasan por el mismo runner.
Cubren el texto, la compilación de expresiones, las importaciones de
scripts y la evaluación con Python y GMP. El banco del optimizador
compara las expresiones antes y después de optimizar con un intérprete
literal y comprueba que el PID optimizado sea menor o igual al original.

```sh
python -B UTests/test_compiler_differential.py --mode long --require-native
```

## Recuperación de la consola y compilación incremental

La [prueba de recuperación nativa](../UTests/test_native_recovery.py) fuerza un
fallo real de asignación bajo un Job de Windows de 96 MiB. Confirma una
potencia, pide otra que excede el límite y consulta de nuevo el primer
resultado. La sesión mantiene el identificador y la matriz confirmada.
La consulta recuperada registra un acierto y cero recálculos. Hay casos
dirigidos para una respuesta parcial, para un fallo posterior al COMMIT
SQLite y para conservar la instantánea de un lector WAL. Las
[pruebas Python](../UTests/test_python_worker.py) ejercitan la misma frontera de
confirmación y el reinicio con y sin un archivo de base de datos. En un
ensayo manual, el intérprete Python con una sola hebra OpenBLAS también
recuperó su sesión tras agotar el Job de 96 MiB.

```sh
python -B -m unittest -v UTests.test_native_recovery UTests.test_python_worker
python -B benchmark_console_session.py --engine gmp --sizes 32 128 --warm 512
python -B benchmark_console_session.py --engine python --sizes 32 128 --warm 512
```

En este Windows x64, el build completo con MSVC tardó 89 s en frío y
1,82 s con los objetos residentes (0 compilaciones y 0 enlaces). Cambiar
un `.inc` transitivo conservando su fecha recompiló 1 objeto y reenlazó
5 ejecutables. La pasada siguiente volvió a 0 y 0.

En el lote de consola con 128 PID y SQLite, una entrada caliente GMP pasó
de 7,6 a 46,5 µs por el transporte y la confirmación del supervisor. El
cronómetro interno midió 1,2 µs de mediana. En Python con `gmpy2` el mismo
lote pasó de 17,8 a 103,0 µs por entrada. La fase caliente escribió cero
bytes nuevos en ambos. En una muestra de PID 7, el supervisor Python
ocupó 18,8 MiB y su trabajador 33,9 MiB de memoria residente. La consola
anterior con un solo proceso ocupó 33,3 MiB. En el protocolo técnico, el
mismo acierto de potencia tardó 30–32 µs de mediana sin supervisor y
59–61 µs con supervisor, incluyendo el transporte hasta el cliente. La
memoria residente fue 4,2 MiB sin supervisor y 4,4 MiB más 5,3 MiB con
los dos procesos. Recuperar ese acierto en la primera petición tras la
caída tardó 18–21 ms, incluido el proceso nuevo.
En tres rondas de 128 PID y dos escritores WAL/FULL con el lector fijado,
el p99 acumulado de guardado fue 10,16 ms en Python y 9,60 ms en GMP.
Los cuatro modos del banco verificaron la reapertura y los estados.

### Consultas calientes y reinicio compacto

Se compararon dos pasadas del mismo lote en Windows x64, con 128 PID
residentes, 2.048 entradas calientes y SQLite. Los tiempos son de pared
por entrada e incluyen la salida. Ambos motores escribieron cero bytes
nuevos durante la fase caliente.

| Motor | Antes | Después |
| --- | ---: | ---: |
| Python con `gmpy2` | 104,8 µs | 26,3–27,0 µs |
| C++ con GMP | 45,7–46,8 µs | 13,7–13,8 µs |

En la consola Python, una consulta individual con la salida descartada
pasó de 67–68 a 58 µs de mediana. La llamada individual al adaptador
Python del compilador se mantuvo en torno a 56–57 µs. Los bloques sólo
agrupan entradas disponibles de antemano.

- Con una imagen sintética SQLite de 48 MiB, el pico de RSS del supervisor
  Python pasó de 217 a 169 MiB y el RSS del trabajador después de restaurar
  bajó de 129 a 82 MiB. La memoria privada comprometida del trabajador
  pasó de 508 a 26 MiB en el lote pequeño al usar una sola hebra BLAS.
- En GMP, 8.192 análisis dejaron 2,65–2,70 MiB de memoria exclusiva en
  el supervisor antes del cambio y 1,63 MiB después. Con 4.096 PID
  aprendidos, la primera respuesta tras una caída pasó de 197–211 a
  unos 64 ms y reutilizó la potencia guardada sin recalcularla.
- Con dos escritores WAL y un lector fijado, el p99 de guardado en tres
  rondas de 128 PID fue 6,88 ms en Python y 7,98 ms en GMP. Los cuatro
  modos probaron estados y reapertura cruzada.
- Bajo un Job de 96 MiB se provocó un fallo real en una fila intermedia
  de cada adaptador. Ambos conservaron el prefijo confirmado y
  calcularon el sufijo. El protocolo GMP devolvió además el STOP exacto a
  `T = 2^96` con el mismo identificador de análisis.

La suite de Windows con SQLite 3.54.1 completó 1.230 pruebas y omitió
las dos que requieren un pseudoterminal POSIX. También pasaron los bancos
largos de protocolo, estados y compilador, y la batería de recuperación
dirigida con MSVC AddressSanitizer.

### Consultas individuales desde el compilador en Windows

Se midió `Program.evaluate` con el análisis y la caché calientes. Cada
pasada verificó 8.000 estados por PID contra el motor Python directo.
La tabla recoge la media de las dos medianas de cada versión en orden
antes, después, después, antes. Los tiempos están en microsegundos.

| Motor | PID | Pipe anterior | Pipe optimizado |
| --- | ---: | ---: | ---: |
| Python | 7 | 57,9 | 52,0 |
| Python | 1450269 | 59,6 | 53,4 |
| Python | 151 | 65,5 | 59,7 |
| GMP | 7 | 79,7 | 73,5 |
| GMP | 1450269 | 81,0 | 73,7 |
| GMP | 151 | 80,6 | 74,7 |

El compilador Python usa una trama compacta para el PID y hasta ocho
operandos que caben en palabras de 64 bits. Una respuesta con aprendizaje
pendiente, un error o un resultado ancho usa el formato anterior y se
envía tras una sola evaluación. El supervisor GMP amortiza la lectura
de cabeceras y respuestas cortas con un búfer de 512 bytes. El lector
JSON del adaptador conserva la conversión exacta de enteros grandes.

Se compararon después los pipes optimizados con un mapeo anónimo de
8 KiB y dos eventos de Windows. Cada celda muestra p50 / p95 / p99 en
microsegundos. El banco Python usó `Program.evaluate` y el de GMP midió
`GmpEvaluator.apply` cambiando únicamente el enlace interno al trabajador.

| Motor | PID | Pipe optimizado | Memoria compartida |
| --- | ---: | ---: | ---: |
| Python | 7 | 52,0 / 66,0 / 75,3 | 53,7 / 68,9 / 82,0 |
| Python | 1450269 | 53,2 / 67,1 / 76,5 | 55,0 / 70,2 / 82,9 |
| Python | 151 | 59,8 / 76,4 / 85,1 | 61,0 / 76,9 / 87,5 |
| GMP | 7 | 70,4 / 83,6 / 118,3 | 64,4 / 76,8 / 107,6 |
| GMP | 151 | 71,9 / 87,0 / 109,1 | 65,6 / 76,3 / 107,0 |

Ambos pilotos probaron el retorno a pipes para mensajes grandes, las
respuestas parciales y la recuperación tras un OOM real bajo un Job de
96 MiB. Las pruebas del protocolo GMP también verificaron STOP con
`T = 2^96` y la reapertura cruzada de SQLite. Los dos motores siguen
usando pipes. El criterio para activar el mapeo era mejorar p50 al
menos un 15 % sin degradar p95 ni p99. Una repetición del banco de
Python con afinidad de CPU también dejó el mapeo por detrás del pipe,
entre 2,6 y 3,0 µs en p50.

La suite final de Windows con SQLite 3.54.1 ejecutó 1.240 pruebas,
con 1.238 correctas y dos omitidas por requerir un pseudoterminal POSIX.
También pasaron los bancos largos de estados, protocolo y compilador.

### Protocolo binario del compilador GMP

En Windows x64 con SQLite 3.54.1 se compararon texto y datos binarios
con el mismo ejecutable GMP, el mismo adaptador Python y afinidad de CPU.
El control envió comandos de texto y recibió JSON en las nuevas tramas.
Se alternaron los modos, con 20.000 consultas individuales calientes
por modo y caso pequeño (10.000 con operandos de 4.096 bits).
Cada resultado se comprobó contra Python directo. Los tiempos de
`Program.evaluate` son p50 / p95 / p99 en microsegundos.

| Entrada | Texto en tramas | Datos binarios |
| --- | ---: | ---: |
| Transferencia, PID 7 | 78,7 / 81,2 / 84,8 | 60,7 / 62,5 / 64,5 |
| L0 con condiciones, PID 1450269 | 79,3 / 81,5 / 85,6 | 61,1 / 62,5 / 64,5 |
| Llamada a un hijo, PID 151 | 80,2 / 82,7 / 85,8 | 61,9 / 63,6 / 65,5 |
| Transferencia, operandos de 63 bits | 80,1 / 82,0 / 84,8 | 61,1 / 62,9 / 64,6 |
| Transferencia, operandos de 4.096 bits | 149,2 / 158,0 / 168,8 | 80,9 / 85,3 / 90,7 |

En el banco con el adaptador y el ejecutable anteriores, una transferencia
con operandos de 24.000 bits pasó de 1.479,4 / 1.788,4 / 1.903,3 a
86,3 / 111,6 / 120,6 µs. También se comprobaron vectores de nueve variables
y bloques de 2 a 32 consultas usando sus operaciones de texto. En el
lote de 32, el tiempo por entrada pasó de 20,0 / 22,1 / 30,6 a
11,9 / 13,7 / 22,3 µs.

El trabajador conserva el aprendizaje confirmado tras un OOM real con
un límite de 96 MiB. El supervisor conserva los identificadores y el
trabajador repuesto no recalcula sucesores. STOP conserva la fecha
exacta, incluso si es posterior a un horizonte de `2^96`. La reapertura
de SQLite funcionó en ambos sentidos. Una respuesta truncada cierra la
sesión sin volver a ejecutar la consulta.

La suite final de Windows con SQLite 3.54.1 dio 1.247 pruebas correctas
y dos omitidas por requerir un pseudoterminal POSIX. Pasaron también
los bancos largos de estados, protocolo y compilador.

### Lotes binarios del compilador GMP

El cliente negocia `compilerbatch 1` al formar el primer lote. La capacidad
se negocia dentro de `compilerwire 1` y los ejecutables anteriores usan el
lote de texto. Una trama binaria comparte identificador y anchura entre sus
filas. Admite hasta 32 filas y un cuerpo de hasta 1 MiB. Cada fila recibe su
estado de palabras de 64 bits, su estado de magnitudes arbitrarias o su error.

El supervisor confirma la caché por fila. Al perder una respuesta del
trabajador, emite el error en su posición y retoma el sufijo identificado.
El cliente conserva el prefijo recibido. Si el propio transporte al
supervisor queda sin confirmar, devuelve un error por cada fila pendiente
de esa trama. Los lotes posteriores pueden abrir otro supervisor.

```sh
python -B -m unittest -v UTests.test_compiler_batch_client UTests.test_compiler_batch_native UTests.test_hot_worker_batch
```

## CI

El [workflow](../.github/workflows/validate.yml) ejecuta MSVC normal y con SQLite
corregida en Windows Server 2022 con Python 3.11, y MSVC ASan con Python 3.14.
El perfil corregido compila el amalgamado SQLite 3.54.1 de `Codepp/` y
comprueba el mismo `sqlite_source_id()` en Python y GMP. Windows
normal y Linux comprueban Ruff. Ubuntu 24.04 usa Clang, Python 3.10, ASan y UBSan.
Linux aplica las opciones de instrumentación al compilar y enlazar el
motor y los drivers. La etapa final recoge los informes de los subprocesos
y falla si aparece uno. Las pruebas de errores, rollback y PTY se ejecutan
a través del mismo punto de entrada. Otro trabajo en Ubuntu ejecuta el
perfil `corrected` con SQLite 3.54.1 y exige las pruebas WAL FULL. El lanzamiento
manual permite activar los perfiles largos de estados, protocolo y optimización
del compilador en Linux.

Para reproducir el trabajo Linux en una copia limpia, instala Clang, LLVM,
GMP, SQLite y Python 3 con las dependencias de [Comprobar](../README.md#comprobar).
Puedes seleccionar otro intérprete desde el entorno con `PYTHON`.

```sh
PYTHON=${PYTHON:-python3}
"$PYTHON" --version
mkdir -p build
export PID_TEST_SANITIZED=1
export ASAN_OPTIONS="detect_leaks=1:halt_on_error=1:log_path=$PWD/build/sanitizer"
export UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1:log_path=$PWD/build/sanitizer"
sanitizers="-fsanitize=address,undefined -fno-sanitize-recover=all"
make -j2 check-d0 CC=clang CXX=clang++ PYTHON="$PYTHON" \
    CFLAGS="-std=c99 -O1 -gline-tables-only -fno-omit-frame-pointer $sanitizers" \
    CXXFLAGS="-std=c++17 -O1 -gline-tables-only -fno-omit-frame-pointer $sanitizers" \
    LDFLAGS="$sanitizers"
```

Conviene revisar `build/sanitizer.*` después de la ejecución. Son informes
de diagnóstico, incluidos los de procesos cuya salida captura la suite.

## Comprobaciones ejecutadas

- La integración de las tres ramas pasó la suite Windows con SQLite
  3.54.1. Se descubrieron 1.192 pruebas y pasaron las 11 autopruebas nativas.
  Las 1.188 aprobadas incluyeron estados, STOP exacto hasta 2^96,
  y reapertura SQLite en ambos sentidos tras rechazar una petición.
  Dos omisiones correspondieron al terminal POSIX. Las otras dos,
  por la ubicación de los oráculos Final y Virtual, pasaron aparte.
- Los tres perfiles largos verificaron conjuntamente numeración, estados,
  STOP y reapertura cruzada. El banco del compilador cotejó 5.192
  expresiones y 10.384 estados por motor. El mismo código pasó un lote
  con Python 3.13 y MSVC ASan de 73 aprobadas y dos omisiones históricas.
- Los tres perfiles largos pasaron también con los ejecutables MSVC ASan
  en Python 3.11 con la SQLite normal. La rueda de la integración, instalada
  fuera del checkout, pasó las 59 pruebas de compilador y presupuesto con
  NumPy 1.26.4 y gmpy2 2.2.1.
- Las 38 pruebas dirigidas con MSVC ASan y SQLite 3.54.1 incluyeron la
  reapertura y el nuevo guardado de coeficientes fuera del presupuesto,
  y la consulta de máscaras con un límite de un bit.
- En una comparación local contra `d58b937` con el mismo MSVC, GMP y
  SQLite, la mediana de 15 lotes de Fibonacci T31 pasó de 116 a 132,5 ns
  en caliente y la de PID 7 T1 de 86,9 a 90 ns. Sin presupuesto fueron
  112,6 y 93,6 ns respectivamente. La cocción de PID 1771 pasó de
  2,72 a 2,77 µs y el pico de memoria residente de Fibonacci fue
  aproximadamente 4,56 MB en los tres perfiles.
- En la primera pasada completa de `./check.ps1 -Sanitize` pasaron las 11
  autopruebas y 1.163 de las 1.173 pruebas Python. Hubo ocho omisiones
  previstas y tres errores de tiempo en subcasos de dos métodos, todos
  en `--session-profile` con el límite normal de 15 s. No hubo informes
  de ASan. El banco Flat completo comprobó 7.360 consultas. En la
  repetición dirigida, las dos sesiones de admisión tardaron 23,52 y
  23,53 s, y las lecturas de snapshot tardaron 25,93 y 22,96 s. Se
  conserva el plazo normal de 15/30 s y se amplía a 90/180 s para los
  dos helpers en perfiles instrumentados. Con esa política y las mismas
  aserciones, ambos métodos pasaron en 163,50 s con ASan y en 5,59 s con
  MSVC normal. No se repitió la suite completa en esta rama tras el ajuste.
- En la revisión integrada `e164fc6`, los perfiles largos de protocolo
  pasaron con MSVC normal y con ASan, y el diferencial de estados pasó
  sus seis pruebas con el binario normal. Ambas rutas usaron SQLite
  3.54.1. Las siete pruebas del presupuesto de petición también pasaron
  con ASan, incluida la reapertura SQLite tras un rechazo. Una primera
  prueba en la copia profunda, mientras se construían los binarios
  integrados, vio un cierre de proceso en la reapertura. Después de la
  compilación pasaron 32 reaperturas consecutivas y el cierre no volvió
  a aparecer. Su causa queda sin confirmar. El banco registra la salida
  de error y el código del subproceso si falla.
- En Windows 10, `./check.ps1` compiló los 23 ejecutables con MSVC,
  completó las 11 autopruebas nativas y descubrió 1.173 pruebas Python.
  Pasaron 1.165 y se aplicaron las ocho omisiones previstas con Python
  3.11.8 y la SQLite del perfil normal. El runner Python tardó 277,31 s.
- El lote dirigido de protocolo y SQLite con MSVC ASan y la misma SQLite
  3.54.1 en Python 3.11 y GMP pasó 28 pruebas en 2,25 s. Incluyó reapertura
  cruzada, durabilidad de checkpoints WAL FULL y cierre con un lector
  reteniendo el WAL. La orden `./check.ps1 -Sanitize -SqliteProfile corrected`
  con las tres rutas de SQLite ejecuta además el resto de la suite.
- El banco de protocolo de `38805f5` pasó sus dos pruebas en cada perfil
  con MSVC sin instrumentación (0,30 s en rápido y 1,67 s en largo) y con
  MSVC ASan (0,62 s y 3,30 s). El rápido rechazó 192 de 1.299 órdenes
  y el largo rechazó 2.160 de 14.583. En ambos casos se comprobó por
  separado la reapertura selectiva SQLite entre Python y GMP.
- El snapshot `9491a70` se probó en Windows con CPython 3.13.0,
  NumPy 2.5.2, SQLite 3.45.3 y el códec y el motor de MSVC ASan.
  Pasaron 69 de 71 pruebas de compilador, códec y diferencial en 11,15 s.
  Las dos omitidas requerían fuentes históricas. Los avisos de obsolescencia
  se trataron como errores también en los subprocesos del compilador. Con
  la misma configuración, `d58b937` fallaba en 20 subpruebas de importación.
- Windows 10, Python 3.11.8, WinSQLite del sistema y MSVC 19.38.33145.
  Se compilaron ambos ejecutables desde el worktree y el banco diferencial
  pasó sus seis tests en modo rápido y largo. Pasaron estados, STOP, códec
  y reapertura Python ↔ GMP con reutilización de sucesores.
- El programa mínimo de lanzar y capturar diez excepciones reprodujo el
  fallo de Clang 19.1.5 con ASan, incluso sin pipes ni GMP. El mismo
  programa pasó con MSVC ASan. Con ese MSVC se recompiló el motor y
  pasaron las doce pruebas de errores antes omitidas, además de las 95
  pruebas dirigidas de motor y las 14 de códec y diferencial con ambos
  ejecutables instrumentados. Los recuentos de esos lotes se solapan.
  El snapshot `8f53f2e` con las correcciones de protocolo se compiló
  aparte con el mismo ASan. Pasaron las doce pruebas de errores y la
  regresión nueva de respuesta JSON íntegra en una sesión que continúa.
- La instalación de la rueda fuera del checkout pasó con NumPy 1.26.4 y
  gmpy2 2.2.1, y también sin gmpy2. El lote NumPy sin GMP tuvo 161
  pruebas aprobadas y dos omisiones nativas. Ruff 0.15.16 y 0.15.22
  pasaron. Los módulos de runtime se analizaron con gramática Python 3.10.
- Este host carece de un ejecutor Linux y de un remoto configurado. Los
  trabajos de GitHub Actions, la ejecución local de Linux y las pruebas de
  runtime con Python 3.10 y 3.14 quedan pendientes.
