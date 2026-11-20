# Lectores de los calendarios L0

Cada palabra se admite cuando el grafo conservador, directo o con historial, es plano y todas sus componentes cíclicas tienen lectores certificados. La decisión de fecha usa las formas de las guardas y de cada variable al final de cada pasada. Los índices se miden en las pasadas originales, incluso cuando un ciclo agrupa varias políticas. El estado completo se intenta con el presupuesto de materialización. Una salida que excede ese presupuesto usa el evaluador exacto general.

## Tres políticas y cruces mixtos

La misma prueba de salida temprana que se usa en el grafo directo se aplica al ciclo del historial. En cada ciclo se pueden combinar lectores afines, geométricos y de dos raíces. La prueba de salida usa la región de la primera política como sobreaproximación del dominio de su historial. Esto conserva la validez cuando el historial impone restricciones adicionales.

Un ciclo geométrico terminal conserva el certificado `NEVER` cuando se pregunta por una fecha acotada. En un ciclo no terminal, la consulta acotada examina la última pasada aunque el horizonte corte una repetición del ciclo. Si el lector demuestra que el tramo llega al horizonte sin `STOP`, se devuelve la fecha acotada sin construir el estado del final del tramo.

## Lector afín más geométrico

Para la matriz proyectada de un ciclo se prueba con aritmética entera

```text
M^n (M^q - I)^2 (M^q - g I) = 0
```

Se ensayan los residuos `q=1,2` y se exige una ganancia entera `g>1`. Tras el prefijo nilpotente, cada lector por residuo es proporcional a `A + B k + C g^k`. Su diferencia discreta `B + C(g-1)g^k` cambia de signo a lo sumo una vez. Se busca la primera guarda inválida o el primer cero exacto en cada intervalo monótono. Un cambio de signo puede saltar el cero. Cuando `C=0` la fecha se calcula mediante división entera, con horizonte e índice de precisión arbitraria.

Para un ciclo con salidas se certifica que cualquier posible salida afín tardía tiene un test anterior de igualdad o crecimiento geométrico que falla pronto. La prueba comprueba la inviabilidad del cono de entradas con `C=0, B<0` y guarda válida en la repetición 16, bajo la hipótesis de que todos los tests rápidos sobreviven. En un ciclo terminal se pueden usar directamente los lectores de fecha. Las variables de salida no leídas solo se reconstruyen al pedir el estado completo.

## Factor dominante de orden cinco

Se infiere el polinomio mónico `f` a partir de la primera relación de grado tres o cuatro entre `X, MX, M²X, M³X, M⁴X`, con `X=M^n(M-I)`. Se verifica la relación en cada entrada. Para un cúbico se descartan las raíces enteras. Para un cuártico también se descartan las factorizaciones en dos cuadráticos mónicos enteros. Se admite el fondo de período dos con el cúbico y el fondo constante con el cuártico. La reducción de Schur cuenta las raíces dentro de radios racionales exactos. Dos radios `1<L<U` con exactamente `grado(f)-1` raíces dentro de cada disco certifican una única raíz fuera de `U`, real por conjugación, con signo determinado en `-U`.

Las cinco semillas de un lector fijan su recurrencia entera de orden cinco. Si se anulan las primeras `grado(f)` diferencias de paso `p`, queda un lector periódico. Si queda un modo de `f`, su amplitud dominante es distinta de cero. La norma entera de su numerador, el discriminante y el resultante de `f` con `t^p-1` acotan las amplitudes desde ambos lados. Junto con `U/L>1`, esas cotas dan un índice proporcional a la longitud en bits de las semillas. Antes del índice se evalúa la recurrencia con enteros. Desde ese índice el signo queda fijado por paridad y cualquier cero ya habría ocurrido. GMP conserva el contador de máquina cuando la cota o el límite exclusivo caben en él. Si ambos lo desbordan, usa un contador GMP y conserva el límite exacto. Los lectores con semillas grandes eliminan un factor común de dos antes del recorrido. Durante el recorrido, una ventana de cinco términos vuelve a intentar la prueba de crecimiento en índices de separación exponencial. Para las diferencias de paso `p` de una recurrencia de grado `d`, se puede probar que conservan una razón de crecimiento de al menos dos. Si `c_j` son los coeficientes de esa recurrencia, los coeficientes `C_(d-1)=c_(d-1)-2` y `C_j=2 C_(j+1)+c_j` deben ser no negativos. Son los pesos de los excesos consecutivos `v_j-2v_(j-1)` al calcular el siguiente exceso. Para excluir un cero, todas las semillas deben tener el mismo signo estricto antes de aplicar este criterio.

Un cruce certificado se reconstruye en las variables leídas con una potencia en el cociente por `(t^p-1)f(t)`. En un ciclo terminal, una consulta acotada conserva `NEVER` cuando las semillas certifican ausencia por periodicidad, paridad o diferencias que se alejan de cero. Las demás fechas acotadas respetan su límite. La fecha se puede resolver aunque el estado a un horizonte arbitrario exceda el presupuesto. Cuando la proyección ya es periódica, las variables escritas y nunca leídas se recuperan por su incremento periódico.

## Reproducción

Ejecutar desde el worktree. `$studies` apunta al directorio `build` de los censos congelados. El barrido lo abre en lectura y escribe en `build/readers` del worktree.

```powershell
$studies = (Resolve-Path '/ruta/al/build/con/los/censos-congelados').Path
.\build_l0_generic.ps1 -OutputName l0-readers.exe
.\build.ps1 -D0 -OutputName d0-readers.exe
$env:L0_GENERIC_EXE = (Resolve-Path build/l0_generic_native/l0-readers.exe).Path
$env:D0_CPP_EXE = (Resolve-Path build/d0-readers.exe).Path
python -B -m unittest -v UTests.test_l0_next UTests.test_l0_affine_geometric UTests.test_l0_affine_integration UTests.test_l0_dominant UTests.test_l0_dominant_integration
python -B audit_l0_readers.py $studies $env:L0_GENERIC_EXE build/readers/route1.json --route 1
python -B audit_l0_readers.py $studies $env:L0_GENERIC_EXE build/readers/route4.json --route 4 --after build/readers/route1.json
python -B audit_l0_readers.py $studies $env:L0_GENERIC_EXE build/readers/route4-sample.json --route 4 --sample 15 --repeats 64
python -B audit_l0_readers.py $studies $env:L0_GENERIC_EXE build/readers/route5.json --route 5 --after build/readers/route1.json --after build/readers/route4.json
python -B audit_l0_readers.py $studies $env:L0_GENERIC_EXE build/readers/automatic.json --route 0 --checks
```

El primer barrido admitió en ambos motores 2.588 WordID que pesan 2.591 PID. El lector afín más geométrico admitió 785 WordID y PID adicionales a esa ruta. De esos 785, 701 pertenecen a la partición proyectada tras guardas y caras. El cúbico admitió 2.064 WordID que pesan 2.067 PID adicionales a las dos rutas anteriores. El mismo lector admitió los 11 cuárticos puros del estudio. Incluye los 80 PID afines-geométricos que requerían también un ciclo cúbico. Dentro de la partición congelada del lector dominante se admitieron 1.951 PID cúbicos y 11 cuárticos. El archivo por WordID permite cruzar estos recuentos con la admisión efectiva de las otras rutas. La opción `--sample` compara estados y fechas con el intérprete literal y conserva tiempos de cocción, tamaños de la caché y latencias calientes por motor.

El barrido automático de los 25.081 PID residuales admitió 5.455 WordID en ambos motores, con peso de 5.461 PID. Quedaron 19.620 PID fuera de estos lectores. Cada motor cotejó 1.252.450 estados, 1.116.075 fechas acotadas y 178.572 consultas globales con el intérprete literal y con el otro motor. Las tres palabras que GMP recuperó al descartar relojes cuadráticos imposibles ya tenían una prueba válida en Python.

| Etapa | PID admitidos | Mediana del Ledger Python (B) | Mediana del Ledger GMP (B) | Mediana de limbs GMP retenidos (B) |
| --- | ---: | ---: | ---: | ---: |
| 3 | 8 | 44.327 | 32.238 | 4.940 |
| 4 | 2.586 | 33.621 | 26.672 | 3.672 |
| 5 | 789 | 39.577 | 29.045 | 3.792 |
| 6 | 2.078 | 31.817 | 25.547 | 3.216 |

El Ledger estima el coste lógico de las pruebas. Los limbs son las asignaciones de GMP y excluyen las estructuras C++ y SQLite. En el PID `18446744073687418724`, con estado completo a `T=2^1024`, dejar de repetir una sonda sin saltos redujo la mediana caliente de 4,46 a 0,183 ms en Python y de 1,43 a 0,047 ms en GMP. La búsqueda afín con ganancias geométricas pasó de 88 a 44 µs en GMP para una fecha exacta en 20.001 con una entrada de 20.000 bits. Las comparaciones son emparejadas sobre el mismo estado o fecha. El PID de 82 bits `3692920345440595106767363` alcanza el cono de razón dos. Con un factor de escala impar de 8.193 bits y `T=2^96`, la consulta acotada prueba `NEVER` y su mediana pasó de 594 ms a 79 µs en Python y de 129 ms a 9,4 µs en GMP.

GMP reutiliza el bucle numérico de una sola tanda para estados de la etapa 3 sin STOP, con `64≤T≤128`, hasta 16 variables, hasta 32 instrucciones y entradas de hasta 128 bits. La consulta conserva el calendario preparado y evita cocinar pruebas nuevas. En diez palabras, incluidas tres recuperadas y dos históricas, los 600 estados cotejados coincidieron con el intérprete. Con entrada pequeña y `T=64`, la mediana fue de 97,4 a 11,2 µs en la primera consulta y de 60,5 a 2,4 µs en caliente. El pico de asignación GMP fue de 2.148 a 120 B. En la muestra global de 59 palabras, los estados cortos de algunos lectores geométricos aún tenían sobrecoste. En ese grupo, la mediana GMP con entrada pequeña y `T=64` fue de 8,0 a 21,1 µs frente al motor de partida.

SQLite conserva en el slot 140 los datos numéricos, el calendario y las pruebas de los formatos v4, v5 y v6. El selector del lector se guarda en la misma transacción, en la clave `reader:v1:<owner>` de `l0_runtime`. Los motores anteriores pueden abrir y volver a guardar esa misma base. La lectura actual también admite los snapshots v7 históricos y verifica el selector sobre los PC originales. Si ambos sitios tienen un selector, la carga verifica el menor lexicográficamente. Al guardar se verifica un selector previo que ganaría al candidato en memoria. Si el previo no se puede certificar, se revierte la transacción. Un selector idéntico se conserva sin otra cocción. Al guardar el componente, la forma histórica migra a la clave nueva. El intercambio directo entre motores conserva su formato v7.

GMP cocinó desde una base vacía tres PID de las etapas 4, 5 y 6 y guardó cada selector en un checkpoint incremental. Las tres consultas repetidas escribieron cero bytes y el contador de guardados completos quedó en cero. Ambos motores de `dc485540` volvieron a abrir la base y reprodujeron los estados y fechas. En un lote aparte de 65 palabras con 542 hojas numéricas, cinco mediciones emparejadas dieron las siguientes medianas. La reapertura incluye revalidar las pruebas de cada palabra.

| Motor y operación | Selector en v7 | Selector separado |
| --- | ---: | ---: |
| GMP, reapertura | 2.391 ms | 2.393 ms |
| GMP, primer guardado | 14,82 ms | 14,83 ms |
| GMP, guardado sin cambios | 2,08 ms | 2,13 ms |
| Python, reapertura | 7.706 ms | 7.728 ms |
| Python, primer guardado | 26,31 ms | 28,77 ms |
| Python, guardado sin cambios | 12,90 ms | 13,49 ms |

La base GMP del lote ocupó 81.920 B con el selector inline y 77.824 B con el selector separado.
