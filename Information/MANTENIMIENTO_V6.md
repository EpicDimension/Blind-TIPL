# Mantenimiento de Blind v6

20 de noviembre de 2026 · Rama local `codex/mantenimiento-v6` · Base `83fb0c0178eedf6a53bb3410671eb4b269830c94`

La corrección del transporte POSIX ya estaba en v6. La reutilización del aprendizaje entre Python y GMP supera una prueba más exigente. Con 16, 128 o 1.024 PID de fondo, guardar el mismo hecho visita dos objetos y un hecho en los dos motores. La primera selección de una raíz nueva tiene un pico de latencia al reabrir la conexión de SQLite entre lotes. Los cambios de comportamiento de esta revisión afectan al cierre del evaluador Python local y a la garantía que comunica el editor de matrices.

## 1. Cierre del transporte en Linux

En Linux, una llamada a `readline()` puede dejar la siguiente línea en el búfer del lector Python. Si al cerrar se usa `communicate()`, su lectura directa del descriptor puede perder esa línea y aceptar una respuesta extra del proceso. El cierre de v6 drena el mismo lector que procesó las respuestas, mantiene el plazo de espera y comprueba la salida y el código de terminación. [Implementación](../UTests/test_hierarchy_clocks.py)

Arranqué una VM Alpine x86-64 sin red, con kernel 6.12.115, CPython 3.12.16 y NumPy 2.2.4, a partir de los archivos del commit base. Al sustituir temporalmente el drenaje por `communicate()`, fallaron las dos regresiones previstas. El cierre independiente dejó pasar la salida tardía y el cierre registrado por `unittest` contabilizó cero fallos donde esperaba uno. Al restaurar el código de v6 pasaron las 13 pruebas del módulo, incluidas esas dos, sin omisiones. Ambas pasaron también en Windows. La comprobación Linux cubre el protocolo con procesos de prueba que emiten la salida tardía. Los perfiles completos de integración en Ubuntu con sanitizadores y SQLite corregida quedan pendientes. [Casos de prueba](../UTests/test_hierarchy_native_batch.py) · [Reproducción en Linux](REPRODUCCION_V6_T01_02.md#cierre-del-transporte)

## 2. Aprendizaje Python → GMP → Python

La prueba sigue un solo PID que rota tres valores y usa una cuarta posición como auxiliar. Con `(2, 3, 5)` el intérprete literal cierra un ciclo de tres vueltas. Esto permite exigir `NEVER` en las tres posiciones que permanecen positivas. Con `(2, 0, 5)` el hueco pasa por cada posición y produce fechas concretas de primera llegada a cero. En las dos entradas se comprueban el estado a las 17 vueltas, la fecha de cada STOP y el estado exacto al detenerse.

Python aprende la primera órbita y la guarda. GMP la recupera sin calcular sucesores, aprende la segunda órbita del mismo PID y guarda las dos. Al reabrir en Python, los resultados de ambas coinciden con el intérprete y el contador de sucesores permanece estable. Cada motor tuvo que calcular sucesores cuando encontró su entrada nueva. Dos controles negativos confirmaron la sensibilidad de la prueba. Recuperar únicamente la estructura obligó a rehacer cuatro sucesores. Reemplazar `NEVER` por `UP_TO` también hizo fallar la prueba aunque el estado a las 17 vueltas coincidiera. [Prueba diferencial](../UTests/test_pid_differential.py) · [Reproducción del perfil largo](REPRODUCCION_V6_T01_02.md#diferenciales-largos)

## 3. Coste de un hecho nuevo en una sesión creciente

Se ejecutaron las consolas de producción en Windows x64 con Python 3.11.8, GMP mediante MSVC y SQLite 3.54.1 en ambos motores. El PID objetivo fue `6384036600242818039392775720010839491`, de 12 variables. La primera entrada tiene doce unos. La entrada que añade conocimiento tiene un uno seguido de once ceros. Cada sesión carga también los PID de 1 a N, cada uno con entrada `1`.

Se cruzaron dos motores, tres tamaños y dos órdenes de carga. Hubo cinco rondas con orden alternado, 60 bases nuevas y 512 repeticiones calientes por base, 30.720 en total. Cada reapertura se hizo en otro proceso y pudo aprovechar la caché de archivos del sistema operativo. Las tablas dan medianas de las cinco rondas. La columna caliente resume la mediana interna de las 512 evaluaciones. [Datos íntegros de las 60 sesiones](sesion_mantenimiento_v6.jsonl) · [Banco de consola](../benchmark_console_session.py)

### Objetivo cargado primero

Este orden mantiene estable la numeración inicial de los objetos del objetivo. Se carga el fondo y después se miden las repeticiones y el hecho nuevo. Los tiempos de evaluación proceden del motor. El guardado es el tiempo de persistencia que comunica la consola al abandonar el PID e incluye el trabajo acumulado al seleccionarlo y evaluarlo.

| Motor | PID de fondo | Caliente (µs) | Evaluar hecho nuevo (µs) | Guardar hecho nuevo (ms) | Recuperar PID (ms) | Primera evaluación al reabrir (µs) |
|---|---:|---:|---:|---:|---:|---:|
| Python | 16 | 6,5 | 40,6 | 7,68 | 15,38 | 63,9 |
| Python | 128 | 6,5 | 41,3 | 8,07 | 14,65 | 65,3 |
| Python | 1.024 | 6,5 | 40,0 | 7,47 | 14,93 | 67,5 |
| GMP | 16 | 0,3 | 3,5 | 7,13 | 1,22 | 10,9 |
| GMP | 128 | 0,2 | 3,1 | 7,01 | 1,22 | 10,5 |
| GMP | 1.024 | 0,2 | 3,3 | 7,27 | 1,30 | 11,3 |

En las 30 sesiones de este orden el hecho nuevo escribió siete bytes lógicos. En una sonda independiente medí las visitas del diario en cada operación. En ambos motores y a los tres tamaños, la evaluación nueva visitó **dos objetos y un hecho**, sin guardado completo. Las repeticiones calientes y la repetición tras reabrir tuvieron cero visitas y cero bytes nuevos. El motor contabiliza el contenido lógico que guarda. El sistema de archivos, las páginas SQLite y el WAL tienen sus propios costes. [Contadores por operación](REPRODUCCION_V6_T01_02.md#coste-de-un-hecho-y-selección-sqlite)

### Fondo cargado primero

La opción nueva `--preload-first` permite medir la primera selección del objetivo cuando los demás programas ya residen en memoria. El tiempo de selección incluye buscarlo y prepararlo. El tiempo de guardado inicial acumula la persistencia de la selección y de su primera entrada.

| Motor | PID de fondo | Primera selección (ms) | Primera evaluación (ms) | Guardado inicial (ms) | Guardar hecho nuevo (ms) | Bytes lógicos nuevos |
|---|---:|---:|---:|---:|---:|---:|
| Python | 16 | 0,344 | 0,365 | 15,12 | 7,94 | 7 |
| Python | 128 | 1,244 | 0,307 | 15,74 | 7,82 | 8 |
| Python | 1.024 | 1,318 | 0,380 | 16,85 | 7,63 | 8 |
| GMP | 16 | 0,297 | 0,037 | 15,50 | 7,41 | 7 |
| GMP | 128 | 0,760 | 0,022 | 14,80 | 7,29 | 8 |
| GMP | 1.024 | 0,977 | 0,033 | 15,65 | 7,10 | 8 |

La comparación de las bases Python con 16 y 128 PID explica el byte adicional. En cada base apareció una sola fila en `d0_entries`, con la misma clave `0101` y la misma transición de máscara 1 a 3. El campo que referencia el ciclo pasó del identificador local 58 (`3a`, un byte) al 193 (`c1 01`, dos bytes). En las 60 sesiones, el checkpoint caliente y la repetición de la máscara tras reabrir escribieron cero bytes. [Filas y bytes lógicos](REPRODUCCION_V6_T01_02.md#coste-de-un-hecho-y-selección-sqlite)

La primera selección con el fondo cargado pasó de 0,344 a 1,318 ms en Python y de 0,297 a 0,977 ms en GMP. El límite de lote de las consolas cae cada 32 PID en modo ordinario y cada 64 con WAL. Con 16 PID la sonda encontró las conexiones de lectura y escritura abiertas. Con 128, la consola acababa de cerrarlas. Tras adquirir la conexión, la ruta Python ejecutó en ambos casos las mismas siete sentencias y 103 instrucciones de la máquina virtual de SQLite, con búsquedas por clave primaria. Los volúmenes elegidos también cambian el estado de la conexión. [Traza de selección](REPRODUCCION_V6_T01_02.md#coste-de-un-hecho-y-selección-sqlite)

Para comprobar el efecto del límite ejecuté otras 30 sesiones de consola, cinco por motor y tamaño, alternando el orden y usando ocho repeticiones calientes. En ambos motores la primera selección vuelve a su nivel anterior al pasar de 128 a 129 PID. [Datos de las 30 sesiones adicionales](seleccion_limite_lote_v6.jsonl)

| Motor | Con 127 PID (ms) | Con 128 PID (ms) | Con 129 PID (ms) |
|---|---:|---:|---:|
| Python | 0,360 | 1,290 | 0,333 |
| GMP | 0,268 | 0,829 | 0,277 |

Un control adicional aisló la conexión en Python. Cada comparación usó la misma base y dos sesiones con un único PID hidratado en RAM. En una se conservó la conexión abierta y en la otra se cerró antes de cronometrar la selección del objetivo. Hubo ocho parejas por tamaño, alternando el orden. Reabrir fue más lento en las 24 parejas. La diferencia pareada mediana fue de 0,399 ms con 16 raíces, 0,354 ms con 128 y 0,350 ms con 1.024. Con la conexión abierta las tres medianas estuvieron entre 0,240 y 0,248 ms. Este control incluye las cachés de la conexión. La consola completa mantiene además el resto de la sesión en RAM. [Medidas por pareja](REPRODUCCION_V6_T01_02.md#coste-de-un-hecho-y-selección-sqlite)

## 4. Cierre del evaluador y mínimo del editor

**Evaluador Python.** Un `PythonEvaluator(isolated=False)` retenía el `Pool` si el llamante usaba `close()` directamente. Ahora tanto el cierre explícito como la salida de `session()` sueltan la referencia. La regresión usa una referencia débil para comprobar que el pool se puede recoger, llama dos veces a `close()` y reutiliza la misma instancia del evaluador para otro cálculo. [Evaluador](../compiler/backends.py) · [Regresión](../UTests/test_compiler.py)

**Matriz → PID.** El editor indica «Menor PID verificado en esta clase» y explica la familia que enumera. Busca el menor entero PID canónico de un programa con una sola llamada contada por `T` y cuerpo plano. Para matrices sin coeficientes negativos exige una fuente por instrucción. Admite dos fuentes si alguna matriz contiene un coeficiente negativo y admite guardas si hay capas condicionales. Los auxiliares empiezan y terminan a cero en cada vuelta.

La identidad de una variable ilustra por qué importa el alcance. La búsqueda ordinaria devuelve 151. El programa `[T (aux,x1)]` tiene PID 41. Sus dos fuentes incluyen un auxiliar inicializado a cero, así que la cantidad transferida es siempre cero y conserva cualquier valor natural de `x1`. Con una capa negativa inactiva el editor admite dos fuentes y encuentra el propio 41 para la misma función. [Editor](../matrix.html)

Cinco pruebas en Chromium manejan la página y su Web Worker real. Contrastan cada PID publicado con el códec del proyecto y comparan su ejecución con el intérprete literal para varias entradas y entre cero y tres vueltas. Para cada uno de los cinco mínimos se recorren todos los PID enteros inferiores admisibles y todas las asignaciones de las variables de entrada. Cada descarte tiene un contraejemplo concreto. La mayor búsqueda independiente llega al PID 25.671, del desplazamiento de dos variables. La comprobación forma parte del trabajo web de CI. [Prueba](../UTests/check_matrix_generator.py) · [Control del navegador](../UTests/matrix_browser.cjs) · [Comprobación en Chromium](REPRODUCCION_V6_T01_02.md#chromium)

## Reproducción y siguiente medición

La suite completa de Windows descubrió 1.752 pruebas. Pasaron 1.729 y el runner omitió 23 por plataforma, servicios opcionales o fuentes históricas ausentes. Pasaron también los diez autoensayos nativos del runner, los seis métodos del diferencial largo y los cinco casos web en Chrome 158 con Playwright 1.62.1. Ruff y la comprobación de espacios de Git terminaron sin incidencias. [Manifiesto histórico](REPRODUCCION_V6_T01_02.md#suite-de-windows) · [Reproducción de la suite](REPRODUCCION_V6_T01_02.md#suite-de-windows)

Desde el worktree, con los binarios y las dependencias del proyecto disponibles, estos comandos reproducen los perfiles principales en Windows. Para comparar tiempos, ejecutar cada combinación del banco cinco veces, alternando el orden, y usar la misma SQLite corregida en ambos motores. La prueba web requiere Node con Playwright resoluble y un navegador Chromium instalado para ese paquete. La ejecución local usó el canal `chrome` mediante `PLAYWRIGHT_CHROMIUM_CHANNEL`.

```powershell
.\check.ps1 -SqliteProfile corrected -NativeJobs 2
. .\build_tools.ps1
Enable-PrivatePythonSqlite -Python python -SqliteRuntime (Resolve-Path build/sqlite3.dll).Path -Directory (Resolve-Path build/python-sqlite).Path
$env:OPENBLAS_NUM_THREADS = '1'
python -B UTests/test_pid_differential.py --mode long --require-native
python -B UTests/check_matrix_generator.py
python -B benchmark_console_session.py --engine python --cohort mixed --sizes 16 128 1024 --warm 512
python -B benchmark_console_session.py --engine python --cohort mixed --sizes 16 128 1024 --warm 512 --preload-first
python -B benchmark_console_session.py --engine gmp --cohort mixed --sizes 16 128 1024 --warm 512
python -B benchmark_console_session.py --engine gmp --cohort mixed --sizes 16 128 1024 --warm 512 --preload-first
```

Los dos archivos JSONL y los datos históricos están versionados. Las recetas enlazadas permiten guardar registros nuevos en `build/evidence/`.

**Siguiente medición propuesta.** En estas sesiones, confirmar un único hecho en SQLite costó alrededor de siete u ocho milisegundos. Evaluarlo costó unos 40 microsegundos en Python y tres en GMP. Mediría cuánto del guardado corresponde a la transacción y cuánto a serializar y consultar la fila, manteniendo la garantía de recuperación tras la respuesta. Para comparar cambios usaría tamaños a ambos lados del límite de lote, la cohorte uniforme como segundo control y una base con la misma configuración de persistencia. Las mediciones actuales cubren un PID objetivo, una cohorte mixta y una máquina.
