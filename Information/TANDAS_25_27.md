# Estabilización del motor y sus cuotas

20 de noviembre de 2026 · Base `1287103` · T25–T27

## T25. Fecha de STOP

Una consulta de fecha depende del primer cero, observado al acabar un pase. Puede requerir horizontes mayores que la cuota del estado. Los controles nativos de T18 conservan la fecha 509 con cuota de 8 bits. La muestra previa de 1.216 consultas de 18 programas dio la misma fecha que el intérprete literal en los 516 casos con STOP. La ausencia de diferencias en esa muestra deja sin confirmar el supuesto fallo general de GMP. [Pruebas nativas de cuotas](../Codepp/Testing/test_l0_generic_native.cpp) · [Preparación de T18](PLAN_PULIDO_V8.md)

En Python se reprodujo un fallo en frío. Una consulta global podía agotar la cuota al preparar una matriz auxiliar, aunque el recorrido de soportes permitía decidir la fecha. La ruta D0 puede seguir ese recorrido después de que falle la preparación. La prueba controla primeros ceros y ausencia, en consultas frías, calientes y con horizonte, y comprueba que sigan rechazándose estados de entrada o de salida que exceden su cuota. [Regresión por la API de análisis](../UTests/test_l0_date_only.py)

En otro caso, un salto opcional de calendario reconstruía un estado auxiliar demasiado ancho para una consulta acotada. Python ahora declina ese salto y continúa con el estado de entrada intacto. El control comprueba la secuencia `UP_TO` a 12 pasos, `FOUND` en el paso 13 y una consulta sobre otro registro que sigue positivo. Un segundo cotejo con el intérprete literal completó 600 consultas por motor en seis familias, con estados fríos y calientes, cuotas de 1, 4 y 12 bits y horizontes de 12, 13 y 80 pasos. [Salto del calendario](../l0_generic.py)

## T26. Estado completo en GMP

Una negativa del calendario o del replay puede entregar la consulta a otro evaluador. Los límites de una estrategia son conservadores y dependen de los operandos que necesita construir. La salida final se comprueba al publicar el resultado. Forzar un error inmediato en cualquier frontera del ciclo cambiaría el resultado de consultas válidas. Como control, la matriz `[[0,0],[3,0]]` con entrada `(3,0)` y cuota de 2 bits rechaza el resultado del paso 1 y devuelve cero en el paso 2. Los estados de ambos pasos coinciden con la multiplicación literal al usar una cuota de 5 bits. [Selección de calendario y fallback](../Codepp/l0_linear_detail.hpp) · [Comprobación final](../Codepp/l0_generic.cpp)

La matriz triangular unipotente de dimensión 3 con unos en la diagonal y la primera superdiagonal dio `(99203, 773, 3)` tras 257 pasos desde `(1, 2, 3)`. GMP coincide con la multiplicación literal bajo cuotas de 17 y 18 bits y registró cero productos de matrices. Esto prueba la ruta pública de D0. El replay general de L0 admite términos con signo y su guardia nilpotente es una ruta diferente. Una cota sobre el tamaño del binomio solo basta para descartar ese atajo cuando puede haber cancelación. [Replay exacto](../Codepp/l0_calendar_detail.hpp)

El autoensayo `--binomial-budget` comprueba cotas conservadoras frente a GMP. También se verificó por inspección que la cota previa puede ser débil para un índice superior negativo, aunque la comprobación posterior preserva el resultado. Los usos de producción revisados parten de conteos no negativos. T26 cierra con estos controles y con la decisión de conservar las vías C++ actuales. Quedan como hipótesis una mejora de la cota para índices negativos y un rechazo anticipado que demuestre un coste evitable sobre una salida final. [Cota y verificación posterior](../Codepp/numeric_limit.hpp)

## T27. Cuotas y lotes en Python

Si la configuración de memoria del trabajador se rechaza antes de enviar una petición, cada fila afectada recibe su propio error. La regresión cubre un lote de una fila, dos errores dentro de un bloque y su siguiente fila válida tras corregir la configuración. El adaptador Python establece el límite agregado de 2²⁸ bits que documenta D0. Con un contexto exterior de 2 bits, los adaptadores Python local, Python aislado y GMP calcularon `(0,7)` para el PID 7 desde `(3,4)` con cuota por elemento de 8 bits. En los tres, el resultado de `(255,1)` siguió excediendo la cuota por elemento. El contexto exterior se restaura al salir. [Lotes](../UTests/test_hot_worker_batch.py) · [Aislamiento de cuotas](../UTests/test_python_worker.py) · [Contrato de D0](../Documents/D0.md)

Los calendarios lineal, algebraico y dominante comprueban el límite de materialización, también cuando devuelven muestras o estados periódicos. Una estimación de recurrencia puede declinar y ceder el turno a la vía exacta. En el control público de Fibonacci se conserva el estado `(514228, 0, 0, 0, 0)` y el primer STOP en el paso 27. Otro control comprueba un estado de frontera de 10 que se vacía antes de publicar un resultado bajo cuota de 3 bits. La fórmula cuadrática acotada mantiene la cancelación entre términos con signo y se cotejó en 156.060 combinaciones pequeñas contra su expresión exacta. Sin límite se comparte el coeficiente binomial para todas las coordenadas. [Pruebas de calendarios](../UTests/test_l0_linear_quota.py)

## Validación

En Windows con Python 3.11.8 y los binarios nativos de la base pasaron 119 pruebas del compilador, lotes, recuperación y plazos. También pasaron 39 de cuotas y materialización, 110 de calendarios en la versión final de T27 y los perfiles rápidos diferenciales del motor y del compilador. Se ejecutaron los autoensayos nativos `--numeric-budget`, `--stop-state-tier` y `--binomial-budget`. Los binarios cubren el motor C++ de esta rama. Las pruebas de la aplicación combinada corresponden a T40.
