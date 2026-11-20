# Evidencia y reproducción de v6 y T01–T02

Los informes conservan las cifras de sus ejecuciones originales. El
[archivo histórico](evidencia_mantenimiento_v6_t01_t02.json) recoge los
datos de las sondas, los resúmenes de pruebas, los manifiestos disponibles
y las huellas SHA-256 de los artefactos originales. Los comandos de abajo
permiten generar registros nuevos en `build/evidence/` siguiendo el
[índice de evidencias](EVIDENCIAS.md#registrar-una-ejecución-activa).
Ejecuta desde la raíz de la revisión que se quiera comprobar. Usa
`d46e7f7` para el estado del informe v6 y `d4bfa4e` para el de T01–T02.
Parte de la evidencia histórica se generó antes de confirmar los cambios.
Los manifiestos conservan el HEAD y la huella del diff cuando se registraron.

## Cierre del transporte

En Linux, con Python 3 y las dependencias de [Comprobar](../README.md#comprobar).
El módulo emplea pares Python locales. El resumen histórico de
`trailing-linux-alpine.log` recoge dos fallos en el control con
`communicate()`, dos pases al restaurar el drenaje y trece pases en el módulo.

```sh
python3 -B -m unittest -v UTests.test_hierarchy_native_batch
```

## Coste de un hecho y selección SQLite

Los datos de las [60 sesiones](sesion_mantenimiento_v6.jsonl) y de las
[30 sesiones cerca del límite de lote](seleccion_limite_lote_v6.jsonl)
conservan orden, coste, tamaño y motor. El [banco de consola](../benchmark_console_session.py)
toma el mismo PID objetivo y usa una base nueva por sesión. Los comandos del
[informe](MANTENIMIENTO_V6.md#reproducción-y-siguiente-medición) ejecutan
ambos órdenes de carga. Para el control de lote, ejecuta una vez por motor y
ronda con `--cohort mixed --sizes 127 128 129 --warm 8 --preload-first`.
Alterna qué motor se ejecuta primero en cada una de las cinco rondas.

Las sondas independientes quedan guardadas con estas claves del
[archivo histórico](evidencia_mantenimiento_v6_t01_t02.json).

| Clave bajo `v6` | Datos conservados |
| --- | --- |
| `checkpoint_counts` | 24 resúmenes de fase y 84 operaciones, con visitas del diario, guardados completos y bytes lógicos por motor y tamaño. |
| `novel_fact_rows` | Filas añadidas, clave y valor en hexadecimal, campos decodificados y número de bytes. |
| `novel_fact_selection` | Estado de las conexiones, consultas y actividad de la máquina virtual de SQLite en las dos selecciones inspeccionadas. |
| `selection_handle_pairs` | Duración en nanosegundos de los dos brazos, orden, huella de la base y estado calculado para las 24 parejas. |

## Chromium

Con Node, Playwright y Chromium instalados, ejecuta los mismos puntos de
entrada que el [trabajo web](../.github/workflows/validate.yml). La consola
usa el artefacto Wasm recién construido. La matriz usa el editor y su Worker.
El resultado histórico de v6 corresponde a la segunda prueba de navegador.

```sh
python3 -B build_console.py
node UTests/test_console_web_smoke.cjs build/console.html
python3 -B UTests/check_matrix_generator.py
```

## Historial de cuatro políticas

La sección `t01_t02.history_four` del archivo histórico conserva los siete
PID de la sonda, la semilla, las 47 recetas, el total de estados cotejados
y ambos casos dirigidos. Compila primero los drivers nativos de la suite.
La regresión compara el STOP y el horizonte con el recorrido literal en ambos
motores.

```sh
python3 -B -m unittest -v UTests.test_l0_history_four_native.HistoryFourNative.test_history_keys_after_one_or_many_turns_match_literal_passes
```

## Envolvente monomial

Con el driver `test_finite_returns_monomial` de la suite disponible, estos
casos comparan el mínimo racional y la ejecución de programas completos.
La rama base `d46e7f7` precede a las dos regresiones. Para comparar su
resultado usa, en otra copia de esa base, los ficheros de prueba
`UTests/test_finite_returns.py` y `Codepp/Testing/test_finite_returns_monomial.cpp`
de `d4bfa4e`. Recompila el driver con el motor de esa copia.

```sh
python3 -B -m unittest -v \
    UTests.test_finite_returns.FiniteReturns.test_monomial_envelope_keeps_the_minimum_after_integer_ties \
    UTests.test_finite_returns_cpp.MonomialGMP.test_integer_curves_full_readers_and_huge_t
```

El [archivo histórico](evidencia_mantenimiento_v6_t01_t02.json) conserva el
comando íntegro y la salida de la sonda racional en
`t01_t02.monomial_rational_oracle`, con semilla 2026112002. La prueba
dirigida de Python recorre los empates construidos de forma explícita.

## Reconocimiento monomial

La sonda histórica de reconocimiento publicó el recuento de palabras
candidatas y admitidas, fases, entradas y valores cotejados en
`t01_t02.monomial_public_corpus` del
[archivo histórico](evidencia_mantenimiento_v6_t01_t02.json). El caso GMP de
la sección anterior conserva el control reproducible sobre programas
completos. Sus fixtures se generan en
[el banco de retornos finitos](../UTests/test_finite_returns_crosscheck.py).

## Diagonales SQLite de rango uno

El control original del fallo se conserva en `t01_t02.rank_one_sqlite_control`.
Tras compilar los binarios nativos con SQLite, los tres casos siguientes
comprueban la reapertura cruzada, los registros inválidos y la representación
de coeficientes creados en Python.

```sh
python3 -B -m unittest -v \
    UTests.test_d0_sqlite.SQLiteD0Tests.test_rank_one_diagonal_scalar_survives_cross_engine_recovery \
    UTests.test_d0_sqlite.SQLiteD0Tests.test_rank_one_diagonal_scalar_rejects_invalid_records \
    UTests.test_d0_sqlite.SQLiteD0Tests.test_python_rank_one_diagonal_keeps_its_vector_format
```

## Recuento de una proyección descartada

La prueba con GMP comprueba el STOP literal y el perfil repetido tras
aprender una proyección descartada. La sección `t01_t02.test_summaries`
conserva el resultado del control de base `t12-f05-base.log`.

```sh
python3 -B -m unittest -v UTests.test_native_recovery.NativeRecoveryTests.test_memory_profile_counts_a_rejected_stop_projection
```

## Suite de Windows

Con [las dependencias de Windows](../README.md#comprobar), registra el
perfil completo y las huellas de los binarios que queden tras ejecutarlo.
`v6.windows_manifest` conserva el manifiesto original. Los resúmenes de
v6 y T01–T02 están en `v6.test_summaries` y `t01_t02.test_summaries`.

```powershell
python -B record_validation.py --artifact build/d0.exe --artifact build/pid.exe --artifact build/sqlite3.dll build/evidence/windows-corrected.json -- pwsh -NoProfile -File check.ps1 -SqliteProfile corrected -NativeJobs 2 -Timings
```

## ASan en Windows

La pasada completa histórica de ASan usó SQLite normal. La comprobación
dirigida se repite desde el mismo perfil de compilación e indica al runner
qué ejecutables usar. Para el primer mandato, el log conserva tiempos,
omisiones y los diagnósticos de los subprocesos.

```powershell
python -B record_validation.py --artifact build/msvc-asan-sqlite-normal/d0.exe build/evidence/windows-asan-normal.json -- pwsh -NoProfile -File check.ps1 -SqliteProfile normal -Sanitize -Timings
$env:PID_TEST_NATIVE_DIR = (Resolve-Path build/msvc-asan-sqlite-normal).Path
$env:PID_TEST_SANITIZED = '1'
$env:ASAN_OPTIONS = 'halt_on_error=1'
python -B record_validation.py --artifact build/msvc-asan-sqlite-normal/d0.exe build/evidence/windows-asan-directed.json -- python -B -m unittest -v UTests.test_native_recovery.NativeRecoveryTests.test_memory_profile_counts_a_rejected_stop_projection UTests.test_d0_sqlite UTests.test_l0_history_four_native UTests.test_finite_returns
```

## Comprobación dirigida en Linux

Con GCC, GNU Make, GMP y SQLite de desarrollo y las dependencias de Python 3
instaladas, el perfil original compila cuatro ejecutables y ejecuta los ocho
casos siguientes. `t01_t02.linux_sources` conserva las 477 huellas del árbol
validado y la huella del diff. La prueba compara resultados y el recuento de
operaciones. Los tiempos corresponden al Alpine histórico.

```sh
PYTHON=${PYTHON:-python3}
make -j2 CXXFLAGS="-std=c++17 -O0 -g0" CFLAGS="-std=c99 -O1 -g0" \
    build/test_finite_returns_monomial build/test_l0_generic build/d0 build/console
"$PYTHON" -B -m unittest -v \
    UTests.test_l0_history_four_native.HistoryFourNative.test_history_keys_after_one_or_many_turns_match_literal_passes \
    UTests.test_finite_returns.FiniteReturns.test_monomial_envelope_keeps_the_minimum_after_integer_ties \
    UTests.test_finite_returns_cpp.MonomialGMP.test_integer_curves_full_readers_and_huge_t \
    UTests.test_d0_sqlite.SQLiteD0Tests.test_python_rank_one_diagonal_keeps_its_vector_format \
    UTests.test_d0_sqlite.SQLiteD0Tests.test_rank_one_diagonal_scalar_survives_cross_engine_recovery \
    UTests.test_d0_sqlite.SQLiteD0Tests.test_rank_one_diagonal_scalar_rejects_invalid_records \
    UTests.test_native_recovery.NativeRecoveryTests.test_memory_profile_counts_a_rejected_stop_projection \
    UTests.test_native_recovery.NativeRecoveryTests.test_memory_profile_counts_activity_without_counting_its_shared_graph_twice
```

## Diferenciales largos

Compila la suite con SQLite corregida y usa el mismo runtime en Python y
GMP. El bloque del [informe v6](MANTENIMIENTO_V6.md#reproducción-y-siguiente-medición)
activa esa SQLite en la sesión de PowerShell. Estos bancos salen con error
si falta el ejecutable nativo. Las salidas históricas están resumidas por
nombre en el [archivo histórico](evidencia_mantenimiento_v6_t01_t02.json).

```sh
python3 -B UTests/test_pid_differential.py --mode long --require-native
python3 -B UTests/test_d0_protocol.py --mode long --require-native
```
