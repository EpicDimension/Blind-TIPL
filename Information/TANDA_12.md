# T12 Memoria al reabrir y coste del checkpoint

20 de noviembre de 2026 · La comparación usó T07 (`39fb522` en la sesión, `40dffd0` en el historial integrado). T12 se integró en `45f295e`.

GMP verifica cada arista dispersa del slot 101 contra la matriz persistida y sus filas de débito. Conserva la representación dispersa al reabrir. Los bloques del slot 103 materializan los operadores que necesitan y vuelven a comprobar la composición exacta. Se conservó el formato SQLite. Se comprobó la escritura cruzada y se compararon los estados y el primer STOP para carga completa y selectiva, tanto en bases guardadas por GMP como en las reescritas por Python. [Regresión en T07](EVIDENCIA_TANDAS_08_10_12_14.md#t12-regression-base) · [Comparación A/B](EVIDENCIA_TANDAS_08_10_12_14.md#t12-restore-paired-runtime)

| Escritor de la base y caso | Bytes retenidos al reabrir, T07 → T12 | Mediana de carga completa, T07 → T12 | Mediana de carga selectiva, T07 → T12 |
| --- | ---: | ---: | ---: |
| GMP, 133 variables y cuatro aristas | 1.517.748 → 350.356 (−76,9 %) | 4,43 → 3,93 ms | 5,16 → 4,51 ms |
| GMP, 42 variables, 42 aristas y tres bloques | 3.575.230 → 3.544.318 (−0,9 %) | 6,16 → 6,18 ms | 7,22 → 7,30 ms |
| Python, reescritura del caso de 133 variables | 2.408.218 → 2.408.458 | 5,43 → 5,28 ms | 6,23 → 6,09 ms |
| Python, reescritura del caso de 42 variables | 4.635.882 → 4.635.986 | 7,63 → 7,81 ms | 9,20 → 9,35 ms |

Los dos ejecutables GMP hicieron 41 cargas alternadas por ruta con los mismos archivos y bibliotecas. En las filas «Python», Python reescribió la base antes de la medición. En el caso GMP de 133 variables, aprender y guardar retuvo 352.654 bytes en ambos puntos. Los primeros STOP fueron 4 y 259. Pasaron 67 pruebas dirigidas de recursos y 56 de SQLite y reducciones. Las cifras de memoria corresponden a la memoria retenida que contabiliza el motor. [Recursos](EVIDENCIA_TANDAS_08_10_12_14.md#t12-directed) · [SQLite y reducciones](EVIDENCIA_TANDAS_08_10_12_14.md#t12-sqlite-reductions)

Al repetir el guion histórico para T22 se comprobó cómo se crearon las dos bases escritas por Python. El selector `programs=(pid,)` buscaba la raíz en la numeración sin límites. La raíz guardada pertenecía a L0 (`max_depth=0`). El posterior `analyze(pid, L0)` volvía a preparar el programa. En el caso de 42 variables, GMP guardó 42 aristas y tres bloques, y la reescritura de Python guardó 74 aristas y 14 bloques. La comparación entre T07 y T12 dentro de cada fila usa el mismo archivo. Para medir la reutilización de la raíz L0 en Python, seleccionar `programs=((pid, L0),)` y comprobar que la raíz está presente antes de evaluar. [Receta y resultados del lector Python](PLAN_PULIDO_V8.md)

La sonda del checkpoint tomó 21 muestras por modo y lote en la versión T07. La mediana de COMMIT fue 6,48–6,56 ms en DELETE y 1,85–1,94 ms en WAL. La adquisición y preparación ocuparon 0,08–0,16 ms, las sentencias fuera de BEGIN y COMMIT 0,03–0,61 ms y la codificación y el hash 0–0,33 ms. Se conservó la política de transacciones y el modo de journal. La optimización equivalente del motor Python queda como candidato independiente. [Perfil del checkpoint](EVIDENCIA_TANDAS_08_10_12_14.md#t12-checkpoint-profile-t07)

El trabajo tras incorporar las dependencias ocupó unos nueve minutos de reloj. Las reproducciones iniciales se hicieron en paralelo con las otras tandas.

## Comprobación desde el repositorio

En Windows, con Visual Studio y las dependencias GMP instaladas, se puede construir el motor y ejecutar la regresión pública que compara estado y primer STOP al guardar en GMP, reabrir en ambos motores y volver a cargar la reescritura de Python. En Linux se puede preparar el ejecutable con `make build/d0`. Las medianas de la tabla proceden de las sondas de la sesión, cuyos comandos y resultados figuran en el manifiesto. [Regresión cruzada](../UTests/test_resource_cpp_routes.py) · [Construcción](../build.ps1)

```text
pwsh -NoProfile -File build.ps1 -D0
python -B -m unittest -v UTests.test_resource_cpp_routes.NativeResourceRoutes.test_wide_short_resource_edges_stay_sparse_and_reopen_across_engines
```
