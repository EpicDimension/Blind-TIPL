# Calendario lineal exacto y residuo L0 de 64 bits

## Implementación

El primer motor usa el grafo de políticas que ya era plano. El segundo conserva la política anterior y la actual. Para permitir `(A,B) → (B,C)`, verifica la intersección de los tres conos aplicados a `x`, `M_A x` y `M_B M_A x`. El análisis elimina una arista sólo cuando demuestra su inviabilidad. El grafo refinado se admite cuando sus componentes recurrentes son ciclos simples con lectores de factor 0 o 1.

Los lectores de cada residuo son constantes o afines después de un prefijo. Se calcula la primera salida de la política o el primer cero por división entera. El intérprete sigue observando `STOP` al final de cada pasada original, también dentro de los ciclos. Para estado completo, las coordenadas que nunca se leen pueden acumular una sucesión afín. Su valor se obtiene por diferencias finitas de orden dos. Las consultas de fecha omiten esos acumuladores.

Los planes comparten el `Ledger` del evaluador y usan el presupuesto existente. Se conserva la numeración de PID y el esquema SQLite. Una entrada nueva guarda su profundidad en el formato genérico v5 y reconstruye y verifica la receta al abrirla. Las entradas v1–v4 conservan su lectura y las entradas sin calendario lineal siguen escribiéndose en v4. Las aplicaciones anteriores a este cambio sólo reconocen las entradas hasta v4. Las cargas con presupuesto insuficiente conservan la validación transaccional.

## Censo y validación

El universo es `[2^64−2^25, 2^64)`, con 33.554.432 PID L0. El punto de partida son los 124.662 PID sin admisión estática ni decisión global de primer cero en el censo anterior, descontados los 51 que ya cubría el núcleo proyectado.

| Nueva familia | PID |
|---|---:|
| Ya planos con lectores lineales y sin dominio numérico | 10.750 |
| Ya plano con `RATE` que excedía el presupuesto de construcción del calendario anterior | 1 |
| Control plano con historial de dos políticas y lectores lineales | 35.292 |
| Total nuevo | 46.043 |
| Residuo | 78.619 |

Las dos primeras filas cuentan control plano original. La tercera proviene de clasificar exhaustivamente el control no plano del residuo con historial de dos políticas. Python y GMP verificaron la admisión de las 10.748 palabras de la primera fila, las 35.274 de la tercera y el testigo adicional de la segunda. El perfil de admisión es el de un componente aislado con espacio disponible en el `Ledger`. Las cifras corresponden al intervalo censado.

El oráculo Python contrastó 49.305 consultas en 100 palabras planas y 62.862 en 100 palabras con historial de dos políticas. El oráculo GMP contrastó 30.732 consultas en 96 palabras, con estado completo, STOP acotado y fecha sin horizonte. Las pruebas cubren cero inicial, empate de mínimos, salida del ciclo a mitad de un bloque y reconstrucción de salidas. El testigo `18446744073691105215` devuelve el primer cero en `2^19999` con combustible `2^20000`. Se comprobó en ambos motores. También se verificó una recurrencia independiente con ese horizonte en el historial de dos políticas.

La compilación definitiva pasó 747 pruebas de regresión. Las pruebas nativas internas pasaron en producción y con AddressSanitizer. Un caso adicional comprobó en ambos motores un acumulador cuadrático de 20.001 bits en `T=2^10000`.

Las instantáneas v5 con ambas profundidades se intercambiaron entre Python y GMP, incluyendo carga y fusión mediante SQLite. Los dos motores abrieron una base antigua verificada y el ejecutable anterior volvió a leer bases guardadas por ambos motores nuevos cuando sus entradas seguían siendo v4. También se comprobó la decisión sin horizonte en el ejecutable GMP compilado sin SQLite.

## Cocción, memoria y rendimiento

Comparación con `47f9a5c` en 84 componentes, 42 por familia, con dos entradas por componente y tres rondas alternadas. Los porcentajes comparan las sumas de las medianas por componente. La evaluación caliente usa planes admitidos con un `Ledger` de 8 MiB por componente. Los tiempos excluyen el arranque de los procesos y el intérprete de referencia.

| Medición | Python plano | Python historial 2 | GMP plano | GMP historial 2 |
|---|---:|---:|---:|---:|
| Cocción explícita mediana | 6,4 ms | 27,5 ms | 4,5 ms | 16,9 ms |
| Estado completo en caliente, `T = 1025` | −19,1 % | −28,9 % | −33,6 % | −39,3 % |
| Sólo fecha en caliente, `T = 1025` | −5,8 % | −38,6 % | −21,8 % | −24,9 % |
| Primera consulta sin preparación explícita, `T = 1025` | +0,5 % | −1,2 % | +0,3 % | +0,7 % |
| Bytes retenidos en `Ledger` | +14,4 % | +29,4 % | −18,2 % | +23,2 % |

La memoria retenida mediana según `Ledger` fue de 22.767 y 42.235 bytes en Python, y de 11.450 y 20.405 bytes en GMP. La memoria temporal de cocción subió. En la submuestra de `tracemalloc`, los picos medianos de Python fueron 79.304 y 306.204 bytes. Las reservas temporales medianas de limbs durante la cocción GMP fueron 42.108 y 99.700 bytes. Estas medidas tienen ámbitos diferentes de RSS y del tamaño de la base de datos.

En el piloto, permitir la cocción lineal automática con sólo 256 pasadas pendientes encarecía mucho la primera consulta de algunos componentes. Se cambió a 32.768 pasadas pendientes. La primera consulta a 1.025 pasadas usa las rutas anteriores y la prueba dirigida a 65.536 pasadas sigue activando el historial de dos políticas en ambos motores. Un plan ya admitido se puede usar antes de ese umbral. La fecha sin horizonte puede preparar un certificado cuando se solicita.

## Tercer grupo y resto del censo

Tras descontar solapamientos, **11.563** de los 78.619 PID del residuo tienen un nuevo potencial por posición con ceros forzosos. Conviene implementar primero los **8.959 estrictos**. Acotan la suma de los débitos delta de toda la ejecución y permiten reutilizar los calendarios numéricos existentes. Los **2.604 débiles** sólo acotan el núcleo proyectado. Se pueden ofrecer para primer cero sin horizonte después de las rutas rápidas, porque una exploración exacta de ese cociente aún puede ser larga. Si se implementan ambas rutas, quedarían **67.056 PID** fuera de la unión de garantías.

El prototipo comprime los pesos de una pasada identificando los puntos donde una variable puede cambiar de coeficiente. Una búsqueda entera acotada reprodujo 30.088 palabras certificadas, equivalentes a 30.096 PID del censo, incluidos los casos ya cubiertos por Flat. El 96,1 % se certificó con pesos de a lo sumo 2. La mediana de búsqueda en Python fue de 0,130 ms para los estrictos y de 0,998 ms para los débiles después de intentar la prueba estricta. La comprobación vuelve a recorrer las desigualdades enteras del PC original. Para usar los ceros invariantes hay que ejecutar primero el prefijo original y observar sus STOP. La búsqueda usa enteros y queda como prototipo para la siguiente etapa.

La partición del residuo actual, antes del tercer grupo, es la siguiente.

| Motivo o propiedad | PID |
|---|---:|
| El grafo de dos políticas conserva ramificación recurrente | 32.276 |
| Grafo plano con lectores aún sin certificado | 24.219 |
| Crecimiento geométrico que puede cruzar a otras componentes | 10.289 |
| Crecimiento geométrico sólo en componentes terminales | 6.240 |
| Recurrencia matricial de grado a lo sumo dos, verificada por diferencias finitas | 3.934 |
| Presupuesto de análisis agotado | 1.661 |

Los 3.934 de grado dos son la extensión más cercana para estado completo. Los signos se resuelven por intervalos monótonos de un polinomio cuadrático y se reutilizan las diferencias finitas para las salidas. Los 6.240 geométricos terminales permiten estudiar la fecha por umbrales sobre un único ciclo, sin materializar un estado exponencial que deba cruzar a otra componente. Después de los nuevos potenciales quedarían 3.399 y 6.100 de estos dos grupos, respectivamente. Entre los que siguen ramificando, 30.554 tienen al menos dos deltas y 31.591 tienen guardas mutables. Eso concentra el siguiente problema en las interacciones de políticas y bancos.

Los datos crudos y los scripts de contraste están en `build/linear_l0_20261110/`. El censo de control, sus WordID y el estudio de potenciales comprimidos están en `build/study_tail64_pair/`.
