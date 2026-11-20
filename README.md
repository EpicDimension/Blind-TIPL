# Blind

The Integer Programming Language

El codec y el traductor Python funcionan con la biblioteca estándar. El
evaluador Python usa NumPy y la versión nativa usa GMP. La sintaxis y su
enumeración están definidas en [FORMAT.md](Documents/FORMAT.md). El [índice de evidencias](Information/EVIDENCIAS.md)
enlaza las pruebas reproducibles y los informes históricos.

## Biblioteca Python

Instala `blind_tipl` desde la raíz del proyecto con `python -m pip install .`.
El códec está disponible en `pid_system` y el evaluador en `pid_system.engine`.
Si ya instalaste la distribución anterior `pid-system` en ese entorno,
desinstálala con `python -m pip uninstall pid-system` antes de instalar `blind_tipl`.

```python
from pid_system import decode, encode
from pid_system.engine import Pool

pid = encode(decode(7))[0]
pool = Pool()
program = pool.analyze(pid)
result = program.evaluate((3, 4), steps=2, stop_variable=0)

assert result.values == (0, 7)
assert result.steps == result.first_zero == 1
assert result.terminated

pool.save("cache.sqlite")
restored = Pool().load("cache.sqlite", programs=[pid])
assert restored.analyze(pid).evaluate((3, 4), steps=2, stop_variable=0) == result
```

Reutiliza el mismo `Pool` para compartir los programas preparados y lo aprendido
de las entradas. `steps` es el máximo de pasadas de la raíz. `stop_variable` es
un índice desde cero y se comprueba en la entrada y al final de cada pasada.
`first_zero` contiene la fecha si el motor la conoce, incluso si es posterior a
`steps`. `terminated` indica si se alcanzó STOP dentro del horizonte. `apply`
devuelve solo el estado y `first_zero_until` consulta solo la fecha de STOP.

## Intérprete

`python -m compiler ARCHIVO` ejecuta un script de texto con el motor Python.
El intérprete está disponible desde la raíz del repositorio y al instalar
`blind_tipl` con `python -m pip install .`. Para usar GMP, pasa
`--gmp build/d0.exe` en Windows o `--gmp build/d0` en Linux al ejecutar un
script. Consulta la [guía del intérprete](compiler/README.md).

### Wheels con GMP

Los wheels de Windows x64, Linux x86-64 con glibc y Alpine Linux x86-64 con
musl incluyen `d0`, GMP y SQLite. Con NumPy ya instalado y los archivos en
`wheels`, `python -m pip install --no-index --find-links wheels blind_tipl`
permite que pip elija el compatible. Para reemplazar una instalación local
de la misma versión, añade `--force-reinstall --no-deps`. El wheel
`py3-none-any` contiene el motor Python y el extra `[gmp]` sigue instalando
`gmpy2` para ese motor.

```text
python -m compiler programa.xd --bundled-gmp
python -m pid_service serve --db jobs.sqlite --bundled-gmp --cache-dir caches
```

Ambos comandos siguen admitiendo un ejecutable externo con `--gmp EXE`.
`pid_system.engine.bundled_gmp_executable()` devuelve la ruta que puede usar
un programa Python para iniciar el supervisor incluido. La SQLite nativa
viene en el wheel. Python sigue usando la SQLite de su intérprete.

El workflow manual [Native wheels](.github/workflows/native-wheels.yml)
construye, instala y prueba los paquetes. Para construir a mano, prepara el
directorio nativo con `./build_native_windows.ps1` en Windows y pásalo a
`pip wheel .` mediante `BLIND_TIPL_NATIVE_DIR` y `BLIND_TIPL_WHEEL_PLATFORM=win_amd64`.
En Linux, ejecuta `sh build_native_linux.sh OUTPUT WHEEL_POLICY` en
la imagen PyPA de la plataforma elegida. El script genera el wheel reparado
por `auditwheel` en `OUTPUT`.

## Servicio de scripts

`python -m pid_service serve --db build/jobs.sqlite --gmp build/d0.exe --slots 4`
inicia un servicio en una máquina con cuatro puestos de cálculo locales.
Configura primero `PID_SERVICE_TOKEN` en el entorno del servicio y del cliente.
En Linux, usa el ejecutable `build/d0`. Para recibir clientes por red,
configura HTTPS con `--tls-cert` y `--tls-key`.

`python -m pid_service run programa.xd` envía el programa y reproduce la salida
del compilador. Añade `--include biblioteca.xd` por cada archivo que necesite
el script. `submit`, `job`, `result` y `cancel` permiten trabajar de forma
asíncrona. La API HTTP `/v1/jobs` admite varios proyectos autenticados.

`--cache-dir` conserva las cachés GMP en archivos SQLite del motor, separados
de la base de peticiones y por proyecto y puesto de ejecución. `--mariadb-config`
selecciona MariaDB para la cola con el extra de instalación `.[mariadb]`.
El comando `cache` publica e importa instantáneas verificadas de la caché
del motor. Consulta [la guía de operación](Documents/PID_SERVICE_OPERATIONS.md) para
conectar clientes por HTTPS, guardar la cola y recuperar la caché.

## Consola

Ejecuta `python console.py` o `python -m console`. Para la versión GMP, compila
con `./build.ps1 -Console` y ejecuta `build/console.exe`. `--db RUTA` activa SQLite.

Con MSVC en Windows, `./build.ps1 -Console -PGO` genera `build/console-pgo.exe`.
`./build.ps1 -D0 -PGO` genera `build/d0-pgo.exe` para el protocolo del motor.
La compilación instrumentada se entrena con entradas deterministas de
`pgo_workload.py`. El directorio de entrenamiento se retira al publicar
el ejecutable final. Si falla la compilación, conserva los archivos para diagnóstico.

`0>` recibe el PID decimal en la numeración canónica. La consola GMP admite
`-D0` para usar la numeración sin deltas y `-L0` para usar la numeración sin
hijos. El siguiente prompt muestra el número de variables. Cada vector ejecuta
una pasada raíz con las guardas del PID y sin `STOP` externo.
Los valores omitidos se completan con ceros al final. Una línea vacía o `0`
vuelve a `0>` y desde ahí cierra la consola interactiva. Los vectores totalmente
nulos y las entradas inválidas se ignoran. Las flechas recorren los últimos 64 PID y
las últimas 32 entradas válidas de evaluación. El historial de entradas es
común a todos los PID. Reutilizar un PID o una entrada lo mueve al final sin
duplicarlo. Los PID se identifican por su valor decimal y las entradas por su
texto, descontando los espacios en los extremos.

`1-10` recorre un rango ascendente e inclusivo en una variable. Los paréntesis
resaltan las coordenadas correspondientes en la salida, incluso si esa entrada
es un rango. Cada fila del barrido parte de la misma entrada con la coordenada
del rango sustituida. Una fila completamente nula se omite. `Ctrl+C` interrumpe
el barrido entre pasadas raíz.

La consola admite hasta 1.048.576 bits en total por fila de salida. Antes de
calcular una potencia escalar, comprueba si su tamaño mínimo ya supera el
límite. También comprueba coeficientes de matrices y de algunas recurrencias
durante la evaluación. El aviso sale por `stderr` y la sesión sigue abierta.
El límite acota esas operaciones y la impresión. El motor nativo y el
motor Python con `gmpy2` ejecutan la evaluación en un proceso aparte.
Si el trabajador muere durante una entrada, la consola mantiene el PID
activo y el historial. La entrada queda sin confirmar y el trabajador
nuevo empieza en la siguiente. En un rango se conservan las filas ya emitidas.
El límite de proceso se controla mediante `PID_WORKER_MEMORY_MB`. En Windows,
el valor predeterminado de los dos trabajadores es 1024 MiB. En Linux el
trabajador de Python aplica el límite de espacio virtual cuando se configura
explícitamente, para admitir las reservas de espacio de NumPy. El
trabajador Python usa una hebra BLAS por defecto y respeta los ajustes
explícitos del entorno.

La línea `KB, ms` usa kilobytes decimales. En la selección y evaluación mide
el aumento de memoria retenida estimado por cada motor y el tiempo de trabajo,
con la impresión y el transporte fuera del cronómetro. Al salir del PID
muestra el total de bytes confirmados por SQLite y el tiempo de guardado
acumulado durante la selección y las evaluaciones. Sin `--db` muestra
`0.0000 KB, 0.0000 ms` en ese punto. Los PID abiertos permanecen disponibles
en RAM durante la sesión. Al seleccionar de nuevo un PID residente se
reutiliza su análisis en RAM. Los PID recién cocinados comparten motor y
los cierres recuperados por separado conservan su caché residente. Al recuperar
una sesión Python sin archivo, el trabajador puede hidratar el PID solicitado
junto con hasta ocho PID recientes. Si la carga conjunta excede 256 KiB de
filas de caché, carga el PID solicitado y mantiene los demás bajo demanda.

Antes de publicar una respuesta, el trabajador protegido confirma los cambios
serializables en SQLite o en una copia en RAM del supervisor. La ruta sin
`--db` usa exclusivamente RAM. Si SQLite devuelve un error de escritura
tras calcular el resultado, la copia en RAM permite continuar y reintentar
el guardado al cerrar el PID. El diario en RAM se acota a 64 MiB de datos
de recuperación y puede rechazar aprendizaje nuevo una vez lleno. Las
estructuras transitorias permanecen en el trabajador. Los aciertos sin
cambios omiten la transacción. Con `--db`, la copia de respaldo en RAM se
libera al confirmar su deuda en disco. En Python se libera al confirmar
la última deuda para conservar las referencias de los PID que sigan
pendientes.

Python y GMP pueden guardar en el mismo archivo desde procesos distintos.
SQLite serializa los guardados y cada transacción combina los datos aprendidos
con lo ya guardado. Una fusión incompatible revierte la transacción. Cada
proceso conserva su propia caché en RAM. Si otro proceso retiene el bloqueo de
SQLite unos cinco segundos, el intento de guardado puede fallar. Con la entrada
abierta, la consola mantiene el PID activo y permite reintentar la salida. Si
falla el guardado al recibir EOF, termina con código distinto de cero.

### Consola HTML

Abre `build/console.html` en el navegador. El archivo incorpora WebAssembly
y funciona sin conexión. Abierto como archivo local, mantiene la caché en RAM.
Servido desde `localhost` o HTTPS en un navegador compatible, guarda la caché
SQLite en el almacenamiento privado del navegador (OPFS).

Ejecuta el build desde la raíz del repositorio. La numeración queda fijada en
el HTML generado.

```powershell
python build_console.py      # build/console.html      (canónica)
python build_console.py -D0  # build/console-d0.html   (sin deltas)
python build_console.py -L0  # build/console-l0.html   (sin hijos)
```

El script instala Emscripten 4.0.23 en `toolchain/` cuando falta. Usa el tarball
oficial `gmp-6.3.0.tar.xz` del repositorio para generar `gmp.h` y `libgmp.a`
en `build/console-html/` y los reutiliza en los siguientes builds. SQLite
3.54.1 se compila desde `Codepp/sqlite3.c` y `Codepp/sqlite3.h` del repositorio.

Para compilar GMP se necesitan Bash, GNU Make, M4 y un compilador C anfitrión.
En Windows se usa Bash de Git for Windows y el entorno C/C++ de Visual Studio.
El script descarga los paquetes de Make y M4 de MSYS2 en `toolchain/downloads/`
cuando los necesita y faltan en la caché. Git ignora `toolchain/`. Una vez
preparado, puedes borrar `build/` y reconstruir los tres modos sin conexión.

### Desde scripts

`--batch ARCHIVO` reproduce un archivo de texto UTF-8. Escribe los PID y las
entradas tal como los introducirías en el teclado. La consola muestra cada
línea junto a su prompt, seguida de los resultados y las mediciones que
correspondan. Al final del archivo, muestra una línea vacía en el prompt del
PID activo, si lo hay, y ejecuta el guardado habitual. Luego muestra una línea
vacía en `0>` y sale. Las rutas relativas de `--batch` y `--db` se resuelven
desde el directorio de trabajo.

Al leer un archivo regular, las consolas protegidas pueden agrupar entradas
consecutivas del mismo PID. Cada resultado aparece junto a su entrada y se
confirma por separado. Los rangos y el cierre de un PID conservan su propio
tratamiento. Si el trabajador agota memoria dentro de un bloque, la consola
mantiene el prefijo publicado, informa del fallo y sigue con la entrada
posterior.

```powershell
python -m console --db cache.sqlite --batch entradas.txt
.\build\console.exe --db cache.sqlite --batch entradas.txt
```

Una línea vacía o `0` dentro de un PID lo cierra y ejecuta su guardado habitual.
En `0>`, esa misma línea vacía la memoria de la sesión y muestra
`> console.py --db cache.sqlite` o `> console.exe --db cache.sqlite`. El resto
de líneas vacías o `0` en `0>` se muestran tal como están en el archivo y la
consola espera un PID válido antes de permitir otro reinicio.

```text
7
3 4

7
3 4

0
0
7
3 4
```

Con una base nueva, el ejemplo mide la cocción, el acceso al PID residente en
RAM y la recuperación desde SQLite, en ese orden. El reinicio libera la caché
de la consola. La recuperación puede aprovechar la caché de archivos del
sistema operativo.

Los scripts que mantienen un diálogo en directo también pueden usar `stdin` y
`stdout` sin `--batch`. En ese caso los prompts se envían de inmediato y las
entradas redirigidas carecen de eco. Una línea vacía o `0` en `0>` termina la
sesión. El [protocolo JSON del motor](Documents/D0.md) pertenece a `d0.exe`.

`benchmark_console_session.py` mide el mismo PID caliente y el aprendizaje
de una máscara nueva mientras aumenta el número de PID residentes. Acepta
`--engine python` o `--engine gmp` y puede comparar con un binario o árbol
Python anterior mediante `--native` o `--python-source`.
Por defecto selecciona el PID de prueba antes de cargar los demás programas.
Con `--preload-first` mide su primera selección, evaluación y guardado
cuando los demás PID ya residen en memoria. En ambos órdenes, con SQLite,
reabre la base en otro proceso y evalúa la máscara recién aprendida.
Las [mediciones de mantenimiento de v6](Information/MANTENIMIENTO_V6.md)
comparan sesiones con 16, 128 y 1.024 PID de fondo.

`benchmark_wal.py` mide guardados de las consolas Python y GMP sobre una
misma base WAL, con escritores en serie o en paralelo y con o sin lector
fijado. Requiere SQLite con la corrección de concurrencia en ambos motores.
Guarda las muestras, el tamaño del WAL y el tiempo de drenaje en JSON.

`benchmark_adaptive.py` ejecuta secuencias ordenadas de estado y STOP con un
intérprete literal como referencia. Separa la primera fecha, la fecha
caliente, la recuperación desde SQLite y la primera fecha tras recuperar.
Con un driver GMP ejecuta también las dos direcciones de reapertura cruzada.

```powershell
.\build.ps1 -BenchmarkPublic
python -B benchmark_adaptive.py --driver build/benchmark-public.exe --output build/adaptive.json
```

`--baseline` compara las transiciones de STOP por secuencia entre dos
ejecuciones con las mismas entradas. `--preserve-never` marca cualquier
pérdida de un `NEVER` de referencia.

## Motor de evaluación

El [motor para todos los L0 D0](Documents/D0.md) añade evaluación exacta en Python/NumPy
y C++/GMP: matrices y soportes compartidos, caras condicionales compiladas
perezosamente, trayectorias, primeros ceros y productos ordenados. Admite hasta
dos guardas por instrucción y cualquier número de instrucciones condicionadas.
Los preparados y el conocimiento aprendido, incluido el DAG parcial, se guardan
en un [archivo SQLite](Documents/SQLITE_FORMAT.md), intercambiable entre Python y C++.
Las evaluaciones trabajan en RAM. `Pool.analyze` separa escrituras independientes
en L0 y alrededor de llamadas, reutilizando sus componentes D0. También resuelve
cualquier número de deltas cuyas dos fuentes nunca reciben sumas: busca sus
eventos sobre un único fondo D0 y decide exactamente el primer cero. También
resuelve componentes donde cada delta tiene al menos una fuente de suministro
estructuralmente finito, aunque la otra se realimente por ciclos D0. El cierre
se calcula sobre el programa original. Contrae parejas consumidas y producidas
siempre juntas y elimina instrucciones demostradas inactivas en sus cortes;
vuelve a clasificar el resultado sin alterar el PID ni sus coordenadas públicas.
La [explicación de estas familias](Documents/RESOURCES_METHODS.md) detalla el certificado,
los ejemplos 1771/1879/2402/2420, las parejas y los casos que siguen pendientes.
Para las demás deltas, el [motor total L0](Documents/L0_TOTAL.md) aporta calendarios planos
certificados y evaluación general exacta hasta cualquier horizonte finito.

La [preparación compacta de D0](Documents/D0.md#preparación-y-memoria-de-las-consultas)
comparte selecciones de caras por sus entradas relevantes, cierres alcanzables
y pruebas estructurales de positividad. Las permutaciones anchas usan sus ciclos
para calcular estados, máscaras y fechas. Python aprovecha opcionalmente GMP
para cantidades grandes. Las comprobaciones y medidas de esta optimización
se recogen en [optimization_validation_20261111.json](Information/optimization_validation_20261111.json).

Los saltos de fase por consulta aprovechan las recurrencias de la entrada
concreta y continúan desde una frontera exacta al agotar su presupuesto.
`analysis.available` indica la disponibilidad de la ejecución finita, incluida
la jerarquía. `analysis.complete` conserva el significado de los certificados
históricos. `first_zero_until` distingue primer cero, ausencia hasta `T` y
prueba global de que nunca ocurre.

En un programa jerárquico, `analysis.apply(values, T)` y
`analysis.evaluate(values, T, stop_variable=v)` ejecutan pasadas de la raíz.
Los [métodos jerárquicos](Documents/HIERARCHY.md) detallan las pruebas y sus fronteras.
`STOP` observa el estado de entrada y el final de cada pasada de la raíz.
Los grupos independientes avanzan hasta esa misma frontera de parada.
Dentro de cada grupo se alternan tramos ordinarios preparados y llamadas.
Cada llamada toma su temporizador al entrar, observa su guarda entre pasadas
completas del hijo y actualiza sus controles al retornar. Las hojas planas
reutilizan el motor L0 y `analysis.child(...)` permite consultar su receta y
su mapa de coordenadas.

En C++ con GMP se usa el mismo contrato a través de `Engine::apply_analyzed`,
`Engine::evaluate_analyzed` y `Engine::first_zero_known_until`, disponibles en
el protocolo técnico de `d0.exe` como `applyl0`, `evaluatel0` y `firstzerountil`.

La separación también permite compartir un acumulador de solo escritura.
Cada grupo aporta su incremento y el saldo inicial se cuenta una vez. Una
lectura del acumulador en cualquier descendiente reúne los grupos afectados.
Al pedir solo la fecha de `STOP`, basta con ejecutar el grupo que puede
agotar la variable observada.

El despacho por defecto reutiliza una sola caché. Para grupos de raíz con
trabajo suficiente se puede pasar un `ProcessPoolExecutor` mediante `executor=`
en Python o habilitar trabajadores con `Engine::set_hierarchy_workers` en C++
(`hierarchyworkers N` en `d0.exe`). Los trabajadores calculan sobre entradas
separadas y reciben el horizonte efectivo después de resolver `STOP`.

Las llamadas con un temporizador de 1 que se restaura tras cada retorno se
pueden reducir a un programa L0, conservando el orden de sus filas. Los bucles
de recarga reconocidos calculan cuántas pasadas del hijo ha completado el
padre, incluidos el crédito inicial, el último tramo parcial y la guarda.
Si el hijo es autónomo dentro de su grupo, una receta L0 acumula en el sitio
de la llamada el total de pasadas pagadas. El hijo se aplica con ese total.
El padre y el hijo pueden contener deltas. Si la guarda del hijo cae a cero,
se repite la pasada de cruce con el débito real antes de ejecutar el sufijo.

`STOP` busca el primer cero visible en una frontera del padre. Para un cero
absorbente basta hallar la primera muestra que alcanza el instante del hijo.
Para un cero que puede restaurarse, se cruzan los períodos certificados del
hijo con las muestras del reloj. Los relojes D0 pueden trabajar con soportes
y residuos, y los relojes con deltas también admiten tramos afines con las
guardas y los mínimos comprobados en cada instrucción. Cuando falta una
prueba, el evaluador exacto conserva la pila de llamadas y sus fronteras.
Al detectar ciclos, las guardas que nunca se consumen se comparan por su
positividad y sus incrementos se acumulan al avanzar el ciclo.

Un mismo controlador puede pagar varias llamadas en el orden original. Los
cuerpos independientes usan sus propios totales y suman sus contribuciones a
los acumuladores de solo escritura. Si todos los cuerpos de un grupo son
idénticos, se aplica el cuerpo con la suma de los pagos. Si los cuerpos
interactúan, una secuencia de pagos certificada permite componer sus efectos
en el orden de cada pasada. El período compuesto admite máscaras y matrices
D0, o un tramo L0 preparado si los cuerpos planos contienen deltas.
En una cadena de relojes autónomos, `STOP` se decide con las fronteras que
llegan a la raíz. Una frontera intermedia puede alcanzar cero y restaurarlo
entre dos muestras de la raíz.

Cuando un hijo modifica el controlador o las entradas de un hermano, se
proyectan las dependencias de los temporizadores y las guardas. Una repetición
exacta de esa proyección permite preparar la secuencia de llamadas como L0,
incluidos sus débitos parciales. También se pueden saltar tramos afines si las
guardas y los mínimos se mantienen en todos los cortes de instrucción. Un
tramo de este tipo puede incluir un temporizador variable y una guarda que
agota la llamada antes del presupuesto. `STOP` conserva la frontera raíz al
ejecutar el tramo preparado y al volver al evaluador exacto.

Si una prueba cubre solo un prefijo, el evaluador conserva el estado de la
última frontera certificada. Puede ejecutar desde allí la pasada de cruce con
el motor L0 del hijo y seguir con la evaluación. Si una parte del hijo solo
recibe pagos del reloj, se aplica con el total acumulado. La suma exacta de
los pagos en la base binomial admite hasta grado seis en la proyección. `STOP`
busca la primera frontera raíz que cruza el cero absorbente o que muestrea un
cero restaurable. Para el estado acoplado, las diferencias finitas proponen
una trayectoria. La prueba verifica su transición y acota cada guarda y cada
mínimo en los cortes originales. Los coeficientes dependen de la entrada y
se descartan al terminar la consulta. Las recetas y los cuerpos que ya
persiste la caché conservan su formato SQLite.

El mapa total y los límites de las pruebas están en [L0_TOTAL.md](Documents/L0_TOTAL.md).
En las dos franjas censadas hay 33.554.431 PID: 33.239.758 conservan certificados
históricos completos, 176.564 añaden un calendario plano válido para todas las
entradas y 138.109 usan el complemento general. La disponibilidad finita cubre
todo L0; estos porcentajes no se extrapolan a PID mayores. Los informes nuevos
se conservan con fuentes y ejecutables congelados bajo
`build/implementation_l0_20261021/`.

Las potencias de matrices de 4–16 variables pueden conservar sólo un vector de
coeficientes por escalón, compartiendo las potencias pequeñas de la matriz.
En anchos 7–16 se busca primero una identidad de grado pequeño; los ciclos
ponderados y las matrices 2×2 de Jordan usan fórmulas directas sin esa escalera.
Las matrices diagonales, los mapas de destinos y las raíces repetidas tienen
fórmulas directas. El selector mantiene la multiplicación binaria para exponentes
cortos donde cocinar el polinomio no compensa. Todo ello se recupera de SQLite
sin modificar la numeración.

Los bloques de reservas comparten un origen de ciclo y perfiles numéricos por
matriz. Reconocen consumo constante, geométrico, binomial y periódico; el resto
usa búsqueda por potencias acumuladas. Si las reservas están vacías, reutilizan
el calendario D0 para esperar una recarga; cuando el potencial llega a cero,
continúan con una cola D0 ordinaria. Las dos recetas son opcionales en SQLite.
Los informes `Information/resource_optimizations_*.json` separan cocción, consultas calientes,
memoria instrumentada y comprobación contra intérpretes independientes.

Los D0 con suministro finito separan las transferencias transitorias de un
único fondo D0. Las esperas condicionadas se resuelven por eventos y las
matrices de prefijo se comparten por máscara. `supply_finite` y `last_supply`
certifican cuándo deja de recibir sumas una variable, conservando el corte de
instrucción. El motor que certifica ambas fuentes de cada delta conserva todas
las transferencias ordinarias en ese motor D0; sólo sus actuaciones delta forman
eventos exteriores. En ese motor, la terminación conserva cantidades exactas en
los predecesores numéricos de las fuentes delta y bits en las demás variables.
Los operadores dispersos de
esos saltos seguros se comparten y forman parte de SQLite.

Las cadenas uniformes reutilizan un único prefijo rectangular hasta su núcleo
estable. En fases cuyo fondo certificado es una permutación parcial, el motor
fusiona la cola con las filas del prefijo: comparte ciclos y cadenas, y evita
productos intermedios por consulta. Las demás matrices conservan el evaluador
general exacto. Estos certificados y los primeros ceros consultados también
forman parte de la instantánea SQLite; guardar no prepara trabajo pendiente.

Los prefijos uniformes cortos (`1 < T < L`, con `L` la longitud transitoria)
usan mapas de destinos cuando la matriz tiene al menos ocho coordenadas y cada
columna contiene como máximo un uno. Varias columnas pueden sumarse en el mismo
destino. Los saltos compuestos se comparten por matriz y se recuperan de SQLite
con el descriptor opcional 99; las matrices con reparto o pesos conservan sus
rutas numéricas existentes y recuerdan el rechazo del atajo. Esto evita crear
una matriz reducida por cada vuelta de una cadena larga.

La terminación delta mantiene directamente el vector cuantitativo Q y una
única máscara de positividad. Las rutas internas reutilizan la validación de
la API pública; las búsquedas de eventos terminan al alcanzar la primera demora
posible y las observaciones triviales no necesitan entradas de caché. No cambia
el cierre de productores, la numeración ni la cobertura. Los archivos SQLite
anteriores siguen siendo recuperables y los hechos ya guardados se conservan.

El calendario de pasadas evita recorrer instrucciones cuya primera fuente no
puede estar positiva antes de su posición. Comprueba la otra fuente y las
condiciones en el corte original, y conserva el orden de ejecución. Se prepara
perezosamente desde 64 instrucciones con un índice CSR compacto; las pasadas
densas mantienen el recorrido secuencial y una cascada que se vuelve densa
regresa a él. Los planes pequeños añaden un puntero o referencia de ocho bytes,
sin construir ese índice. Los caminos numéricos también evitan operaciones con
fuentes cero. No cambia la cobertura ni el formato SQLite; el índice de lectores
se deriva de las instrucciones cuando hace falta.

[calendar_python_benchmarks.json](Information/calendar_python_benchmarks.json) compara 35
casos con `605401a`, separando cocción, primer uso, consultas calientes y memoria.
Los irreponibles pequeños tardan entre el 85 y el 91 % del tiempo anterior al
aplicar; los casos dispersos de 64–128 instrucciones, entre el 39 y el 44 %.
Los deltas con reposiciones finitas dispersos tardan entre el 70 y el 88 %.
El índice añade memoria: 780–4.604 bytes en los casos Python medidos. El primer
uso de una cadena hacia adelante puede costar hasta un 6,1 % más; el camino
caliente mejora. La repetición de cocción con lotes nuevos está en
[calendar_python_cook_repeat.json](Information/calendar_python_cook_repeat.json).
Los controles nativos están en
[calendar_cpp_benchmarks.json](Information/calendar_cpp_benchmarks.json), y la comprobación
integrada en [calendar_optimizations_validation.json](Information/calendar_optimizations_validation.json).
En esos doce casos nativos, con afinidad fijada y tiempos internos sin IPC, la
aplicación tarda entre el 38 y el 69 % del tiempo anterior. Los primeros ceros
nativos quedan cerca del control y muestran variaciones entre -6,6 y +6,3 %;
no se atribuye a todas las consultas una mejora universal.

La ruta C++ mueve el vector local al ejecutor y reserva su tamaño exacto, evitando
una segunda copia. [calendar_memory_benchmarks.json](Information/calendar_memory_benchmarks.json)
usa contadores de asignación separados para GMP y C++: el pico **adicional** GMP
de una consulta cae aproximadamente a la mitad con entradas grandes, hasta
262.144 bits. En el caso de 128 deltas, las asignaciones C++ calientes bajan de
19 a 4. Son cargas pedidas a los asignadores, no memoria residente del proceso.
Se reproduce con `python -B benchmark_calendar_memory.py` en Windows.

El [mapa de cobertura](Documents/COVERAGE_MAP.md) precisa qué significa suministro finito,
distingue ciclos externos y realimentación, y delimita los certificados del
evaluador. El [censo histórico de esta etapa](Information/census_l0_32m.json) recorre
`[1,2^24)` y `[2^32-2^24,2^32)`: 33.554.431 PID L0 válidos, de los que
32.916.378 se resuelven completos (**98,098454 %**, 3.387.683 más que `dc54a83`).
En esa versión quedaban 195.127 parciales y 442.926 sin componentes resueltos;
el mapa actual del comienzo de este documento sustituye esas cifras.
Incluye aparte PID `2^24`, también resuelto.
Los dos mapas ocupan juntos 8 MiB, dos bits por PID, dentro de SQLite. Pueden
compartir archivo con una caché numérica previamente inicializada.

La ampliación usa [resources.py](resources.py) y el mismo núcleo C++/GMP.
Entre agotamientos y suministros, las deltas se convierten en transferencias
D0 con filas de consumo. Un consumo constante permite dividir directamente;
los demás usan atajos algebraicos certificados o potencias exactas con umbrales
monótonos. Una vuelta crítica se
ejecuta completa, de modo que una recarga posterior no produce un falso cero.
[reductions.py](reductions.py) prepara sólo los signos de parejas que se llegan
a consultar; no construye anticipadamente sus `3**k` combinaciones.

[resources_validation.json](Information/resources_validation.json) conserva las comprobaciones
de compiladores; [resources_differential_validation.json](Information/resources_differential_validation.json)
las comparaciones independientes y [resources_benchmarks.json](Information/resources_benchmarks.json)
la cocción, memoria retenida y evaluación en caliente. Los informes históricos
que siguen describen sus respectivas revisiones y coberturas anteriores.

En los 17 casos pequeños medidos, aplicar en caliente tarda 3,71–58,54 µs en
Python y 1,05–5,05 µs en C++. La caché Python retiene 8.434–13.791 bytes medidos
por `tracemalloc`, sin contar los buffers nativos de NumPy ni los heaps GMP.
Con combustible de 5.000 bits y un horizonte de 6.001 bits, la división tarda
4,66 µs en C++ y el primer cero de su reserva, 2,74 µs. Son medidas locales.
[resources_regression_benchmarks.json](Information/resources_regression_benchmarks.json)
compara nueve controles anteriores con `dc54a83`, alternando siete muestras y
16 entradas de igual máscara: las aplicaciones varían entre −1,5 y +2,9 % en
Python y entre −5,8 y +2,2 % en C++; el primer cero nativo llega a +6,2 % en un
control pequeño. La ampliación no promete una mejora universal de latencia.

[resources_cook_benchmarks.json](Information/resources_cook_benchmarks.json) separa análisis,
construcción del solver y primer aprendizaje en siete motores nuevos por caso:
hasta la primera aplicación completa, Python tarda 192,7–396,2 µs. Cambiar las
cantidades con la misma máscara conserva los solvers; las rondas calientes no
añaden objetos estructurales después de aprender las entradas consultadas.

[resources_native_memory.json](Information/resources_native_memory.json) mide 22 casos con
los asignadores de C++ y GMP: no quedan cargas pendientes al destruir el motor,
ni crece la memoria retenida durante 32 pares de consultas calientes. Los casos
pequeños retienen 12–24 KB de C++ y 0,2–1,4 KB de GMP. El mayor caso medido, dos
relojes de periodos 11 y 13 con ancho 30, retiene 803 KB de C++ y 54 KB de GMP:
las caras visitadas y sus matrices pueden dominar la memoria. Estas cifras
excluyen cabeceras del asignador y no equivalen al RSS del proceso.

```powershell
.\census_l0_build.ps1
python -B census_l0.py --validate --samples 20000 --run
python -B census_l0.py --query 2420
```

El censo nativo tarda unos doce segundos en esta máquina y no cocina matrices.
[census_l0_validation.json](Information/census_l0_validation.json) conserva los controles
independientes. Las consultas de estado usan lectura incremental del BLOB;
[census_l0_lookup_benchmarks.json](Information/census_l0_lookup_benchmarks.json) compara ese
camino con `substr`, abriendo una conexión por consulta en ambos casos.

`UTests/test_runtime_optimizations.py` y `UTests/test_scatter_d0.py` comprueban estas rutas,
sus fronteras y el intercambio de instantáneas con C++. Para comparar Python
con la revisión `935a671`, separando cocción, primer uso, memoria y consultas
calientes:

```powershell
python -B benchmark_runtime_optimizations.py --skip-native --output build/runtime_optimizations.json
```

La comparación nativa admite `--native-baseline` y `--native-current` con los
binarios compilados de ambas revisiones; sus medidas calientes excluyen IPC.
[runtime_optimizations_benchmarks.json](Information/runtime_optimizations_benchmarks.json)
conserva las 26 familias, siete rondas, 16 entradas de igual máscara y cantidades
distintas, cocción separada y memoria, además de las repeticiones largas de los
controles pequeños. El constructor de 1.000 instrucciones baja de 482 a 309 µs
y su pico temporal de 513.048 a 259.988 bytes; esta medida excluye el análisis
del Word y la construcción numérica. La cadena delta de 64 variables con T=31
baja de 193 a 35 µs en Python y de 171 a 28 µs en C++.

[runtime_optimizations_validation.json](Information/runtime_optimizations_validation.json)
recoge 310 pruebas aprobadas con MSVC y Clang, 111 sin SQLite, y el mismo censo
de 95.060 L0 completos y 4.940 pendientes en los primeros 100.000 PID L0.
ASAN aprueba 298 pruebas seleccionadas: se excluyen explícitamente doce métodos
con excepciones porque el fallo de su manejador se reproduce también compilando
la revisión original exacta. Las pruebas completas de carga corrupta y rollback
pasan con MSVC y Clang sin sanitizador.

[D0_REVIEW.md](Information/D0_REVIEW.md) recoge el estudio de Final, legacy y nuevo;
[finite_d0_benchmarks.json](Information/finite_d0_benchmarks.json) mide consultas,
memoria y recuperación frente a reconstruir el mismo conocimiento.
[finite_delta_validation.json](Information/finite_delta_validation.json) recoge la
comprobación de la fase de deltas finitos en Python y cuatro variantes nativas;
[finite_delta_audit.json](Information/finite_delta_audit.json) contrasta 616 programas
con intérpretes independientes. [finite_delta_benchmarks.json](Information/finite_delta_benchmarks.json)
separa cocción, aprendizaje y consultas calientes en once familias nuevas,
y compara D0 e irreponibles estrictos con la revisión anterior.
[finite_delta_cook_benchmarks.json](Information/finite_delta_cook_benchmarks.json) comprueba
la cocción con lotes de motores nuevos y que la clasificación no se repita
al cambiar de entrada; [finite_delta_cook_candidate.json](Information/finite_delta_cook_candidate.json)
conserva el estudio de memoria y variabilidad de esa preparación.
[finite_delta_large_coefficients.json](Information/finite_delta_large_coefficients.json)
comprueba operadores dispersos con coeficientes de 73 bits y sus cruces SQLite.
[hot_d0_validation.json](Information/hot_d0_validation.json) y
[hot_d0_audit.json](Information/hot_d0_audit.json) conservan la comprobación de la fase anterior.
[hot_d0_benchmarks.json](Information/hot_d0_benchmarks.json) compara sus consultas calientes;
[hot_d0_cook_benchmarks.json](Information/hot_d0_cook_benchmarks.json) separa la cocción del
aprendizaje por máscara. Los informes anteriores conservan su alcance histórico. Se conserva
toda la instantánea, sin purgas ni carga selectiva.

También está implementado el [decoder y traductor en C/GMP](Documents/C.md), con la misma
numeración y pruebas diferenciales contra Python. El núcleo está en `Codepp/pid.c`,
la API en `Codepp/pid.h` y la CLI en `Codepp/main.c`. Véase [c_validation.json](Information/c_validation.json)
para las fuentes, compiladores y resultados comprobados.

Desde esta carpeta:

```python
from pid import Call, Limits, decode, encode, translate

l0 = Limits(max_depth=0)
d0 = Limits(max_deltas=0)
l1_h1 = Limits(max_depth=1, max_children=1)
acotado = Limits(max_depth=1, max_children=1, max_deltas=0, max_variables=4)

programa = decode(343, limits=l0)
assert encode(programa, limits=l0)[0] == 343
assert translate(343, source=l0) == 507
assert decode(507) == programa
assert translate(507, target=l0) == 343

# También se admiten los límites como argumentos individuales.
assert decode(343, max_depth=0) == programa

fila = lambda i: ((i,), (), ())
arbol = (Call(fila(0), (Call(fila(1), (fila(2),)),)), fila(3))
assert encode(arbol)[0] == 5633207
assert decode(5633207) == arbol
```

`decode` devuelve una tupla de triples ordinarias y nodos `Call(header, body)`.
`encode` devuelve `(pid, nombre_a_indice)`; `index_to_name=True` devuelve el
mapa inverso como tupla. Los límites describen un espacio de numeración:
un mismo entero puede identificar árboles distintos en dos espacios.

`translate(pid, source=None, target=None)` conserva el árbol y las coordenadas
canónicas, cambiando únicamente su numeración. `None` significa sin límites.
La traducción usa un recorrido de instrucciones y pilas explícitas; no construye
el árbol completo. Rechaza un destino que no pueda representar ese programa.
No simplifica instrucciones ni busca programas matemáticamente equivalentes.

La ruta L0 evita la maquinaria de árboles y conserva los PID de Final.
Los límites L0 de deltas y variables conservan la selección de Virtual.
El codec Python vive en `pid.py`; el motor numérico está en `d0.py`.
Final y Virtual sólo se leen durante las comparaciones de validación.

## Comprobar

Usa Python 3.10 o posterior con NumPy. Para compilar en Windows
necesitas las herramientas C/C++ x64 de Visual Studio y GMP.
`check.ps1` puede localizar GMP a través de gmpy2 instalado para el mismo
Python, o recibir `-Include`, `-Library` y `-Runtime`. Ejecuta el script
desde la carpeta del proyecto o mediante su ruta completa.

```powershell
python -m pip install ".[dev,gmp]"
.\check.ps1
```

En Linux, instala GNU Make, un compilador C y C++17 y los paquetes de
desarrollo de GMP y SQLite. Desde esta carpeta ejecuta:

```sh
make check-d0
```

Los dos comandos construyen los binarios en `build/`, ejecutan las
comprobaciones nativas independientes y descubren toda la suite Python.
Los tests de retornos finitos regeneran sus fixtures a partir de semillas
registradas. Cualquier omisión fuera de la lista de métodos esperados hace
fallar el comando. El runner comprueba el nombre de la prueba y el motivo de
cada omisión según plataforma, sanitizador, SQLite y dependencias disponibles.
Los casos incluyen pruebas POSIX y Windows específicas, comparaciones con
fuentes históricas, integración MariaDB y cuatro pruebas WAL FULL.
Sin el SDK opcional de MCP se admiten sus cuatro omisiones de aceptación.
Con Python 3.11 o posterior, instala `".[dev,gmp,mcp]"` y define
`PID_TEST_REQUIRE_MCP=1` para exigir que las cuatro pasen.

`python check_suite.py --timings` añade el tiempo de cada prueba Python y
de cada ejecutable nativo a la salida de la suite.
`python -B check_suite.py --jobs 4` reparte los módulos Python entre cuatro
procesos y comprueba las omisiones del conjunto. En Windows se puede pedir
el mismo reparto con `./check.ps1 -Jobs 4`. El valor predeterminado ejecuta
la suite Python en un proceso.

`make check` se limita al codec C y `make all SQLITE=0`
permite compilar los binarios sin persistencia.

En Windows, `build.ps1 -D0`, `-Console` y `-TestSuite` compilan el
amalgamado SQLite incluido y publican `sqlite3.dll` junto a los ejecutables.
`check.ps1` usa la misma DLL para Python y el motor nativo. El perfil
`-SqliteProfile normal` publica los binarios en `build/sqlite-normal/`,
usa WinSQLite en el motor y usa la SQLite del intérprete para Python.
Para comprobar otra distribución SQLite corregida, pasa sus tres rutas:

```powershell
.\check.ps1 -SqliteProfile corrected -SqliteInclude C:\sqlite\include `
    -SqliteLibrary C:\sqlite\lib\sqlite3.lib -SqliteRuntime C:\sqlite\bin\sqlite3.dll
```

En Linux, elige un intérprete que use esa SQLite y enlaza el motor contra
la misma biblioteca. `SQLITE_CFLAGS` y `SQLITE_LIBS` permiten pasar las
rutas de una instalación específica. Make recompila o reenlaza al cambiar
las opciones. Usa `BUILD_DIR=build/perfil` para conservar dos perfiles en
directorios distintos.

```sh
make check-d0 PYTHON=python3 SQLITE_PROFILE=corrected
```

El perfil corregido comprueba la identidad de las dos bibliotecas y un
checkpoint nativo WAL FULL leído después por Python. Las cuatro pruebas
WAL pasan a ser obligatorias. En Windows, la carga privada se limita a la
ejecución de pruebas y sus subprocesos.

Para instrumentar el motor y todos los drivers en Linux, pasa las opciones
de compilación y enlace al mismo comando:

```sh
PID_TEST_SANITIZED=1 make -j2 check-d0 CC=clang CXX=clang++ \
  CFLAGS='-std=c99 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer' \
  CXXFLAGS='-std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer' \
  LDFLAGS='-fsanitize=address,undefined'
```

El comprobador matemático de la numeración usa un modelo independiente
con alfabeto reducido. Puedes ejecutarlo con
`python -B UTests/check_enumeration.py --count 100000`. Para comparativas
históricas con el codec de Final y otros bancos, consulta el
[índice de evidencias](Information/EVIDENCIAS.md). El banco diferencial largo, Ruff y
los sanitizadores se describen en [Validación](Documents/VALIDATION.md).

## Resultados del codec

Validación del 17 de octubre de 2026, Python 3.11.8 en Windows:

- 13 pruebas aprobadas; incluyen 4.048 PID L0 comparados con Final,
  24 combinaciones L0 de límites comparadas con Virtual, 1.800 casos de
  roundtrip/traducción y una cadena de 1.500 niveles.
- Modelo estructural independiente: 800.000 PID, 27.879 árboles exhaustivos,
  66 casos de radix uno y 16 casos de cierres terminales/encadenados.
  Esos 800.000 PID no incluyen operandos: son una comprobación adicional
  de la regla de cierre, separada de los tests del codec real.

Medianas de nueve rondas alternadas, 512 PID distintos por tamaño:

| Bits del PID | Final, µs/PID | Nuevo, µs/PID | Velocidad Final/nuevo |
|---:|---:|---:|---:|
| 32 | 5,90 | 5,89 | 1,00× |
| 64 | 9,86 | 9,32 | 1,06× |
| 256 | 29,76 | 26,67 | 1,12× |
| 1024 | 107,41 | 94,99 | 1,13× |

Se materializa el mismo resultado completo en ambos brazos; no se reutilizan
resultados decodificados. Son medidas locales, no garantías para otros equipos
o distribuciones de programas. [benchmark_results.json](Information/benchmark_results.json)
conserva muestras, semillas, entorno y hashes de ambos codecs.
