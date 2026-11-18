# Tanda C de L0

Base común `68ea48011f45f24bf35625cb67698e265820eb0c`. El cambio GMP está
en `a86955b525b59ab4ac0e70990fd66f95df8062a8`.

## #10. STOP por instrucción

La proyección amplia calcula un cierre de frontera por recorrido inverso de
los PC. Conserva ambos operandos del delta y todas las guardas retenidas.
Después de un borrado unario sin guarda solo necesita la cantidad anterior si
la recibe un destino vivo. Los temporales fuera de la frontera empiezan a
cero. Si el lector proyectado devuelve `UP_TO`, se ejecuta el original
desde el estado inicial y con el horizonte original.

El piloto Python llegó a acelerar 10,2 veces la mediana caliente de entradas
variadas en ocho lectores dirigidos. Solo uno de 40 lectores estructuralmente
nuevos de la muestra reservada alcanzó el evaluador proyectado. En las
primeras 1.736 consultas ordenadas y 480 consultas adversarias con reapertura
se conservaron los `NEVER`. Un banco adaptativo posterior con 760 consultas y
280 horizontes de 16.384 a 65.536 descubrió cuatro pérdidas. En tres PID
(`18446744073681062050`, `18446744073683148081`, `18446744073690868416`),
un resultado adelantado dejó sin activar el reintento dinámico del original.
Una consulta posterior pasó de `NEVER` a `UP_TO`. La precedencia de planes
residentes no corrige ese caso. El piloto queda en
`build/follow-stop/python-stop-projection.patch`, con los testigos completos
en `build/follow-stop/large-sequence.json`.

GMP ensayó un segundo solver genérico y una cinta de hasta tres pasadas con
repetición exacta de frontera. La segunda mejoró de 3,130 a 0,783 µs en el
lote dirigido de fechas variadas. Conservó todas las respuestas `FOUND` y
`NEVER` de base en 760 consultas adaptativas y 1.584 con calentamiento.
Demostró 84 `NEVER` adicionales en las últimas. Compartía el riesgo de
omitir trabajo que alimenta el aprendizaje futuro. Se conserva como parche
en `build/follow-integration/native-stop-short.patch`.

### Cambio integrado en GMP

Un bit del indicador de consumo registra que una transferencia unaria
incondicional vacía la variable y ningún destino posterior la repone.
Nuevas restas pueden mantenerla a cero. Si el motor llega a su rama de
primera pasada literal, puede devolver el mismo `FOUND(1)` antes de copiar
el estado. Se ejecutan primero los lectores residentes y la decisión de
sondear la vía dinámica, en el orden que ya tenían. El atajo no crea ni
modifica certificados, regiones, calendarios o hechos SQLite. La marca
estructural usa el mismo byte por variable y se reconstruye con el programa
al reabrir. La numeración y el formato persistido se conservan.

Siete pares intercalados de medición GMP, con reloj nativo y sin JSON en la
región cronometrada. Los números son ns por consulta, salvo cocción. Los
admitidos de la tabla cumplen el corte estructural. El despacho todavía
requiere que la consulta llegue a la primera pasada literal.

| Banco reservado | Mediana anterior | Mediana nueva | P95 anterior | P95 nuevo |
| --- | ---: | ---: | ---: | ---: |
| Admitido, fecha variada | 665 ns | 317 ns | 848 ns | 427 ns |
| Admitido, fecha fija | 566 ns | 284 ns | 845 ns | 404 ns |
| Admitido, primera fecha | 5.700 ns | 5.500 ns | 10.900 ns | 9.600 ns |
| Admitido, cocción de raíz | 34,3 µs | 32,9 µs | 56,6 µs | 52,0 µs |
| Control, fecha variada | 2.054 ns | 2.041 ns | 11.994 ns | 12.041 ns |
| Control, fecha fija | 1.353 ns | 1.336 ns | 7.335 ns | 7.025 ns |

Las 6.540 lecturas pareadas conservaron todos los estados de STOP. Se
contrastaron también 1.832 resultados de estado y 1.832 resultados de
estado con STOP por motor contra el intérprete literal, y 18 bases en la
secuencia Python → GMP → Python. La prueba rastreada incluye una reposición
posterior que invalida el atajo y magnitudes superiores a 64 bits.

En Python, la variante estática equivalente pasó de 3,75 a 2,93 µs en
caliente en 36 lectores. El constructor se encareció un 10–15 % y el p95 de
primera consulta de controles subió de 89,7 a 101,6 µs. Queda como piloto en
`build/follow-stop/python-stop-last-writer.patch`.

## Otros candidatos

| ID | Resultado | Decisión |
| --- | --- | --- |
| #8, lector residente de STOP | El recorrido sin mutaciones de la hoja con relojes resolvió 4 de 1.440 consultas reservadas, dos con un nuevo `NEVER`. | Piloto. El coste del intento general se pagaría en demasiados rechazos. |
| #7, memo de rechazos concluyentes | En 32 palabras conservó Work, pico relativo, resultados, Ledger y el primer `Deferred`. En tres pares, la cohorte residual pasó de 315 a 292 ms y la costosa de 4.933 a 5.239 ms. | Piloto. La cola fría no mejora. |
| #12, cinta reducida | Entre 3.992 PID, el corte completo conserva una cinta de menor ancho en 69 y elimina filas en 70 frente a la proyección de control. El replay reprodujo 23.360 estados. | Piloto. La comparación inicial perdió en cocción y p95 caliente. La comparación corregida con la proyección actual verificó 64 casos y no se cronometró. |
| #11, reloj autónomo | 56 cortes por guarda y 161 emisores finitos D0, más 381 controladores irreponibles D1. En el grupo D0 emisor la fecha caliente pasó de 2,356 a 1,094 µs y el combinado de 240,7 a 54,7 µs. El estado caliente pasó de 16,0 a 26,6 µs. | Piloto. Aislar fecha y medir admisión. |
| #14, fases en una SCC | En la entrada reservada del WordID `339108`, la API y el piloto devolvieron `UP_TO` a 16.385. El piloto pasó de 402 pasadas literales a 107, más 220 PC reproducidos y 293 comprobaciones de lector. El motor actual ya cubre casi todos los demás saltos largos del piloto. | Piloto. Falta una ganancia de pared que justifique el coste de nominación. |

Los prototipos, muestras y datos originales están en `build/follow-stop`
(#8, #10 y fixtures #16), `build/follow-control` (#7 y #14),
`build/follow-cascade` (#11 y #12) y `build/follow-integration` (GMP).
Los recuentos de admisión corresponden a lectores o entradas. No se añaden
PID de cobertura universal al censo.

## Siguientes mediciones

1. Aislar la fecha de las cascadas con emisión D0 y medir el rechazo y la
   conservación de `NEVER` en secuencias. Ya hay un ahorro dirigido y un
   límite de una pasada exacta para agotar el controlador.
2. Reutilizar información estructural del programa para el borrado en
   Python si puede obtenerse sin encarecer el constructor. Mantener el
   punto de despacho de la prueba GMP.
3. Volver a #14 solo con un grupo de entradas donde el sondeo de producción
   siga ejecutando muchas pasadas y el bloque se valide con pocos PC.
