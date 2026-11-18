# Ronda de optimización D0 y L0

Base exacta `9f228fa174e0b7ee89c85a785c3532d73e19904f`. Rama `codex/next-round-l0`. Los bancos nuevos se guardan en el `build/` de este worktree. Los contrastes de estado y STOP usan la cinta original. Las mejoras por entrada o lector no se suman al censo de PID.

## #17. Estado corto con calendario geométrico en GMP

Los calendarios de las etapas 4–6 que ya permitían el bucle empaquetado a T64 para estado sin STOP y entradas de hasta 8 bits lo permiten hasta T128. Conservan los límites de 16 coordenadas y 32 PC, y la comprobación de desbordamiento y respaldo GMP. Las consultas que piden STOP siguen en sus lectores actuales, con sus pruebas de ausencia y fechas exactas.

En 13 PID reales se cotejaron 4.368 estados o consultas STOP con los binarios base y candidato y el intérprete literal, incluyendo 63/64/65/96/128/129, entradas de hasta 128 bits y consultas frías y residentes. En los casos elegibles residentes la mediana mejoró entre 2 y 6,7×. A T96, las medianas de las tres etapas fueron 7.041 → 2.044 ns, 7.476 → 2.436 ns y 7.402 → 1.978 ns. El pico de limbs pasó de 544–636 a 152–192 B en casi todas las celdas. No creció el Ledger en las consultas cortas sobre calendarios residentes. Datos `build/l0-round-integration/short-readers-ab.json`.

## #5 y #18. STOP D0 uniforme y condicionado

Python elimina búsquedas vacías del lector ancestral y acorta el rechazo de prefijos con muchas fuentes. En las cohortes uniformes de 73 PID, la consulta caliente mejoró 1,22–1,23× y la serie de máscaras 1,12–1,15×, con la misma RAM. El primer rechazo CRT pasó de 27,6 a 21,4 µs, con el mismo número de sucesores. GMP ancho usa intersecciones directas de limbs sin duplicar la máscara del lector. La mediana caliente fue 120 → 54 ns, p95 134 → 71 ns y primera serie 231 → 187 ns, con la misma RAM. El núcleo estrecho se dejó como en la base porque el piloto combinado mostró pérdidas.

Python acotado deriva una cota de ancestros de una pasada para el STOP condicionado, después de consultar los hechos de máscara ya aprendidos. Si ningún ancestro superior está presente, obtiene la fecha 1. Si el propio lector se conserva en la cota inferior, prueba NEVER. En los 24 programas admitidos del banco, la primera serie y el tiempo caliente mejoraron 1,63× y el p95 de serie bajó de 5,62 a 4,57 µs. En los rechazos la primera consulta pasó de 14,8 a 17,5 µs, con una serie 1,06× más lenta. El piloto global Python se retiró al pasar el p95 caliente de 1,57 a 2,46 µs. GMP condicionado queda como prototipo. Las cotas se derivan en RAM y la persistencia conserva sus hechos canónicos. Datos y reproducción en `build/l0-round-stop/RESULTADOS.md`.

## #8. Claves estructurales GMP

El índice de filas y hechos compara el contenido exacto tras el hash. El de estados compara PC, fila y hechos en la estructura que ya los posee. Los alias conservan su tripla exacta. El formato de cada registro SQLite sigue siendo el mismo. El orden de emisión de alias de una tabla no ordenada puede cambiar, y la reapertura y el guardado incremental se contrastan aparte.

En anchos de 8 a 128, solo la tripla redujo la RAM 0,8–2,1 %. Al sustituir también las claves de filas y hechos, los bytes retenidos bajaron 7,4–16,7 %. En cinco rondas pareadas el tiempo de primera serie quedó en 0,417–0,910×, el p95 frío en 0,493–0,922× y el p95 caliente en 0,982–1,044×. Coincidieron estados, fechas y recuentos de matrices, hojas y avances. Datos `build/round-guard-keys/keys-ab.json` y `keys-check.json`.

Los seis grupos comprobaron también el guardado incremental. Después del primer checkpoint caliente y después de reabrir y repetir las consultas, cada nuevo checkpoint escribió cero bytes en las tres variantes.

## #9. Potencia binomial fría en GMP

Para matrices de 12–64 variables y T ≥ 2^64, se exige diagonal unitaria y un grafo acíclico con hasta 8n términos fuera de la diagonal. La longitud del camino más largo da el grado de nilpotencia. La expansión con coeficientes binomiales genera la matriz exacta y la monta en el índice habitual de potencias. Se consultan antes las matrices residentes y se mantienen los límites numéricos. SQLite conserva los mismos slots y el lector Python recupera las potencias nuevas.

En matrices dirigidas de ancho 24–64, la mediana de primera consulta pasó de 62,263 ms a 261,2 µs y el p95 caliente de 31,262 a 30,093 µs, con 96–98 % menos memoria retenida. En PID de ancho 12–16, la mediana de primera consulta pasó de 160,5 a 77,25 µs, el p95 caliente de 3,349 a 3,356 µs y la RAM bajó 55–68 %. Los PID de ancho 24/40 que pasan antes por una ruta especializada conservaron su coste y almacenamiento. El banco incluyó T fijo, alternante y variable. Se descartaron los anchos 5/8 tras observar p95 caliente de hasta 1,46×. Se verificó T = 2^64−1 y T = 2^64, ancho 11/12 y 64, reutilización caliente y reapertura cruzada Python y GMP. Datos `build/round-guard-keys/power-ab.json` y `RESULTADOS.md`.

## Pilotos de control

**#13.** Usar la primera pasada real para nominar un testigo de ramificación pasó 1.296 contrastes exactos. El agregado frío difícil pasó de 6.403 a 6.515 µs en estado y de 3.010 a 2.940 µs con STOP. Pico de limbs y Ledger coincidieron. El margen no justificó integrarlo. Evidencia y parche en `build/l0-round-integration/CONTROL_RESULTS.md`.

**#16.** En 210 palabras reales repitieron matriz y formas 28 de 108 pruebas algebraicas, 11 de 24 afín-geométricas y cero de 11 dominantes. De esas repeticiones, 31 fueron negativas exactas y son candidatos a un memo sin conservar relojes. El ahorro potencial incluye hasta 274.290 unidades de Work, contando también positivos. Falta medir el beneficio de pared con el presupuesto original. Se conserva el piloto en `build/l0-round-integration/memo_probe.py`.

**#19.** Un observador nuevo debe consultar primero pruebas exactas de lectores residentes y devolver solo FOUND o NEVER. Tanto el observador proyectado Python como GMP ya reanudan la ruta original desde el mismo estado si obtienen UP_TO. Un Ledger común comparte aritmética, pero no sustituye un NEVER dependiente de la entrada. El piloto temprano de Tanda 5 perdía algunos NEVER en secuencias. Queda como propuesta de lector interno de solo lectura, sin saltarse aprendizaje.

## p95 de estado con STOP exacto en GMP

Sobre los mismos 120 PID D0 de la ronda anterior, la base recompilada reprodujo 1,496 µs de p95 combinado. Se registraron estado, estado con STOP, STOP acotado y fecha exacta por separado, además de tiempo de cocción y bytes. Los dos PID que entraron en la cola tras la ronda anterior tienen dos componentes. Para `293606845989745664973` la fecha sola tomó 160 ns y la consulta combinada 1.496 ns. Para `11370814912314220499871` fueron 28 ns y 1.447 ns. En este grupo domina la construcción del estado multiparte. Datos en `build/l0-round-integration/p95-base.json`, con muestras por PID y ronda.

El primer candidato extrae la ejecución agrupada de `apply_d0` para devolver el vector directamente cuando el caller ya tiene una receta completa y validó los argumentos. En nueve rondas pareadas el p95 combinado bajó de 1,817 a 1,592 µs y la primera serie combinada de 469 a 391 µs. El p50 por PID subió de 368 a 416 ns y la suma caliente de 6,718 a 6,803 ms. En el control repetido de guarda de 64 variables, donde la vía agrupada no se activa, se observaron diferencias similares en estado y fechas. La cocción de los 120 PID fue 886 a 878 µs. Los bytes retenidos de estado y final fueron idénticos, 776.916 y 863.554 B. Datos `build/l0-round-integration/p95-parts.json`. El banco indica un ahorro en la cola con esta descomposición, pendiente de confirmar sin el sobrecoste de despacho observado en el lote completo.

La variante integrada escribe las filas de cada cara dispersa directamente en las coordenadas que posee ese componente. Usa las mismas filas, el mismo selector y el mismo acumulador con límite. Se aplica a recetas D0 completas, con grupos residentes, hasta 16 coordenadas y una pasada efectiva después de determinar la fecha. Las caras con matriz ya cocinada, máscara cero y grupos que comparten un handle conservan su camino. El estado sigue siendo exacto aunque la fecha esté después de T.

| Banco | Cocción | Primera serie de estado y STOP | p50 caliente combinado | p95 caliente combinado |
| --- | ---: | ---: | ---: | ---: |
| 120 PID D0, T1 | 812,1 → 803,3 µs | 356,2 → 334,5 µs | 299,5 → 291 ns | 1.541 → 558 ns |
| D0 condicionado, 8 variables, T16 | 59,5 → 60,7 µs | 22,4 → 22,6 µs | 229,8 → 224,8 ns | 562 → 564,5 ns |
| D0 condicionado, 128 variables, T16 | 276,4 → 273,9 µs | 63,7 → 62,7 µs | 895 → 919,5 ns | 1.156,5 → 1.215 ns |
| D0 condicionado repetido, 64 variables, T1 | 28,6 → 28,6 µs | 51,4 → 51,8 µs | 575,5 → 580 ns | 603 → 606,5 ns |

Las 13 rondas pareadas del lote principal redujeron la suma caliente combinada de 5,447 a 3,827 ms. El p95 de fecha sola pasó de 215 a 221 ns y el de estado solo de 1.567 a 1.529 ns. La RAM retenida y el número de matrices coincidieron en los cuatro bancos. El p95 combinado del control ancho subió 5,1 %, con 0,6 % de subida en la suma caliente. El banco cotejó estados y fechas con el oráculo literal. Datos `build/l0-round-integration/p95-mapped.json`. Se mantiene un solo núcleo de filas, parametrizado por acceso de entrada y destino de salida.

## Pico de asignación

Se midió el máximo simultáneo de bytes pedidos por C++ y por GMP, separado del tiempo de pared. Se excluyen SQLite, los datos de entrada del banco y la reserva del asignador. Las claves estructurales redujeron el pico de la primera serie de 78.828 a 73.904 B en ancho 8, de 1,310 a 1,164 MB en ancho 24 y de 30,528 a 24,702 MB en ancho 128. La potencia binomial de ancho 64 pasó de 36,662 a 0,647 MB con T fijo y de 38,506 a 2,507 MB con T variable. En el lote multiparte, el máximo caliente combinado se mantuvo en 2.320 B. En los tres controles se mantuvo en 3.144, 16.111 y 11.831 B. Datos `build/l0-round-integration/peak-memory.json` y `mapped-peak.json`.

## Verificación de la rama

La compilación de motor y control nativo usó MSVC /O2 y GMP. Pasaron 132 pruebas dirigidas de D0, lectores, estado/STOP, persistencia y checkpoints con los binarios de la rama, y 57 pruebas de reapertura y persistencia con SQLite 3.54.1 en ambos motores. Se ejecutaron además las dos pruebas históricas de numeración contra Final y Virtual y las seis pruebas del controlador del censo. La auditoría independiente del STOP condicionado pasó 22.272 consultas literales, 7.089 resueltas por las cotas nuevas, y comprobó que un nodo o una fecha aprendidos conservan precedencia. El worktree contiene la extracción de la base común en `build/l0-round-base` y las invocaciones A/B en `build/l0-round-integration`.

La suite de descubrimiento registró 1.090 pruebas, sin fallos y con 13 omisiones. Después se ejecutaron con éxito 11 de las omitidas, seis del censo, una de retornos monomiales, dos de topología y dos de WAL/FULL con SQLite 3.54.1. Quedaron las dos que requieren un pseudoterminal POSIX. Pasó asimismo la comprobación del testigo Flat con Clang. Registros `suite.log`, `census-test.log`, `monomial-test.log`, `topology-test.log` y `wal-contract.log`.

## Próximos candidatos

1. Reutilizar negativos exactos de pruebas de ciclo (#16). Hay 31 repeticiones negativas medidas. Empezaría con una caché por consulta de las matrices y formas que ya viven en el informe, más el cargo exacto. Coste estimado 1–2 h para probar y comparar. Es la prioridad de control antes de añadir más heurísticas.
2. Reutilizar las fechas de un lector genérico residente en proyecciones de STOP (#19). Un prototipo tiene que preservar los NEVER aprendidos incluso en secuencias con máscaras repetidas. El testigo 327268 y las 1.280 consultas de Tanda 5 dan un banco de rechazo. Coste estimado 2–3 h.
3. Aplicar la escritura directa a estado solo tras medir un gate de dos componentes. El combinado a T1 redujo 29,7 % de tiempo agregado, mientras el p95 de estado solo bajó 2,4 % sin usar el despacho directo. La ganancia en estado solo es hipótesis. Coste estimado 1 h de A/B, con control de guardas compartidas y grupos de handles iguales.
4. Llevar la cota D0 condicionada a GMP acotado solo cuando pueda pedir un lector ya residente o evitar un recorrido de máscara demostrado. El piloto Python dio 1,63× en admisión y un rechazo frío 18 % más caro. Coste estimado 45–90 min de A/B antes de portar.
5. Afinar el primer rechazo CRT ancho de STOP ancestral con un test local de período. El rechazo Python ya bajó 27,6 a 21,4 µs y aún usa la órbita original. Falta saber si un test barato separa los soportes anchos que sí dan fechas en pocos pasos. Coste estimado 1 h.
6. Repetir la política de potencias por coeficientes en GMP solo si se mide una tasa baja de repetición y se conserva el índice actual. La rama de ancho 24–64 ya da 96–98 % menos RAM en el caso binomial frío. La extensión a otras matrices sigue siendo hipótesis y debe pasar p95 caliente. Coste estimado 2–3 h.
