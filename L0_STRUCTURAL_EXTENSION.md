# Ampliación estructural de L0

La cohorte congelada contiene 25.073 WordID pendientes y pesa 25.081 PID distintos. Cada admisión de guardas exige que todas las variantes de PC activos tengan certificado bajo el perfil de producción. Las caras y la cuarta política requieren un certificado para toda la palabra. El recuento prueba cada WordID con un `Ledger` estándar independiente. Una sesión de producción comparte ese presupuesto entre las palabras que prepara. La columna adicional adjudica cada WordID a la primera ruta que lo admite y aplica el peso del censo.

| Ruta | PID admitidos por separado | PID adicionales |
| --- | ---: | ---: |
| Guardas inmutables, con caras en las ramas reducidas | 2.181 | 2.181 |
| Caras invariantes y calendarios | 1.658 | 1.088 |
| Cuarta política en componentes ramificados | 485 | 427 |
| Total disjunto | | 3.696 |

Python y GMP coincidieron por WordID y variante. El residuo de estas tres rutas es de 21.385 PID. Si se descuentan primero los 2.591 PID que proyectaba el estudio para la ruta externa de lectores, las tres rutas aportan respectivamente 1.481, 161 y 427 PID. Esa segunda cifra usa la proyección congelada de la ruta externa.

## Condiciones de admisión

- Una guarda inmutable nunca aparece como fuente ni como destino. Su positividad inicial decide qué PC se omiten y qué guardas desaparecen. Dos entradas que omiten los mismos PC comparten el programa reducido. La primera cocción automática exige trabajo literal y una consulta larga tras los atajos baratos. Las ramas listas se reutilizan desde la entrada.
- Una cara invariante viene de un prefijo original que establece ceros o igualdades y de una prueba de que se conservan. Se observa `STOP` en las fronteras de ese prefijo. El calendario reutiliza hasta tres políticas, cruces geométricos tempranos y lectores de dos raíces.
- La cuarta política levanta los arcos del historial de tres. Un ciclo levantado se proyecta en una sola componente fuertemente conexa. Una componente que ya es un ciclo simple tiene un único sucesor interno, por lo que el refinamiento costoso se concentra en las componentes ramificadas. Una consulta de factibilidad inconclusa conserva su arco. Para declarar terminal un ciclo se verifican las salidas restantes cuando hacen falta. El límite de 1.024 estados excluye los tres candidatos con 1.198, 1.231 y 2.102 estados.

Los calendarios afines y cuadráticos calculan estado completo y fecha. Un certificado geométrico o algebraico garantiza la fecha. El estado completo sigue usando el evaluador exacto cuando la materialización queda fuera de los caminos certificados existentes. El prototipo de reconstrucción con proyección de cara en cada pasada quedó en el directorio de experimentos. Su despacho automático elevó la mediana de los ocho casos GMP con observadores de 151,6 a 173,9 µs a `T=32768`.

Las nuevas recetas viven en RAM y se cargan al `Ledger` habitual. Las instantáneas y los hechos SQLite existentes conservan su formato. El test cruzado escribe en Python, abre y guarda en GMP sobre el mismo archivo y reabre en Python. También se comprobó la lectura con el Python de `dc485540`.

## STOP acotado

Para un ciclo de `p` pasadas y `R` pasadas restantes, el lector de fecha consulta `ceil(R/p)` repeticiones. Si el certificado cubre todos los cortes hasta `T`, la consulta devuelve la fecha o la decisión acotada sin reconstruir el último estado. Una salida de política dentro de la última repetición parcial exige avanzar hasta esa repetición y observar sus pasadas originales.

En las tres familias, los lectores afines, cuadráticos y geométricos pueden demostrar que el ciclo actual conserva sus políticas y que el primer cero nunca ocurre. Se evalúan sus residuos. Los lectores algebraicos conservan el horizonte de búsqueda y acreditan ausencia cuando la recurrencia es constante, se aleja del umbral o ya cubrió su cota exacta de búsqueda. La sonda dinámica auxiliar de guardas mantiene su límite en `T=257`. GMP consulta las recetas preparadas antes de hacer la pasada de prueba que usa la ruta fría.

## Mediciones

Las tres entradas fijas con horizonte `2^32` vuelven a resolverse sin carga del `Ledger`. En Python la mediana corregida estuvo entre 16,8 y 18,8 µs, frente a 238 ms–1,69 s con la cocción anticipada. GMP registró 28,2–32,4 µs, frente a 256 ms–1,01 s con la cocción anticipada.

En 21.792 consultas Python de fecha acotada, la ruta anticipada perdía 1.963 pruebas `NEVER` del motor de partida. La prueba de ciclo corta y el presupuesto dinámico de seguimiento recuperaron las 1.963 en ese lote. Las fechas encontradas coincidieron durante toda la comparación.

La revisión posterior comparó 79.401 consultas por motor con `dc485540`. Se conservaron todas las pruebas `NEVER` y coincidieron las 30.771 fechas `FOUND`. Las nuevas recetas demostraron `NEVER` en 6.985 consultas antes acotadas a `UP_TO` en Python y en 12.669 en GMP.

| Testigo caliente a `T=258` | Python anterior → actual | GMP anterior → actual |
| --- | ---: | ---: |
| Guarda con ciclo afín | 104,95 → 86,73 µs | 12,39 → 7,57 µs |
| Guarda con ciclo cuadrático | 111,32 → 89,32 µs | 12,69 → 6,73 µs |
| Guarda con ciclo geométrico | 78,20 → 62,35 µs | 10,65 → 8,04 µs |
| Guarda con ciclo algebraico | 351,47 → 209,54 µs | 25,04 → 8,23 µs |

Las mediciones pareadas usan el código de `34ea389` y `3c03319` en procesos persistentes. Las cuatro consultas pasan de `UP_TO` a `NEVER`. El cruce geométrico con primer cero en 8.000 tarda 45,52 µs en Python y 6,84 µs en GMP a `T=7999`, frente a 56,21 y 7,27 µs respectivamente. La cara del PID 18446744073693308665 prueba `NEVER` en `2^96+3` con los lectores finales. A `T=2^22`, omitir el último estado ya reducía su tiempo Python de 2,02 ms a 74,29 µs.

La reutilización temporal del grafo de pares redujo la cocción Python de la palabra 1461335 en un factor mediano de 1,44×, con los mismos 81.186 bytes y 140 nodos del `Ledger`. La reutilización nativa basada en copias quedó fuera de producción tras aumentar un 28 % el pico transitorio mediano.

Para el caso afín de cuarta política con `T=2^96+3`, GMP bajó de 61,27 a 26,85 µs de mediana en estado completo, de 6,34 a 1,24 µs en fecha acotada y de 6,19 a 1,13 µs en fecha global. Las dos fechas dieron `STOP` en el paso 2.

## Memoria de las recetas y cocción fría

Python comparte pares de observación de `STOP` y secuencias de fase dentro de cada calendario. GMP guarda los bloques de lectores en una sola arena por calendario y mantiene en cada ciclo sus propios factores. Los índices de deduplicación se liberan al terminar la cocción.

| Ruta | Memoria de receta Python | RAM retenida GMP |
| --- | ---: | ---: |
| Guardas inmutables | −25,9 % | −18,7 % |
| Caras invariantes | −37,0 % | −18,0 % |
| Cuarta política | −30,9 % | −19,1 % |

Las cifras agregan nueve WordID por ruta. En el ensayo de picos controlado, la variación individual con Python fue de −6,65 % a +2,59 %. En GMP, el mayor incremento individual del pico combinado fue +2,02 %. La cocción mediana en ciclos de CPU cambió entre −1,8 % y +1,1 % en GMP y la peor mediana de consulta caliente en Python subió un 1,1 %.

Si la ruta global fría llega a la cuarta política, Python reutiliza el informe original y, dentro del presupuesto temporal, el grafo de pares del mismo intento. El despacho mediano de los 12 casos que llegaron a esa ruta se aceleró 1,45×. En GMP, una tentativa Next puede ceder por movimiento su informe original cerrado y ramificado cuando la palabra carece de una guarda por cocinar. En el ensayo de la cadena Next, cara y cuarta política, el factor mediano fue 1,215×. Un caso que terminó en la cara retuvo temporalmente 27.375 B adicionales.

## Verificación

- El oráculo de pasadas originales comprobó por motor 235.969 estados, 199.803 consultas `STOP` acotadas y 1.730 globales en 437 WordID. Se comprobaron además 2.382 testigos con primer cero alrededor de 257, 258 y 512.
- En 21.664 consultas de caras y cuarta política, Python y GMP coincidieron en la categoría de respuesta y en las 11.017 fechas `FOUND`. Ambos conservaron todas las pruebas `NEVER` del código de partida. En 36 respuestas `NEVER` difiere el contador de pasos usados para la certificación.
- Un solo `Ledger` mantuvo 360 palabras residentes durante 10.800 comparaciones de estado o `STOP` por motor. Pasaron cinco configuraciones de orden y presupuesto entre 0 y 8 MiB, incluido el paso al evaluador exacto tras agotar la caché.
- La prueba SQLite de 27 WordID pasó 29.460 comprobaciones cruzadas de estado y `STOP` y 770 adicionales con el Python anterior. La cocción pura conservó las filas byte por byte. Las 108 segundas escrituras registraron cero bytes y los 54 checkpoints iniciales de GMP registraron cero guardados completos.

## Evaluación corta, despacho y recuperación

Para estados sin `STOP` con `T = 64` y coordenadas iniciales de hasta ocho bits, se probó el camino corto en 30 entradas de cada una de las rutas 4, 5 y 6. Los factores medianos en caliente fueron 2,23×, 1,55× y 1,90× en Python, y 5,04×, 3,64× y 4,83× en GMP. El pico incremental mediano de memoria de los enteros GMP bajó de 456, 380 y 420 B a 96, 88 y 88 B. El `Ledger` registró cero bytes nuevos en estas consultas. Hubo entradas individuales más lentas.

El despacho aprende por separado para el estado y para la fecha de cada variable. En el subgrupo difícil de una muestra de 103 PID, el tiempo total de estado bajó 2,92× en Python y 2,75× en GMP. Para la fecha bajó 3,31× y 4,83×, respectivamente. Las 309 consultas por motor conservaron el estado y las fechas finitas. La mediana del grupo de control apenas varió.

Cuando otra raíz del mismo SQLite encuentra una tabla de pruebas ampliada de 4.100 a 4.101 registros, el motor reutiliza las pruebas ya validadas cuya matriz, lector, perfil y reloj coinciden. La mediana de recuperación selectiva bajó de 273 a 67 ms en Python y de 37 a 9 ms en GMP. Un registro alterado se vuelve a validar. Se conservaron las lecturas cruzadas y el formato de las tablas.

## Censo integrado

En los últimos 2²⁵ PID L0 de 64 bits quedaban 25.081 PID pendientes, representados por 25.073 palabras. Se probó cada ruta con un `Ledger` nuevo por palabra y todas las firmas de guardas inmutables. Python y GMP admitieron las mismas 7.435 palabras, que representan 7.441 PID. Los solapamientos se descuentan en el orden de la tabla.

| Ruta | PID adicionales |
| --- | ---: |
| Lectores sobre historial | 2.594 |
| Guardas inmutables | 3.062 |
| Caras invariantes | 161 |
| Lectores afines-geométricos | 252 |
| Lectores dominantes | 945 |
| Cuarta política | 427 |
| Total | 7.441 |

De los PID nuevos, 1.339 admiten un certificado de estado completo y 6.102 admiten un certificado de fecha. Quedan 17.640 PID pendientes en el intervalo. El evaluador general sigue disponible para los estados y horizontes que las recetas especializadas no aceleran.

### Cruces tardíos

Si una salida de política depende de una fecha afín, un acumulador exterior puede tener magnitud exponencial cuando ocurre el cruce. El calendario conserva cada coordenada como un par de coeficientes de un mismo término geométrico. Elige la política siguiente comparando los pares exactamente y observa `STOP` al final de cada pasada original. Solo construye la potencia si la comparación sigue ambigua con las cotas de bits y el tamaño de la potencia queda acotado por un coeficiente ya presente.

El certificado para cualquier entrada exige que las salidas geométricas del grafo cerrado, refinado con hasta tres políticas, lleven por tramos acíclicos a ciclos terminales con lectores ordinarios. En los ciclos terminales, las coordenadas son no negativas y sus lectores por residuo deciden la presencia de un cero. Otras rutas pueden certificar una entrada concreta con una prueba acotada de repetición. En ese caso el evaluador general sigue resolviendo las entradas que la prueba declina. Las recetas de cruce tardío viven en RAM.

El barrido de los 17.638 WordID restantes encontró **40 PID adicionales** con certificado de `STOP` para todas las entradas en ambos motores. Se deduplicó mediante las membresías del SQLite original. El acumulado de la ampliación pasa de 7.441 a **7.481 PID**, con 1.339 certificados de estado y 6.142 de `STOP`. Quedan **17.600 PID** pendientes en los últimos 2²⁵ L0 de 64 bits, una cobertura del **99,9475 %** en ese intervalo. Hay otros 218 PID con recetas por entrada que siguen en el grupo pendiente.

Cada motor coincidió con el intérprete literal en 86.173 estados y 108.334 fechas acotadas sobre el residuo anterior. En los 40 certificados nuevos, la cocción mediana fue de 30,85 ms en Python y 21,36 ms en GMP. La receta retuvo una mediana de 32.603 y 20.779 bytes, respectivamente, según el `Ledger`. La consulta caliente mediana fue de 11,7 y 2,2 µs. El resultado local del censo, `build/coord-l0-20261112/evidence/phase4-census-final.json`, contiene las correspondencias entre los nuevos WordID y sus PID.

<details>
<summary>PID incorporados al censo</summary>

```text
18446744073676571204 18446744073676571205 18446744073677042213 18446744073677197733
18446744073677354797 18446744073677799165 18446744073677813781 18446744073677964298
18446744073678523305 18446744073681804307 18446744073684581369 18446744073686351142
18446744073686351146 18446744073690729769 18446744073690771241 18446744073692517827
18446744073692517831 18446744073692523047 18446744073692523051 18446744073693127693
18446744073693242941 18446744073693591889 18446744073694785997 18446744073696039839
18446744073696920017 18446744073698144791 18446744073698588713 18446744073698950301
18446744073698967391 18446744073698979055 18446744073700239394 18446744073700244614
18446744073704477625 18446744073704477629 18446744073705178147 18446744073706307887
18446744073707405961 18446744073708127273 18446744073708433108 18446744073709175001
```

</details>

## Reproducción

Ejecutar desde la raíz del worktree. El argumento de estudio apunta al `build` original y la auditoría lo abre en modo inmutable. Los resultados se escriben en el `build` del worktree.

```powershell
.\build_l0_generic.ps1 -OutputName test_l0_structure.exe
.\build.ps1 -D0 -OutputName d0-l0-structure.exe
$env:L0_GENERIC_EXE = (Resolve-Path build/l0_generic_native/test_l0_structure.exe).Path
$env:D0_CPP_EXE = (Resolve-Path build/d0-l0-structure.exe).Path
python -B -m unittest test_l0_next test_l0_immutable_guards_native test_l0_composed_face test_l0_history_four_native
python -B audit_l0_structure.py --study-build ../.. --native $env:L0_GENERIC_EXE --route all --cohort all --jobs 3 --check 30 --output build/l0_structure_audit/results.json
```

El JSON identifica las entradas y los binarios por SHA-256 y conserva las calificaciones por WordID. Una ejecución con `--cohort projected` limita la admisión a los candidatos del estudio. `--check` selecciona las palabras para pruebas literales de estado, todas las variables `STOP` y mediciones en caliente.

Para repetir el barrido de cruces tardíos, usa la misma compilación y `--route late --cohort all`. `--only` acepta el array JSON con los 17.638 WordID del residuo. Se obtiene restando de la cohorte congelada los WordID con admisión en ambos motores en el barrido automático de lectores y en las tres rutas estructurales previas. La salida conjunta cuenta como cobertura únicamente el certificado para todas las entradas. Las recetas condicionales conservan el grado 1 en `variants`. Desde la copia principal, los estudios previos están en `build`.

```powershell
python -B audit_l0_structure.py --study-build build --native $env:L0_GENERIC_EXE --route late --cohort all --only build/coord-l0-20261112/evidence/phase4-residual-wordids.json --jobs 3 --check 30 --output build/l0_structure_audit/late.json
```
