# Pesos por instrucción y calendarios de grado superior en L0

## Implementación

1. El potencial estricto usa pesos periódicos por instrucción tras calcular ceros invariantes. Se ejecuta el prefijo original con sus STOP. La búsqueda entera comprime los pesos y un verificador reconstruye y comprueba cada desigualdad. El potencial en el corte acota el débito delta total y se pasa al calendario de flujo existente. En una consulta con horizonte, el rescate estricto se prueba después de los saltos locales y con al menos 32.768 pasadas pendientes.
2. El potencial débil comparte la búsqueda y el verificador. Acota un cociente formado por valores exactos del núcleo delta y la máscara exterior. La detección de ciclos de Brent permite decidir el primer cero con memoria de trabajo acotada. Se usa para fechas sin horizonte después de las rutas rápidas admitidas.
3. El calendario cuadrático verifica que la tercera diferencia de la matriz de ciclo se anula. Conserva los residuos y las condiciones de cada pasada. Busca cruces y raíces enteras y recupera el estado por diferencias finitas, incluido el grado cúbico de acumuladores exteriores. Se usa con el grafo plano y con su historial de dos políticas.
4. El calendario geométrico decide fechas cuando todos los ciclos de crecimiento geométrico son terminales en el grafo conservador. Un prefijo puede atravesar ciclos afines o cuadráticos. Los lectores terminales comprueban el primer cero por fase sin reconstruir los valores exponenciales. La petición de estado completo conserva la evaluación exacta general.

Se conserva la numeración. Los planes se admiten en el `Ledger` existente y se mantiene el esquema SQLite. La entrada genérica v6 conserva pesos y prefijo verificados, y las profundidades de las recetas admitidas. Ambos motores revalidan ese conocimiento al restaurarlo. Los planes sin las rutas nuevas mantienen su formato anterior. Un lector anterior requiere actualización para abrir una base con entradas v6.

## Validación

Las pruebas de aceptación están en `test_l0_four.py`. Incluyen admisión y oráculo de instrucciones originales, STOP al final de cada pasada, rechazo transaccional de pesos forjados, fusión de v5 con v6 e intercambio de SQLite y del formato binario entre Python y GMP.

La compilación definitiva pasó 759 pruebas de regresión. MSVC y AddressSanitizer pasaron las 25.200 comprobaciones nativas de estado y las 20.565 de fecha acotada. El ejecutable compilado sin SQLite resolvió el testigo estricto. La compatibilidad v5 se verificó con una base real de la versión anterior y con bases guardadas por ambos motores nuevos que seguían usando v5.

Los contrastes dirigidos comprueban una raíz cuadrática enorme con empate en el mínimo, la salida cúbica de un acumulador y una respuesta geométrica `NEVER` sin materializar la salida. El contraste de pesos Python cubrió 64.991 consultas en 400 palabras. El contraste nativo independiente cubrió 47.581 consultas en 128 palabras. Un segundo contraste cruzado comprobó 26.522 consultas por motor en 120 palabras, incluidas 24 con prefijo cuadrático y ciclo geométrico terminal.

Las fuentes congeladas, los hashes y los perfiles de verificación se guardan en `build/four_groups_64_20261110/`, `build/l0_four_native/` y `build/census64_four_groups_20261110/`.

## Cocción, memoria y rendimiento

Se compararon 96 componentes aislados, 24 por grupo, con dos entradas por componente y tres rondas alternadas. La referencia es la versión lineal inmediatamente anterior. La preparación explícita y la primera fecha sin horizonte se midieron por separado. Los porcentajes comparan sumas de medianas por componente. Los cronómetros excluyen el arranque del proceso y el intérprete de referencia.

| Grupo | Cocción explícita Python / GMP | Primera fecha sin horizonte Python / GMP | Fecha sin horizonte caliente Python / GMP |
|---|---:|---:|---:|
| Estricto | 0,183 / 0,041 ms | 24,44 / 13,44 ms | 32,57 / 5,29 µs |
| Débil | 0,158 / 0,039 ms | 36,39 / 17,21 ms | 5,75 / 1,13 µs |
| Cuadrático | 18,62 / 11,42 ms | 38,82 / 22,81 ms | 9,83 / 0,95 µs |
| Geométrico terminal | 7,94 / 5,17 ms | 17,46 / 10,29 ms | 8,48 / 0,96 µs |

La primera consulta sin horizonte incluye el despacho y las pruebas de control anteriores que correspondan. El contraste de consultas acotadas es el siguiente.

| Grupo | Estado completo caliente, Python / GMP | Fecha acotada caliente, Python / GMP | Memoria retenida de caché, Python / GMP |
|---|---:|---:|---:|
| Estricto | +0,8 % / −1,2 % | +0,6 % / −0,1 % | +13,0 % / +65,7 % |
| Débil | | +1,5 % / −3,7 % | +29,0 % / +21,5 % |
| Cuadrático | −65,7 % / −46,6 % | −76,8 % / −54,6 % | +3,6 % / +11,8 % |
| Geométrico terminal | | −72,0 % / −76,9 % | +94,9 % / +17,0 % |

Las consultas acotadas usaron `T = 1025`. La primera consulta acotada sin preparación explícita quedó dentro del 0,5 % de la referencia en los ocho perfiles. Los picos medianos de la submuestra Python medida con `tracemalloc` fueron 51,4, 73,7, 126,2 y 155,3 kB en orden de grupo. Durante la cocción cuadrática y geométrica, GMP solicitó picos medianos de 72,5 y 41,8 kB en limbs. El `Ledger`, los limbs y `tracemalloc` miden ámbitos distintos de la memoria de proceso. El perfil crudo está en `build/four_groups_64_20261110/bench_quiet.json`.

El primer prototipo usaba el potencial estricto ya preparado antes del salto local. Eso perjudicaba las consultas acotadas del piloto. El despacho final conserva los saltos locales y reserva el rescate estricto para horizontes largos. Los pesos débiles se miden por su decisión global, con el coste del cociente dependiente de la entrada.

## Censo actualizado

Las cuatro rutas aportaron 21.327 PID adicionales y dejaron 57.292 fuera de la unión de garantías. De la ganancia, 265 PID adicionales a la previsión combinan un prefijo cuadrático con un ciclo geométrico terminal. El desglose, los resultados por WordID y la reproducción por bloques están en [CENSUS64_FOUR_GROUPS.md](CENSUS64_FOUR_GROUPS.md).
