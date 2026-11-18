# Censo L0 de 64 bits tras los cuatro grupos

El recuento de la tanda siguiente parte del residuo de este informe. [Censo actualizado](CENSUS64_NEXT_BATCH.md)

El intervalo censado abarca los últimos 33.554.432 PID L0 de 64 bits, desde `18446744073675997184` hasta `18446744073709551616` excluido. Después del calendario lineal y el historial de dos políticas quedaban **78.619 PID** fuera de la unión entre aceleración estática y decisión global de primer cero. Cada firma del residuo contiene una sola palabra pendiente. El recuento usa el número de PID de cada palabra. [Censo original](CENSUS64_REPORT.txt) · [Calendario lineal](L0_LINEAR_REPORT.md)

| Ruta | PID adicionales sin duplicados | Residuo acumulado |
|---|---:|---:|
| Potencial estricto por instrucción | 8.959 | 69.660 |
| Potencial débil sobre el núcleo | 2.604 | 67.056 |
| Calendario cuadrático | 3.399 | 63.657 |
| Primer cero con crecimiento geométrico terminal | 6.365 | **57.292** |
| Total nuevo | **21.327** | |

El calendario cuadrático admite 3.934 PID del residuo anterior y 535 ya cuentan en los potenciales. La ruta geométrica admite 6.524 PID y 159 también tienen potencial. Entre ellos hay **284** casos cuyos grafos combinan lectores cuadráticos y ciclos geométricos terminales. El análisis anterior había agrupado esos casos con los lectores sin certificar. De los 284, 265 son adicionales a los potenciales y elevan la última fila de 6.100 a 6.365 PID.

La unión de garantías alcanza el **99,8293 %** del intervalo. El calendario cuadrático certifica el estado completo y la fecha. Los potenciales amplían la decisión global y el estricto permite reutilizar el calendario existente en el sufijo. La ruta geométrica terminal certifica fechas. El recuento de todas las aceleraciones de estado completo en el intervalo sigue siendo un eje separado.

## Residuo

| Motivo | PID |
|---|---:|
| Ramificación recurrente tras el historial de dos políticas | 24.537 |
| Lectores sin certificar | 21.780 |
| Crecimiento geométrico con posibles cruces entre componentes | 9.424 |
| Análisis diferido por presupuesto | 1.551 |
| Total | **57.292** |

Quedan 49.284 PID con entre dos y cuatro deltas. El desglose por número de deltas es 4.576 de uno, 16.358 de dos, 20.413 de tres, 12.513 de cuatro, 3.326 de cinco y 106 de seis.

## Verificación y reproducción

Se repitió la búsqueda de potenciales para los 78.606 WordID del residuo en Python y GMP. La búsqueda recibió las instrucciones y el ancho de cada palabra. Los testigos históricos se usaron para cotejar la clasificación. La admisión de grafos usa un plan y un `Ledger` nuevos por palabra con el presupuesto predeterminado. GMP comprobó todo el residuo. Python comprobó 36.182 PID, incluidos todos los grupos candidatos, los lectores sin certificar, todos los diferidos por presupuesto y controles de las clases ramificada y geométrica con cruces. Estas dos últimas clases conservan las aristas del grafo anterior. El requisito de componente terminal excluye los cruces posibles y el requisito de ciclos simples excluye las ramificaciones recurrentes.

Un intérprete independiente de las instrucciones originales comprobó 19.679 consultas de los potenciales por motor, sobre 256 palabras. También comprobó 26.522 consultas de los calendarios extendidos por motor, sobre 120 palabras, incluidas 24 mixtas. Se contrastaron las fechas acotadas y sin horizonte y el estado completo donde la ruta lo certifica. Las versiones optimizadas volvieron a admitir las 284 palabras mixtas y 94 palabras adicionales escogidas entre las recetas de mayor tamaño.

El resultado local por WordID en `build/census64_four_groups_20261110/results_production.sqlite3` conserva los PID de ejemplo como texto. El resumen `summary_production.json` y las huellas de ejecución registran el alcance de cada lote. En la misma carpeta, el orquestador histórico `run_census.py` abre el censo en modo inmutable y guarda los bloques de forma reanudable. El [índice de evidencias](EVIDENCIAS.md) distingue estos artefactos locales de las fuentes versionadas.
