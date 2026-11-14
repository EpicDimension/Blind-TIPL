# Índice de evidencias

Los comandos se ejecutan desde la raíz del checkout. Los ficheros escritos en
`build/` son resultados locales. Las tablas distinguen las pruebas que se
pueden regenerar de los informes que resumen una exploración anterior.

## Contrato vigente y pruebas reproducibles

| Área | Fuente versionada | Reproducción |
| --- | --- | --- |
| Numeración, traducción y cierres | [Formato](FORMAT.md), [codec Python](test_codec.py), [codec C](test_c.py) | `./check.ps1` o `make check-d0`. `python -B check_enumeration.py --count 100000` verifica el alfabeto reducido independiente. Las comparaciones directas con Final y Virtual requieren sus checkouts adyacentes. |
| D0 y L0, estados y fechas | [Motor D0](D0.md), [mapa L0](L0_TOTAL.md), [oráculo literal L0](test_l0_total_regression.py) | La suite ejecuta estados, fechas de primer cero y STOP. Para separar cocción y consultas calientes, utiliza [el banco público](benchmark_public.py) con [su driver GMP](benchmark_public.cpp). |
| Retornos finitos y FIR | [Métodos](FINITE_RETURNS.md), [banco reproducible](test_finite_returns_crosscheck.py) | El banco se ejecuta con la suite. Dos de sus tres drivers usan fixtures regenerados. `python -B test_finite_returns_crosscheck.py --fixtures-only --output-dir build/finite_returns_fixtures` guarda una copia para consultas manuales. |
| Jerarquía | [Métodos](HIERARCHY.md), [oráculo literal](test_hierarchy.py), [fechas y saturación](test_hierarchy_stop_dag.py) | La suite coteja estado, STOP y fechas, incluida la proyección con caché llena. |
| SQLite | [Formato](SQLITE_FORMAT.md), [reapertura](test_sqlite_layers.py), [WAL FULL](test_sqlite_connections.py) | Usa el perfil corregido descrito en [Comprobar](README.md#comprobar) para exigir los contratos WAL en Python y GMP. |
| Comparación diferencial | [Validación](VALIDATION.md#banco-diferencial), [banco diferencial](test_pid_differential.py) | `python -B test_pid_differential.py --mode long --require-native` tras compilar la suite. |
| Protocolo nativo | [Banco de protocolo](test_d0_protocol.py), [perfiles](VALIDATION.md#protocolo-nativo-y-compilador) | `python -B test_d0_protocol.py --mode long --require-native` comprueba sesiones, rechazo de órdenes y reapertura cruzada. |
| Compilador | [Manual](compiler/README.md), [pruebas](test_compiler.py) | La suite valida importaciones y ambos motores. `python -B test_compiler_differential.py --mode long --require-native` contrasta el optimizador con la ejecución literal. |
| Perfiles completos y sanitizadores | [Runner](check_suite.py), [Windows](VALIDATION.md#addresssanitizer-en-windows), [Linux y CI](VALIDATION.md#ci) | `./check.ps1` y `./check.ps1 -Sanitize` ejecutan la suite con binarios separados en Windows. Para ASan y UBSan en Linux, usa las opciones de Clang que recoge Validación. |

## Informes históricos

Un informe histórico conserva sus cifras y las condiciones de medida de su
ronda. Las rutas de `build/` identifican los artefactos que produjo aquel
checkout. Los JSON de resultados conservan las rutas absolutas que se
registraron al ejecutarlos, incluido el nombre que tenía entonces la
carpeta del proyecto. Para reproducirlos, usa las fuentes y ejecuta
los comandos indicados arriba desde la raíz del repositorio.

| Informe | Evidencia versionada | Material local mencionado |
| --- | --- | --- |
| [Estudio de Final, legacy y nuevo](D0_REVIEW.md) | Descripción comparativa, referencias históricas a ficheros y líneas | Fuentes de proyectos hermanos, disponibles por separado. Las líneas citadas corresponden a la revisión de aquel estudio. |
| [Cuatro grupos](CENSUS64_FOUR_GROUPS.md) y [tanda siguiente](CENSUS64_NEXT_BATCH.md) | Resúmenes del censo, [formato del mapa](CENSUS64_FORMAT.txt), [clasificador](census_l0_u64_classify.cpp) | SQLite por WordID, mapas binarios y scripts de orquestación de los censos congelados. |
| [Extensión estructural](L0_STRUCTURAL_EXTENSION.md), [ronda L0](L0_ROUND_RESULTS.md) y [seguimiento L0](L0_FOLLOW_UP_RESULTS.md) | Resultados y criterios de admisión. El banco actual admite corpus compartidos. | Listas congeladas de WordID, drivers de medición y muestras por ronda. |
| [Ronda jerárquica](RESULTADOS_NEXT_HIERARQUIA.md) y [seguimiento](RESULTADOS_FOLLOW_UP_JERARQUIA.md) | Resultados, límites y decisiones por candidato. | Rondas A/A y A/B, overlays y resultados SQLite de cada estudio. |
| [Potencias, STOP y control](TANDA5_RESULTADOS.md) | Cifras y pruebas de la tanda 5. | `control_ab.py`, su cohorte de conos y los bancos históricos compilados. |
| [WAL FULL](WAL_FULL_RESULTS.md) | Cifras y contratos de la primera comparación entre modos. | Binarios, mediciones y sondas de concurrencia de aquella ronda. El runner actual verifica su propio checkpoint cruzado. |
