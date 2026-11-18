# Segunda ampliación del censo L0 de 64 bits

El intervalo contiene los últimos 33.554.432 PID L0 de 64 bits, desde `18446744073675997184` hasta `18446744073709551616` excluido. El punto de partida son los 57.292 PID que seguían pendientes. Corresponden a 57.280 palabras distintas. El recuento usa el peso de cada palabra y adjudica cada PID a la primera ruta que lo admite. [Censo anterior](CENSUS64_FOUR_GROUPS.md)

| Ruta, en orden de prioridad | Afines | Cuadráticos | Solo fecha garantizada | PID nuevos | Residuo acumulado |
|---|---:|---:|---:|---:|---:|
| Cruce temprano con relojes existentes | 0 | 0 | 10.792 | 10.792 | 46.500 |
| Ceros e igualdades invariantes | 1.191 | 62 | 106 | 1.359 | 45.141 |
| Lectores con dos raíces algebraicas | 0 | 0 | 17.361 | 17.361 | 27.780 |
| Historial de tres políticas | 2.440 | 102 | 157 | 2.699 | 25.081 |
| **Total** | **3.631** | **164** | **28.416** | **32.211** | **25.081** |

La cobertura llega al **99,9253 %** del intervalo. La tanda reduce un **56,22 %** el residuo anterior. Las 3.795 admisiones afines o cuadráticas certifican el estado y la fecha. Las otras 28.416 aportan decisión global de primer cero. Para una consulta con horizonte, el motor puede reconstruir el estado mediante la receta y, cuando excede el presupuesto de materialización, conserva la evaluación exacta por la vía general.

La previsión acertó el total. El barrido admitió dos cruces tempranos adicionales. Dejó pendientes dos palabras que combinan un lector de dos raíces con otro ciclo de grado cúbico, que el prototipo aislado había contado. Son los PID `18446744073682004684` y `18446744073702383864`.

| Diagnóstico del censo anterior entre los que siguen pendientes | PID |
|---|---:|
| Ramificación recurrente tras dos políticas | 20.645 |
| Lectores sin certificar | 2.915 |
| Análisis diferido por presupuesto | 1.502 |
| Cruces geométricos | 19 |
| **Total** | **25.081** |

## Comprobación

El barrido exhaustivo usa el evaluador GMP de producción con un `Ledger` nuevo por palabra y los límites predeterminados. El reproductor recibe las filas de cada palabra del censo anterior, lee su SQLite en modo inmutable y guarda bloques reanudables con huellas del binario, GMP y la entrada.

La muestra diferencial estratificada contiene 278 palabras. Se contrastó con un intérprete literal de los PC originales, con horizontes `0`, `1`, `3`, `31` y `257`, todas las variables de terminación y cinco entradas por palabra. Una entrada incluye enteros de más de 64 bits. Cada motor comprobó 69.400 estados completos, 62.450 consultas de primer cero acotadas y 8.084 consultas de primer cero sin horizonte. Coincidieron el rango, el tipo y la profundidad de admisión, así como todas las respuestas globales. Una comprobación adicional de 60 admisiones elegidas por cocción lenta o memoria alta también coincidió. Las pruebas específicas de frontera, horizonte grande, caché y SQLite están en [test_l0_next.py](../UTests/test_l0_next.py).

Pasaron 188 pruebas integradas. Las pruebas nativas dirigidas de las cuatro rutas pasaron AddressSanitizer. El barrido más amplio con AddressSanitizer encontró en Windows y clang un fallo al desenrollar una excepción en `classify_flat_candidate`, reproducido también con el código anterior a esta tanda.

## Cocción y memoria

El barrido GMP tardó 415,5 s con diez trabajadores. Los tiempos de la tabla son por palabra bajo esa carga. Excluyen la construcción del plan genérico, cuya mediana fue de 2,6–2,7 µs. El cargo del `Ledger` mide la memoria de caché reservada. El pico GMP mide la memoria adicional de las cifras de los enteros durante la cocción, sin incluir otros objetos del proceso.

| Ruta | Cocción mediana y p95 (ms) | `Ledger` mediana y máximo (KiB) | Pico GMP mediana y máximo (KiB) |
|---|---:|---:|---:|
| Cruce temprano | 15,93 / 201,00 | 21,5 / 165,0 | 71,0 / 1.429,8 |
| Invariantes | 9,99 / 309,16 | 9,7 / 139,1 | 38,4 / 2.781,8 |
| Dos raíces | 18,66 / 151,87 | 26,0 / 258,0 | 81,1 / 1.939,0 |
| Tres políticas | 45,78 / 558,09 | 23,1 / 128,5 | 112,0 / 1.215,1 |
| Rechazo | 44,80 / 380,41 | 0 / 0 | 80,6 / 2.497,5 |

En Python, `tracemalloc` midió 45 palabras con los módulos precargados. Las medianas de memoria adicional viva después de la recolección fueron 22,2, 19,3, 48,8 y 54,3 KiB, en el orden de la tabla. Las medianas de pico fueron 384, 491, 654 y 582 KiB. Las dos últimas clases tienen dos y tres observaciones. En una medición dirigida del PID `18446744073709082767`, la consulta completa en frío pasó de 110,13 s en el prototipo Python a 29,8 ms cuando el despacho activó la receta geométrica.

La muestra en serie de 105 palabras permite comparar la cocción de ambos motores sin la carga del barrido.

| Ruta | Palabras | GMP cocción mediana y p95 (ms) | Python cocción mediana y p95 (ms) | `Ledger` mediano GMP / Python (KiB) |
|---|---:|---:|---:|---:|
| Cruce temprano | 18 | 15,78 / 135,77 | 20,19 / 246,40 | 24,3 / 37,6 |
| Invariantes | 49 | 12,01 / 246,74 | 22,51 / 258,05 | 12,2 / 23,4 |
| Dos raíces | 8 | 15,51 / 21,86 | 21,66 / 41,84 | 28,5 / 36,4 |
| Tres políticas | 12 | 18,27 / 32,26 | 35,59 / 55,77 | 22,5 / 39,2 |
| Controles sin admisión | 18 | 34,08 / 407,26 | 41,36 / 843,87 | 0 / 0 |

## Consultas en caliente

Se usaron las mismas 105 palabras, una entrada fija por palabra y 25 repeticiones después del calentamiento. El estado completo se midió con `T = 1025`, se comprobó contra el intérprete literal y se comparó por palabra con el motor del commit `48b2250`. Un factor por encima de 1 favorece a la versión nueva. La fecha global se consultó para la primera variable fuente, sin horizonte. Se informa su latencia absoluta porque esa decisión global es la garantía nueva del censo.

| Ruta | Factor mediano de estado GMP | Factor mediano de estado Python | Fecha GMP mediana (µs) | Fecha Python mediana (µs) |
|---|---:|---:|---:|---:|
| Cruce temprano | 1,38× | 1,68× | 1,64 | 10,61 |
| Invariantes | 1,07× | 1,04× | 1,25 | 7,81 |
| Dos raíces | 1,26× | 1,46× | 1,28 | 16,14 |
| Tres políticas | 1,19× | 1,01× | 1,48 | 13,00 |
| Controles sin admisión | 0,98× | 1,00× | | |

Hubo palabras más lentas en las cuatro rutas. Por ejemplo, con invariantes mejoraron 27 de 49 palabras en GMP y 25 de 49 en Python. Las medianas describen esta mezcla de entradas y horizontes.

## Reproducción

Los comandos se ejecutan desde la raíz del repositorio, con el SQLite y las entradas del censo anterior en `build/census64_four_groups_20261110`. El directorio nuevo evita mezclar lotes de compilaciones diferentes.

```powershell
$censo = 'build/census64_next_batch_repeat'
python -B run_census_l0_u64_next.py --output $censo extract
.\build_l0_generic.ps1 -OutputName test-next-release-gmp.exe
python -B run_census_l0_u64_next.py --output $censo scan native build/l0_generic_native/test-next-release-gmp.exe native_release --batch 64 --workers 10
python -B run_census_l0_u64_next.py --output $censo scan native build/l0_generic_native/test-next-release-gmp.exe native_release_audit --reference native_release --sample 12 --checks --batch 5 --workers 4
python -B run_census_l0_u64_next.py --output $censo scan python . python_release_audit --reference native_release --sample 12 --checks --batch 5 --workers 5
python -B run_census_l0_u64_next.py --output $censo summary native_release --compare native_release_audit --compare python_release_audit
```

El SQLite por WordID `build/census64_next_batch/results.sqlite3` conserva los PID de ejemplo como texto. El resumen local `build/census64_next_batch/summary.json` registra las rutas, las medidas y la comparación entre motores. El [reproductor versionado](../run_census_l0_u64_next.py) comprueba la integridad de los lotes antes de actualizar ambos resultados. Sus entradas congeladas están descritas en el [índice de evidencias](EVIDENCIAS.md).
