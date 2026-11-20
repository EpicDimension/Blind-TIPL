# Resultados de las tandas 01 y 02

20 de noviembre de 2026 · Rama codex/mantenimiento-v6 · Base d46e7f7

## Tanda 01. Exactitud L0 y retornos monomiales

**F01 · Historial de cuatro políticas.** La diferencia de implementación observada en el informe no produce la divergencia alegada con las recetas que admite v6. Cada arista del grafo de cuádruplas comparte tres políticas con la anterior. Un salto recorre un número entero de vueltas y regresa a la cuádrupla de partida. Esto conserva los índices que el código Python reutiliza al continuar. La ruta de profundidad cuatro se prepara localmente y carece de restauración desde SQLite. Se añadió una regresión y se conservó el código del motor. [Constructor de ciclos](../l0_history_four.py) · [Prueba](../UTests/test_l0_history_four_native.py)

La prueba compara las claves consultadas con las del recorrido literal. Para un mismo programa, una entrada completa una vuelta de tres fases y alcanza STOP en el paso 12. Otra completa nueve vueltas de tres fases en un ciclo y alcanza STOP en el paso 44. La prueba compara estado al detenerse y al horizonte en Python y GMP. Una alteración deliberada del historial hizo fallar las dos entradas. La sonda adicional contrastó 47 recetas de siete PID y 910 estados con el oráculo literal. [Datos y reproducción](REPRODUCCION_V6_T01_02.md#historial-de-cuatro-políticas)

**F02 · Empates de la envolvente monomial.** Con dos fechas enteras consecutivas de igual valor, la envolvente podía evaluar el segundo empate al comienzo de un tramo y elegir una curva que quedaba por encima a partir de la fecha siguiente. Python y GMP ahora ponen cada extremo de ese empate en su propio tramo monótono. El cambio conserva la búsqueda binaria y las mismas curvas. [Python](../finite_returns_monomial.py) · [GMP](../Codepp/finite_returns_monomial.hpp)

La prueba interna falla con la base en ambos lenguajes. En el ejemplo del mínimo de 2ᵐ y 2m, a m=9 la base elige 512 y el oráculo da 18. Las pruebas nuevas cubren un empate simple, un empate consecutivo contra una función lineal y otro entre dos bases, cambiando el orden de candidatos y los extremos. En Python, 10.000 pares de perfiles finitos coincidieron con el oráculo racional en 163.552 fechas. El defecto está demostrado en la envolvente. La comprobación de programas monomiales completos valida sus estados y fechas. [Control histórico de Python](REPRODUCCION_V6_T01_02.md#envolvente-monomial) · [Control histórico de GMP](REPRODUCCION_V6_T01_02.md#envolvente-monomial) · [Oráculo racional](REPRODUCCION_V6_T01_02.md#envolvente-monomial) · [Prueba de programas completos](REPRODUCCION_V6_T01_02.md#envolvente-monomial)

Para comprobar el alcance en la ruta pública se generaron 162 palabras con retardos y ganancias de 1 a 3. El reconocimiento normal admitió 108 como monomiales. La base, el parche y el oráculo literal coincidieron en 15.876 valores acumulados de 324 entradas. El caso probado de resultado incorrecto queda acotado a la rutina interna. [Resultados del reconocimiento normal](REPRODUCCION_V6_T01_02.md#reconocimiento-monomial)

## Tanda 02. SQLite cruzado y contabilidad de memoria

**F03 · Coeficiente de una diagonal de rango uno.** El PID 10843204387423, con máscara 7, genera una matriz con una sola entrada diagonal no nula. GMP guarda el escalar 4096 para la potencia 13 y Python lo rechazaba. El lector convierte el factor en coeficientes por coordenada y conserva su representación escalar si vuelve a guardarla. Las diagonales calculadas por Python siguen guardándose con el mismo rol anterior. Se mantiene el esquema SQLite. [Persistencia](../d0_sqlite.py) · [Regresión](../UTests/test_d0_sqlite.py)

La prueba carga la base GMP completa y por selección. Comprueba la potencia diagonal 8192 y el estado (0, 0, 24576). Tras guardar de nuevo en Python, GMP recupera el factor y lo reutiliza sin recalcularlo. También se comprueba la fusión con un coeficiente parcial anterior y el rechazo de registros de forma inválida. [Datos y reproducción cruzada](REPRODUCCION_V6_T01_02.md#diagonales-sqlite-de-rango-uno)

**F05 · Recuento de una proyección descartada.** El motor conserva el resultado negativo de preparar una proyección de STOP. El recuento ahora carga la entrada y su vector de coordenadas, y cuenta el programa y su memoria solo si existe. La regresión aprende una proyección que supera el ancho admitido, compara el STOP del paso 44 con el oráculo literal y consulta dos veces el perfil. El contador sigue incluyendo la entrada y permanece estable al reutilizarla. El binario anterior terminaba al consultar el perfil. [Recuento](../Codepp/d0.cpp) · [Regresión](../UTests/test_native_recovery.py) · [Control histórico y regresión](REPRODUCCION_V6_T01_02.md#recuento-de-una-proyección-descartada)

## Validación integrada

| Perfil | Resultado |
|---|---|
| Windows x64, MSVC optimizado y SQLite 3.54.1 en los dos motores | 1.735 aprobadas, 23 omisiones previstas y diez autoensayos nativos aprobados. Descubrimiento de 1.758 pruebas y ejecución en 246,6 s. [Suite SQLite corregida](REPRODUCCION_V6_T01_02.md#suite-de-windows) |
| Windows x64, MSVC ASan, comprobación dirigida de la versión final | 70 aprobadas, incluidos los casos de historia, retornos, SQLite y recuento de la proyección. [Comprobación ASan dirigida](REPRODUCCION_V6_T01_02.md#asan-en-windows) |
| Linux x64, Alpine en QEMU, GCC 14.2, GMP 6.3 y SQLite 3.49.2 | Ocho pruebas dirigidas aprobadas, cero omisiones. Se compilaron cuatro ejecutables del candidato con C++ -O0. La corrida, incluida la compilación, duró 7 min 24 s. [Comprobación dirigida en Linux](REPRODUCCION_V6_T01_02.md#comprobación-dirigida-en-linux) · [Huellas de las fuentes](REPRODUCCION_V6_T01_02.md#comprobación-dirigida-en-linux) |
| Diferenciales largos con GMP y SQLite 3.54.1 | Seis pruebas del perfil PID y dos del protocolo. Incluyen aprendizaje cruzado y restauración selectiva. [PID](REPRODUCCION_V6_T01_02.md#diferenciales-largos) · [Protocolo](REPRODUCCION_V6_T01_02.md#diferenciales-largos) |

Una corrida completa con MSVC ASan y SQLite normal registró 1.727 aprobadas, 30 omisiones previstas y diez autoensayos nativos aprobados. Arrancó antes del ajuste final de F03 que conserva la escritura de diagonales aprendidas exclusivamente en Python. La corrida dirigida de 70 pruebas usa ese ajuste final e incluye su regresión. [Suite de ASan](REPRODUCCION_V6_T01_02.md#asan-en-windows)

Los perfiles completos de Ubuntu de CI quedaron pendientes en esa ronda. Desde el inicio del trabajo hasta el último resultado de validación transcurrieron aproximadamente **17 minutos de reloj**, con compilaciones y pruebas en paralelo. Los enlaces recogen la evidencia histórica y las recetas para repetir las pruebas.
