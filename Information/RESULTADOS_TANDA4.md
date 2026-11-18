# Tanda 4 · Jerarquía y STOP

Rama `codex/tanda4-jerarquia`, base `1c952a3a3b04147e1f3d2812e63486371d6314d8`. Los bancos usan esa base y variantes aisladas cuando se indica. Los binarios y bases de prueba viven en `build/` de este worktree.

| ID | Entrega | Evidencia y límites |
|---|---|---|
| #5 | Intérprete corto Python sobre `one_pass`, con retorno al estado original si el replay agota su presupuesto. | 14.212 consultas comparadas con la base y el literal. A/B de 665 T1 congelados, 10,03× en la primera consulta y 2,29× en caliente. STOP T1 10,23× y 2,06× en 26 casos. Control generado de 3–5 % más lento en caliente. La cinta corta se libera al construir la general. Los checkpoints SQLite conservan la ruta que aprende hijos y hechos. |
| #10 | Cadenas privadas Python y GMP sobre la sintaxis canónica residente. | Profundidades de hasta 1.100. Python 4,91× y 10,27× por ciclos en profundidades 64 y 512. GMP 5,9→1,5 µs y 78→10,7 µs, RAM 15.523→7.948 B y 67.944→17.322 B. Fecha delta a profundidad 512 y T≈2^96, 73,2→0,4 µs. |
| #9 | Admisión GMP para cargas compartidas entre controlador, hijos y hermanos. | A T=16.384, banco aislado sin el filtro final, 2,557 ms→9,5 µs y 9,872 ms→159,6 µs. La primera familia retiene 10.127→51.817 B y la segunda 17.922→18.085 B. El piloto empeoró a T=64. La versión final solo abre la nueva ruta a partir de 384 y validó 1.008 transiciones corto/largo por motor. |
| #13 | Dos DAG de activación y recarga para certificar fechas y `NEVER` en ambos motores. | Python 29.448 consultas de contraste, incluyendo 24 `NEVER` adicionales sin perder fechas. El banco Python de 100 casos admitidos midió 6,8 % más ciclos frío y 1,9 % más en caliente. En GMP, 305 casos y nueve A/B alternos del primer portado, en general neutro a T≥128 y hasta ~10 % más caro en frío a T8. Fila única puede evitar proyección. Los hijos de varias filas conservan la decisión de proyección con T original. |
| #32 | Piloto de índices persistentes contiguos. | El DAG nativo usa máscaras de productores temporales en una tabla contigua y guarda solo la cota. Se aplaza reemplazar globalmente los índices persistentes. El banco anterior mostró ahorro en 256 bits y aumento de espacio fijo en palabras pequeñas, sin ganancia caliente demostrada. |
| #29 | Cruce de reloj polinómico exacto de Python con coeficientes no negativos, grado 3–12 y horizonte interior grande. | 37.888 contrastes adicionales de empate, extremos y umbral. La fecha interior mejora 1,34× a 96 bits y 1,80× a 192 bits por ciclos en el banco dirigido. La bisección existente cubre el resto. |
| #48 | Python compone fases de períodos cortos en el replay afín. | 4.410 consultas dirigidas, 1.750 saltos admitidos y 630 pruebas de cruce de STOP cerca de 2^96. Caso histórico de alternancia con valores pares e impares. El portado GMP queda descrito en `build/calls-periods/REPORT.md`. |
| #46 | Piloto Python de clausura por máscara. | 1.880 invariancias literales en 800 casos. Aplazado por coste de rechazos a T128, 8–11 % en frío y 5–8 % en caliente. |
| #49 | Un reintento Python tras un cambio de control confirmado al final de un pase. | Sobre la integración de #48, #5, #10 y #29, lote histórico 426,97→162,22 M ciclos frío y 406,61→163,41 M caliente. Los 32 reintentos ocurrieron en nivel 1 y frontera 2. Cero intentos en 624 controles densos, 384 compartidos y 16 alternantes. |

El formato de caché, el códec PID y el esquema SQLite son los de `1c952a3`. Las pruebas verifican pasos completos de raíz, guardas restauradas por hermanos, retiros dentro de hijos y fecha posterior al límite. El caso de fecha `1633003711143709914739201` a T=2^96 devuelve 1 sin producir el valor exponencial irrelevante de otro hijo. Las pruebas cruzadas de cadenas validan SQLite en ambas direcciones y con una segunda exportación GMP. `build/tanda4-enumeration.json` registra ocho recorridos de 100.000 PID con el oráculo estructural independiente.

## Reproducción

- `build/py-short/REPORT.md` contiene los contrastes y archivos crudos de #5, #10 Python y #29.
- `build/calls-periods/REPORT.md` contiene los bancos de #9, #10 GMP, #48 y el diseño del portado GMP. Los datos de transiciones finales están en `payload-gate-checks.json` y `native-integrated-checks.json`, en el mismo directorio.
- `build/py-dates/REPORT.md` contiene los bancos de #13 Python, #46 y #49. El A/B GMP está en `build/calls-periods/dag-gmp-paired.json` y se reproduce con `python -B build/calls-periods/dag_wall.py`.
- `build/tanda4-checkpoint-final.log` registra el contraste final tras restaurar el aprendizaje de SQLite para consultas cortas. `build/tanda4-focused.log` registra la verificación focal. `build/tanda4-suite.log` registra la suite con `build/d0.exe`, `build/console.exe` y `build/pid.exe` frescos. Los controladores auxiliares de L0 se reutilizan de la tanda 2.

## Candidatos para la siguiente ronda

1. Portar el período afín a GMP con un bloque acotado y lectores de fase. El caso histórico evidencia el margen. Falta medir las copias de limbs y el rechazo.
2. Separar la elegibilidad por T del horizonte de trabajo en los hijos de varias filas. El piloto Python recortado dio 0,658–0,689× del tiempo caliente de referencia, pero hay que conservar los aceleradores internos y el caso de salida astronómica.
3. Reducir la RAM de la macro de cargas compartidas de #9. El controlador dirigido retuvo 41.690 B adicionales. Hipótesis de compartir tramos repetidos después de medir su identidad, sin retener más fondos de matriz.
4. Reintentar #46 solo si ya existe un testigo barato de ciclo y un lector de fecha costoso. Las admisiones cíclicas tardaron 0,26–0,52× en frío, mientras que los rechazos dictan el umbral pendiente.
5. Sustituir los índices persistentes de jerarquía cuando se pueda compartir la incidencia de varios roles. El piloto de 256 bits bajó 12.753→11.568 B en estado. Hace falta evitar el incremento de palabras pequeñas y verificar el caso ancho con posiciones superiores a 65.535.
6. Despachar la cinta corta tras un criterio de trabajo observado en T32→T1. El control adverso perdió 3,7–5,3 % en caliente. Reducir el límite de profundidad descartó casos del mismo estrato que sí ganan.

## Reanudación

La rama contiene la implementación y el arreglo que conserva el aprendizaje de SQLite en sesiones de cinta corta. Para repetir el cierre, comprobar `git status`, `git log` y `build/tanda4-suite.log`. A/B de pared ya liberado para tanda 3. Los ensayos y compilaciones llevan los nombres de este worktree. No se fusionó ni se publicó ningún binario en el directorio superior.
