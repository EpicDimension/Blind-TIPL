# Validación diferencial y sanitizadores

El punto de entrada local compila y comprueba los ejecutables de la copia
actual. En Windows con MSVC se usa `./check.ps1`. En Linux se usa
`make check-d0`. Ambos descubren el perfil diferencial rápido y comprueban
que no falten los ejecutables de prueba requeridos.

```sh
python -m pip install ".[dev,gmp]"
python -m ruff check .
python -B test_pid_differential.py --mode long --require-native
```

`gmpy2` es opcional para el motor Python. La compilación habitual de
Windows usa los encabezados y bibliotecas GMP de su rueda. Linux enlaza
con los paquetes nativos GMP y SQLite. El códec Python también se puede
importar desde `system`. El mínimo declarado es Python 3.10.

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

## CI

`.github/workflows/validate.yml` ejecuta Windows Server 2022 con MSVC y
Python 3.11, y Ubuntu 24.04 con Clang, Python 3.10, ASan y UBSan. Linux aplica
las opciones de instrumentación al compilar y enlazar tanto el motor como
los drivers. La etapa final recoge los informes de los subprocesos y falla
si aparece uno. Las pruebas de errores, rollback y PTY se ejecutan a través
del mismo punto de entrada. Las pruebas que requieren una SQLite corregida
se rigen por el perfil del runner. El perfil largo se puede activar al
lanzar el workflow manualmente.

Para reproducir el trabajo Linux en una copia limpia con Clang, LLVM,
GMP y SQLite instalados:

```sh
mkdir -p build
export ASAN_OPTIONS="detect_leaks=1:halt_on_error=1:log_path=$PWD/build/sanitizer"
export UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1:log_path=$PWD/build/sanitizer"
sanitizers="-fsanitize=address,undefined -fno-sanitize-recover=all"
make -j2 check-d0 CC=clang CXX=clang++ PYTHON=python \
    CFLAGS="-std=c99 -O1 -gline-tables-only -fno-omit-frame-pointer $sanitizers" \
    CXXFLAGS="-std=c++17 -O1 -gline-tables-only -fno-omit-frame-pointer $sanitizers" \
    LDFLAGS="$sanitizers"
```

Conviene revisar `build/sanitizer.*` después de la ejecución. Son informes
de diagnóstico, incluidos los de procesos cuya salida captura la suite.

## Comprobaciones ejecutadas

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
- El workflow se comprobó con un parser YAML y `bash -n`. Este host
  carecía de un ejecutor Linux y de un remoto configurado. La ejecución
  real de Linux y el runtime Python 3.10 quedan pendientes.
