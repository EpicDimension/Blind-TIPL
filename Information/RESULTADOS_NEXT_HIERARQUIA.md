# Ronda de optimización jerárquica

Base `9f228fa174e0b7ee89c85a785c3532d73e19904f`. Se conserva la numeración `pid-tree-v1` y el formato SQLite. La cinta corta opera en RAM. Las proyecciones STOP desbordadas viven durante una consulta.

## Cambios entregados

**#11 Cinta corta persistible en Python.** Admite consultas T=1 con llamadas bloqueadas, hijos de una fila e hijos planos de varias filas cuyo temporizador vale uno cuando les toca ejecutarse. En este último caso, una fila anterior puede cambiar el temporizador. Si eso impide la admisión, el motor general retoma la entrada original. El criterio evita omitir enlaces canónicos o hechos que el motor general habría aprendido.

| Modo | Mejora en primera consulta admitida | Mejora en caliente | p95 caliente base → candidato |
| --- | ---: | ---: | ---: |
| Pool | 2,97× | 1,36× | 10,09 → 6,80 µs |
| Journal | 2,71× | 1,34× | 10,33 → 7,36 µs |
| SQLite, estructura | 2,38× | 1,36× | 9,91 → 7,05 µs |
| SQLite, hijos | 2,32× | 1,35× | 10,28 → 7,08 µs |
| SQLite, aprendizaje | 2,41× | 1,35× | 10,16 → 7,01 µs |

El A/B de pared contiene 287 peticiones por modo, 73 admitidas y 95 repeticiones en caliente por petición. La mediana en caliente del lote entero mejora entre 0,7% y 1,6%. Su p95 candidato/base varía entre 0,998 y 1,021. En el banco de funcionalidad de 656 consultas se admitieron 272 por modo. El ahorro medio estimado por admisión fue 954 B en Pool y 874 B con Journal. Dos reaperturas por cada modo de SQLite (DELETE y WAL), 528 evaluaciones de estado o STOP en total, más las fechas acotadas. Los enlaces del slot 82 pasaron de 2 a 7 y la última escritura Python fue de cero bytes y cero guardados completos en cada modo. Las mediciones de selección desde SQLite se hicieron por separado.

**#12 Saturación de proyecciones STOP en Python y GMP.** Tras ocupar las 64 entradas, una proyección adicional se ejecuta con un Pool o Engine temporal. Volver al cálculo completo podía forzar un resultado intermedio de tamaño impracticable antes de devolver la fecha. La regresión comprueba el caso de dos hermanos con T=64, 128 y 2^96 y una variante anidada. En 128 repeticiones saturadas, Python conservó 64 proyecciones y ningún Pool temporal sobrevivió a la llamada aun con el recolector cíclico desactivado. Pueden quedar ciclos internos pequeños que el GC recoge. En otras 128 repeticiones con GMP, `retained_bytes()` permaneció en 360.609 B tras calentar la raíz. Este contador estima almacenamiento retenido y excluye la memoria transitoria y RSS.

El replay GMP comparó 915 fechas, comprobó integridad SQLite y reabrió en Python ambos resultados. Conservó los 65 enlaces canónicos de la base. De las 201 consultas que devolvían UP_TO, 50 pasan a NEVER. Los 388 NEVER y las 326 fechas FOUND de la base se conservan.

**#20 Banco PGO.** Se entrega `benchmark_pgo_holdout.py` con una semilla distinta de la de entrenamiento, estados L0 y jerárquicos, STOP dirigido, consultas cerca de 2^96 y reaperturas SQLite. La prueba A/A con el mismo binario pasó. La comparación PGO real queda para los binarios conjuntos de integración.

```powershell
python -B benchmark_pgo_holdout.py build/d0.exe build/d0-pgo.exe --rounds 7 --repeats 64 --output build/pgo-holdout-integrated.json
```

## Pilotos y decisiones

| Candidato | Resultado medido | Decisión |
| --- | --- | --- |
| #12 Separar admisión y límite de trabajo | 4.572 fechas exactas en Python. La variante general más favorable mejoró 3,5% en mediana caliente y empeoró 12,3% en p95 pareado. La sonda literal rápida perdió enlaces canónicos en 19 de los 191 escenarios admitidos. En GMP, la variante general quedó prácticamente neutra en DAG y añadió 6,1% al p95 de primera consulta en el control cíclico. La sonda literal GMP mejoró estratos largos, con mediana DAG global neutra en caliente. | Integrar la corrección de saturación. Mantener el despacho anterior para los demás casos. |
| #14 Promoción de potencias GMP | 4.085 comprobaciones diferenciales. En nueve horizontes distintos cerca de 8192, la promoción Bloom redujo inicialmente la memoria de 121.993 a 26.865 B, pero la primera revisita pasó de 47.073 a 266.072 ciclos y la memoria acabó en 122.009 B. También se probaron T=383/384 y el umbral efectivo T=391/392, con 12 reaperturas cruzadas para Bloom. | Conservar la retención. En ambas familias se encontraron seis coeficientes grandes y cuatro magnitudes únicas. Un siguiente piloto podría compartir los coeficientes exactos y expandirlos con el codec actual. |
| #32 Índices de incidencia | 126 palabras con STOP propietario en el banco congelado. Un modelo de vectores exactos de escritores da 81.216 B de carga estimada frente a 16.922 B con offsets de 32 bits y posiciones de 16 bits. Solo 1 palabra recibió STOP sobre dos coordenadas. En un A/B nativo anterior, el estrato 256/state bajó de 12.753 a 11.568 B retenidos y su mediana caliente permaneció en 2,0 µs. | La nueva cifra es una estimación de geometría, sin medir el heap o la CPU. Evitar un índice persistente exclusivo de STOP. El próximo A/B puede compartirla con consumidores, productores y activación y separar el coste de construirla. |
| #28 Sintaxis canónica profunda | Dos cadenas Python guardadas de 512 llamadas, fuera de la representación privada. Navegar todas retuvo 16,28 y 30,74 MB. La vista con mapas compuestos reproduce los bytes canónicos y estima 9,31–9,40 MB de ahorro de sintaxis. Se verificaron ocho reaperturas SQLite y STOP hasta 2^96+3. El piloto de internar pares ahorra alrededor de 7 MB con velocidad desigual. | Mantener el prototipo aparte. Probar primero el caso identidad del mapa de la API de navegación. La vista completa aún no se probó en GMP. |
| #46 Prueba dinámica de recargas | La ronda anterior midió 8–11% de sobrecoste de rechazo frío y 5–8% caliente. El adelanto con trabajo acotado de esta ronda tampoco garantiza el aprendizaje canónico. | Se mantuvo fuera de la producción y del A/B nuevo. |

## Verificación final

La suite local ejecutó 1.089 pruebas, con 1.085 aprobadas, 4 omitidas y 0 fallos. Las dos pruebas de WAL FULL omitidas en el descubrimiento pasaron al cargar SQLite 3.54.1 en Python. Quedan dos pruebas de historial que requieren un pseudoterminal POSIX. La compilación GMP enlazada a SQLite 3.54.1 superó la reapertura cruzada en WAL y DELETE. La numeración también se contrastó con los oráculos de Final y Virtual.

## Siguientes experimentos

1. Evitar reconstruir el mapa público del hijo si el del padre es identidad. En las dos cadenas profundas con 512 enlaces ya listos, navegar desde la API pública costó 29,59 y 60,64 millones de ciclos, frente a 1,46 y 1,01 millones para consultar los enlaces internos. Antes de introducir vistas para toda la sintaxis conviene comprobar cuánto de esa diferencia se puede eliminar con una condición en la API.
2. Compartir las magnitudes GMP iguales desde el primer cálculo de la potencia. Medir la construcción y el primer acierto, las revisitas con cuatro y nueve exponentes, y la carga completa y selectiva de la representación SQLite existente.
3. Compartir un índice de incidencia entre rutas que ya construyen índices. Medir primero cuántos planes usan dos o más roles, y separar la memoria retenida del coste transitorio de construir el índice para un solo STOP.

## Reproducción

- `python -B -m unittest -v test_hierarchy_stop_dag test_hierarchy_short_learning test_hierarchy_short_journal`
- `python -B build/stop-gmp/replay_checks.py build/d0-hier-base.exe build/d0.exe --saturated`
- `python -B build/short-learned/cross.py --native build/d0-wal.exe --output build/short-learned/cross-final.json`
- `build/short-learned/REPORT.md`, `build/stop-python/REPORT.md`, `build/shared-macros/NOTES.md`, `build/deep-view/INFORME.md` y `build/stop-gmp/incidence.json` contienen los bancos y cifras por candidato. Los binarios y artefactos experimentales quedan dentro del build local de este worktree.
