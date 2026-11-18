# Seguimiento de D0 y jerarquía

Rama `codex/follow-up-hierarquia`, desde `68ea48011f45f24bf35625cb67698e265820eb0c`. Los cambios conservan la numeración `pid-tree-v1` y el formato SQLite. Las muestras por ronda y los prototipos descartados quedan bajo `build/` en este worktree.

## Prioridad inicial. Cola GMP de ancho 128 y T16

En 15 rondas de pared, dos ejecuciones del mismo binario de referencia dieron un p95 de estado con STOP de 1,965 y 1,901 µs. El integrado dio 2,029 µs. El control contiene 14 consultas, por lo que el p95 es su máximo. La consulta más lenta pide STOP sobre un componente con máscara inicial `0x2`, responde NEVER y ejecuta 16 pasos efectivos. El gasto se concentra en construir el estado.

El banco de ciclos fijó un núcleo y efectuó 13 rondas, seis réplicas y 640 llamadas consecutivas por consulta. El p95 integrado quedó dentro de la variación observada en las dos referencias o por debajo. No se modificó la ruta por esta medición.

| GMP, p95 en ciclos | Base A0 | Base A1 | Solo claves | Solo escritura combinada | Integrado |
| --- | ---: | ---: | ---: | ---: | ---: |
| Estado | 7.929 | 7.868 | 7.807 | 8.102 | 7.817 |
| Estado con STOP | 10.058 | 9.921 | 9.872 | 9.995 | 9.837 |
| Fecha acotada | 3.603 | 3.597 | 3.520 | 3.470 | 3.486 |
| Fecha global | 1.563 | 1.564 | 1.552 | 1.360 | 1.559 |

El lote de 120 PID T1 mantuvo la mejora anterior en estado con STOP, de 2,260–2,292 a 0,995 µs de p95 en las mismas rondas de pared.

## Decisiones por candidato

| ID | Resultado y decisión |
| --- | --- |
| **13** | GMP escribe directamente el estado para recetas D0 completas y agrupadas, de ancho hasta 16 y T1. Reutiliza el núcleo usado por el estado con STOP y conserva el cálculo habitual para matrices presentes, máscaras vacías y grupos que comparten handle. En 120 PID, el p95 del estado pasa de 6.965–7.185 a 2.172 ciclos. La media por ronda pasa de 2.177–2.313 a 1.210 ciclos. Pasaron la secuencia GMP→Python→GMP y el replay caliente sin nuevos sucesores o estados simbólicos. Los controles T16 quedan fuera del despacho. Commit `03396e8`. |
| **15** | Python conserva el presupuesto y las mismas pruebas de inclusión, con salida temprana sin generador en la primera consulta. El CRT frío pasó de 136.300 a 123.704 ciclos. Las admisiones anchas pasaron de 256.597 a 243.155 ciclos, con +0,75 % caliente, memoria y aprendizaje idénticos. Se contrastaron 7.560 fechas por variante. Los límites de cardinalidad perdieron certificados de período 3–4, aprendieron 62–84 sucesores adicionales y empeoraron la serie entre 8× y 10×. Integrado Python en `df38198`. Queda fuera el candidato GMP, con CRT ancho de 29.093/28.811 ciclos en A/A y 29.187 en A/B. |
| **16** | Banco común de la API pública para estado, combinado y fecha acotada. Usa un motor recién cocinado por consulta y modo, y mide cocina, primera llamada y repeticiones. El driver C++ toma tiempos alrededor de las llamadas GMP y comprueba los resultados fuera de ese intervalo. El modo RAM se ejecuta aparte y distingue bytes retenidos de pico trazado Python. Lee el mismo corpus de STOP por instrucción y vuelve a calcular el oráculo sobre la raíz, además de informar de cambios de NEVER entre drivers. Commits `a3adc01` y `c1aec4e`. |
| **17** | Python reutiliza coordenadas y cabecera cuando la receta ya prueba que el mapa del padre es identidad. La navegación caliente de 512 niveles pasa de 27,51 a 3,18 M ciclos en la cadena normal de guarda compartida, de 41,82 a 2,22 M con guardas distintas y de 20,17 a 3,03 M en la cadena privada. Pasaron un mapa de hijo permutado, un padre con mapa proyectado y reapertura cruzada con STOP cerca de 2^96. Se integra la ruta identidad en `4761e5e`. |
| **18** | GMP comparte las magnitudes repetidas en potencias cúbicas inmutables. Se detectan con igualdad de las celdas de I, A y A². Se conserva el primer acierto. Nueve T cercanos a 8.192 reducen memoria retenida de 121.993 a 96.361 B y de 81.316 a 68.276 B. La mediana caliente de pared queda en 0,871× y 1,004×, con p95 de 0,809× y 1,041× respectivamente. El programa recibe copias mutables independientes. Se probó escritura incremental, reapertura completa y selectiva, mismos bytes lógicos de las potencias conservadas y ambos modos de SQLite. La reapertura conserva la referencia densa de potencias explícitas que también son cuadrados. La sonda dirigida midió 6.597 B en base, 7.145 B en el piloto y 6.597 B con la corrección. Se aplica el alias a potencias nuevas y a las reconstruidas desde coeficientes. Commits `edbeaec`, `a7e7211`, `1ab9613` y `1cb38b6`. |
| **19** | Índice compacto compartido por activación, productores, consumidores y cierre de STOP. En 809 casos el primer STOP DAG gana 11,9 % y la RAM mediana pasa de 13.776 a 13.291 B. En los aleatorios anchos de 128/256 el primer STOP mejora 15,2/17,7 %. La incidencia sirve a un único destino de consulta en 7.290 de 7.734 planes observados. La variante acotada conserva parte de la mejora de STOP, pero sube 7,0 % en caliente en el control de estado ancho 96 frente a +0,8 % A/A y pierde el ahorro de RAM de ese control. Queda fuera. Las tres variantes se conservan como pilotos. |
| **20** | GMP recorre las filas activas al construir potencias binomiales unipotentes, en el rango previo de 12–64 coordenadas con horizonte superior a 64 bits. Se conservan `mpz_bin_ui`, comprobaciones de límite y caché. En 16 bancos, la primera potencia cuesta 0,687–0,921× y las series de exponentes nuevos 0,649–0,926×. El pico se mantuvo y las consultas residentes quedaron dentro del ruido. Pasaron 168 potencias y 336 aplicaciones frente a oráculo independiente. El piloto de recurrencia para binomiales se dejó aparte. Commit `6b039e7`. |

## Verificación

El banco integrado anterior al último cambio de carga SQLite ejecutó 1.456 consultas con 26.208 muestras de estado, combinado o fecha, entre Python y los dos drivers GMP. Después del ajuste, el mismo corpus volvió a pasar con 13.104 muestras, incluidos los 408 NEVER conservados. La suite anterior al ajuste ejecutó 1.100 pruebas, con 1.096 aprobadas y cuatro omitidas. Las dos pruebas WAL FULL omitidas pasaron con SQLite 3.54.1 cargada explícitamente en Python, dentro de un lote focal de 46. Las otras dos requieren pseudoterminal POSIX. El motor GMP final pasó 67 pruebas dirigidas incluidas las dos matrices SQLite compartidas, y un lote de consola, STOP y SQLite con 67 aprobadas y las cuatro omisiones de entorno. También se recompiló y pasó el binario nativo de propiedad de matrices. La numeración se volvió a cotejar con los oráculos históricos Final y Virtual.

## Siguientes experimentos

1. Medir vistas canónicas en primera navegación profunda. Tras reutilizar el mapa identidad, la reserva transitoria caliente en las cadenas de profundidad 512 es de 2,9–4,9 kB. El ahorro potencial de la vista está en los 16,28–30,74 MB retenidos tras navegar por primera vez. Construir la vista sin materializar la cinta del hijo y volver a medir.
2. Probar incidencia compacta temporal solo para el cierre de STOP. El piloto compartido redujo CPU y memoria en fecha, y la variante acotada conservó un coste caliente visible en uno de los controles anidados. Medir el temporal separado sin alterar el estado.
3. Perfilar el grafo Booleano tras un rechazo CRT. El primer rechazo GMP cuesta unos 29.000 ciclos en el control ancho, frente a 1,28–1,34 millones por consulta en la serie de fechas tardías con 4.299 sucesores aprendidos. Comparar reutilización de prefijos frente a compactación del grafo, con ciclos cortos como control.

## Reproducción

```powershell
./build.ps1 -BenchmarkPublic
python -B benchmark_public.py --driver build/benchmark-public.exe --rounds 3 --repeats 64 --memory --output build/public.json
```

Para una comparación, pasar primero el `--driver` de referencia y después el candidato. `--fixtures` admite el corpus de STOP por instrucción y `--preserve-never` exige conservar las pruebas NEVER del primer binario.

- `build/follow-wide/REPORT.md`, incluidos los datos de los controles 8 y 128, los 120 PID T1 y los rechazos ancestrales.
- `build/follow-public/mapped-cycles.json`, `build/follow-public/paired-stop-smoke.json`, `build/follow-public/holdout-final.json` (RAM) y `build/follow-public/holdout-corrected.json`.
- `build/follow-hierarchy/navigation-ab.json`.
- `build/follow-hierarchy/RESULTADOS-MAPAS.md` y `build/follow-hierarchy/RESULTADOS-INCIDENCIAS.md`.
- `build/follow-powers/NOTES.md`, con A/A, A/B, memoria y artefactos de reapertura.
