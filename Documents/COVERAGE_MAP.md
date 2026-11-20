# Cobertura L0

La partición completa y la evaluación finita de todos los L0 están descritas en
[L0_TOTAL.md](L0_TOTAL.md). Este documento detalla los certificados históricos,
que conservan su indicador `complete`; el nuevo indicador `available` incluye
la ruta general exacta de todos los componentes sin hijos.

Estado: se conservan D0, suministro finito de al menos una fuente por delta,
parejas sincronizadas y eliminación de instrucciones inactivas. Se añaden
prefijos alcanzables, parejas con producción anidada y retornos privados de
respuesta finita comparables, de un solo retardo o euclidianos, con los
certificados descritos en [FEEDBACK_METHODS.md](FEEDBACK_METHODS.md).
Python y C++ conservan los programas originales y su PID. Cada componente que
no supera ninguno de los certificados históricos conserva `complete=False`.
Puede usar un calendario plano nuevo o el ejecutor general exacto hasta `T`.

## Qué significa suministro finito

Una fuente recibe suministro finito cuando sus productores sólo pueden actuar
un número finito de veces. Esto es distinto de que su valor termine siendo
constante, de que llegue a cero y de que la delta deje de actuar.

El certificado actual se calcula sobre el programa original:

1. Inicialmente ninguna instrucción pertenece al conjunto F.
2. Se añade una instrucción cuando **todos los productores de todas sus fuentes**
   ya pertenecen a F. Una fuente sin productores satisface este requisito.
3. Se repite hasta no poder añadir instrucciones.

Las condiciones pueden retrasar o impedir actuaciones; no crean suministros y
no invalidan la prueba. Sus lecturas sí cuentan para separar componentes.

Una variable tiene suministro certificado finito si todos sus productores
pertenecen a F. Cada delta tiene exactamente cero, una o dos fuentes así
certificadas. El motor acepta directamente un componente con deltas si **todas
sus deltas tienen al menos una**. Los casos anteriores con dos fuentes finitas
conservan sus ejecutores especializados. Los DAG de reposición de Final ya
están incluidos en este cierre.

Fuera del certificado no afirmamos suministro infinito: una condición puede
desactivar un ciclo, o una delta puede ser inactiva en su corte original. La
prueba actual es suficiente y conservadora.

## La diferencia entre ciclo externo y realimentación

```text
a -> (b,c)
b -> a
delta(c,d) -> e
```

La delta no produce ninguna cantidad que vuelva a sus fuentes, pero c recibe
sumas del ciclo D0 a,b. Su fuente d sí tiene suministro finito: este componente
ya está cubierto. No se debe confundir «sin realimentación de la delta» con
«ambas fuentes tienen suministro finito».

También puede haber dos fuentes alimentadas por ciclos externos, sin que la
delta realimente ninguna. Por ejemplo dos copias independientes del ciclo
anterior que suministren c,f a `delta(c,f) -> g`.

Por otra parte, 1771, 1879, 2402 y 2420 sí contienen realimentación, pero cada
delta conserva una fuente agotable. La realimentación por sí sola tampoco
significa que el componente sea difícil.

## Partición que no deja huecos

La clasificación se aplica después de la separación existente de componentes.
No se separan grupos sólo por dibujar componentes fuertemente conexas: las dos
fuentes de un mínimo y las condiciones mutables pueden acoplarlos.

| Componente | Situación actual | Método |
|---|---|---|
| Sin deltas | Resuelto, incluidas condiciones y ciclos | Motor D0 actual |
| Todas las deltas tienen dos fuentes con suministro certificado finito | Resuelto | Motor finito actual |
| Todas tienen al menos una, pero alguna no tiene dos | Resuelto | Matrices D0 por fases con contabilidad de consumo y eventos de suministro |
| Alguna no tiene ninguna, pero retirar filas inactivas y contraer parejas deja el certificado anterior | Resuelto | Reducción exacta y los mismos motores |
| No cubierto antes, pero alcanza una cola completamente resoluble tras el prefijo certificado | Resuelto | Propagación de coexistencia y receta de la cola |
| No cubierto antes, con parejas de consumidores conjuntos y producción anidada | Resuelto si supera el certificado de fases | Mínimo, diferencias y operadores positivos; excepciones finitas certificadas |
| No cubierto antes, con bancos privados y respuestas finitas comparables por fuente y edad | Resuelto | Retornos positivos y fases de signo; admite varias deltas |
| No cubierto antes, con una delta privada y un solo retardo por retorno | Resuelto si supera el certificado de edades | Envolventes enteras; caras constantes o terminales certificadas |
| No cubierto antes, con retorno privado euclidiano y lector completo certificado | Resuelto | Cocientes exactos y reconstrucción del estado original |
| No satisface ninguno de los certificados anteriores | `complete=False`, evaluación finita disponible | Calendario plano si supera su certificado; si no, saltos locales, ciclos exactos y pasadas originales |

Las filas se leen en orden, excluyendo lo ya cubierto por las anteriores.
En la última fila hay componentes triviales, componentes con suministro finito
que el certificado no demuestra y componentes genuinamente recurrentes. No se
etiquetan todos como «infinitos».

## Ejecución de la familia ampliada

**Cada delta tiene al menos una fuente con suministro certificado finito**,
permitiendo cualquier número de instrucciones, deltas, condiciones,
cadenas, bifurcaciones y fuentes compartidas. No se exige que la otra fuente
sea finita ni que el camino de realimentación tenga una sola instrucción.

Cuando las reservas elegidas nunca se producen, mientras ninguna se agote:

- `delta(r,v) -> destinos` equivale a `v -> destinos` y registra su consumo de r.
- Una transferencia directa de r, o una delta entre dos reservas, es una barrera.
- El fondo es el D0 condicional actual. Sus matrices y trayectorias se comparten.
- Se saltan vueltas cuyo consumo acumulado es **estrictamente menor** que todas
  las reservas. La primera vuelta crítica se ejecuta completa y literalmente.

Cada vuelta crítica agota una reserva para siempre: como máximo hay tantas
vueltas críticas como reservas. Los consumos pueden ser constantes, crecientes,
geométricos o terminar antes del agotamiento. La prueba de pertenencia es la
misma; sólo cambia el método aritmético para localizar el primer umbral.

Las filas de consumo no necesitan nuevas variables en las máscaras. Si una
arista transforma y mediante M y consume B*y, la composición es:

```text
(M2,B2) o (M1,B1) = (M2*M1, B1+B2*M1)
```

Consumo constante permite división exacta; las demás matrices usan potencias y
búsqueda monótona. Un ciclo sin consumo es un fondo D0 permanente. La igualdad
con la reserva ya es crítica: puede cambiar una condición posterior.

Si las reservas tienen productores en F, sus actuaciones positivas son otras
barreras. Entre suministros se utiliza el mismo motor. Sólo instrucciones de F
pueden reactivar una reserva agotada. Si B acota sus actuaciones positivas,
hay una cota conservadora de `numero_de_reservas + 3*B` vueltas críticas.
Esto prueba finitud, pero B puede ser grande: el rendimiento requiere comprimir
las esperas con matrices, sin recorrer una vuelta por unidad de combustible.

Para decidir el primer cero se conserva exactamente una masa ponderada P de
las variables de suministro finito. Sus pesos se obtienen en orden topológico
inverso y ninguna instrucción aumenta P. Las otras cantidades pueden saturarse
en P+1 sin cambiar condiciones ni mínimos con las reservas. Las potencias
saturadas pertenecen sólo a la consulta; nunca se guardan como matrices exactas.
Se observa cero al final de una pasada completa, incluidas sus reposiciones.

Nunca se certifica un productor borrando primero las deltas. En
`delta(a,b)->c; c->(a,b)`, la ordinaria aislada actuaría una vez, mientras el
programa completo puede repetir ambas instrucciones eternamente.

## Parejas sincronizadas y ceros en los cortes

Si u,v siempre se consumen juntas y siempre se producen juntas, u-v es invariante
en **cada instrucción**. Sustituirlas por z=min(u,v) convierte su delta en una
ordinaria y permite reconstruir ambas con sus desplazamientos constantes.
Las condiciones se traducen usando el signo de u-v; no se omiten. Los tres
signos de cada pareja se preparan sólo cuando se consultan. Los desplazamientos
y resultados numéricos no se comparten por máscara de positividad.

Esta reducción vale para programas arbitrariamente largos cuando exista el
certificado. En programas de exactamente dos instrucciones delta garantiza que
el resultado sea D0 o una red de reservas nunca producidas. En programas mayores
se vuelve a clasificar numéricamente el resultado, ignorando las guardas para
el certificado de suministro. Así la aceptación es válida para todos los signos.

Otro certificado barato demuestra ceros en los cortes originales. Por ejemplo:

```text
a -> b
b -> a
delta(a,b) -> nada
```

La delta nunca actúa porque b acaba de vaciarse, para cualquier entrada y en cada
pasada. Un análisis conservador de ceros permite eliminarla. Es una reducción
semántica general, no un reconocedor del PID 145609. Se ejecuta antes de buscar
parejas, sobre el programa original: una condición falsa no demuestra un cero
y una delta no demuestra por sí sola cuál de sus fuentes se vacía.

## Censo actual de los dos rangos

La ampliación reanaliza los 638.053 PID que quedaban incompletos en la base
anterior. Los ejecutores anteriores conservan sus certificados; esa base se
abre sólo en lectura y su hash permanece igual. Los nuevos mapas son archivos
separados, con dos bits por PID.

| Intervalo, extremo derecho excluido | Completos | Aún incompletos | Nuevos completos |
|---|---:|---:|---:|
| [1, 2^24) | 16.688.941 | 88.274 | 86.603 |
| [2^32-2^24, 2^32) | 16.550.817 | 226.399 | 236.777 |
| Total | 33.239.758 | 314.673 | 323.380 |

Esto representa el **99,0622 %** de los 33.554.431 programas de esos intervalos.
Se cotejaron 10.009 PID con la API nativa, repartidos entre casos previamente
resueltos, nuevos admitidos y todavía pendientes, sin discrepancias. El informe
[census_feedback_plan.json](../Information/census_feedback_plan.json) contiene las cuentas por
certificado, los hashes y los primeros diez pendientes:
180619, 184507, 188395, 191936, 192283, 193040, 196171, 200059, 201685 y 201793.

```powershell
python -B census_feedback_plan.py
python -B census_feedback_plan.py --validate-native
```

## Censo anterior usado como base

Espacio: PID **L0**, sin límite de deltas ni variables. No son los índices del
lenguaje canónico con hijos.

| Intervalo, extremo derecho excluido | Programas completos | Parciales | Ningún componente resuelto | Total |
|---|---:|---:|---:|---:|
| [1, 2^24) | 16.602.338 | 41.917 | 132.960 | 16.777.215 |
| [2^32-2^24, 2^32) | 16.314.040 | 153.210 | 309.966 | 16.777.216 |
| Total | 32.916.378 | 195.127 | 442.926 | 33.554.431 |

PID 0 no es válido. El informe incluye además PID 2^24, completo, por si se
prefiere contar exactamente los primeros 2^24 PID positivos.

La revisión anterior cubría el **98,098454 %** de estos programas completos: **3.387.683 más**
que la revisión `dc54a83`. Las categorías pendientes suman **638.053**.
El censo conserva ambas por separado:
un programa parcial ya aprovecha sus componentes resueltos.

Aquella cifra sustituyó las predicciones anteriores: se reclasificó después
de ambas reducciones y el evaluador aplica esos mismos certificados. Los primeros
100.000 PID L0 ya quedan cubiertos completos. No se simulan todas las entradas
del censo: se demuestra estructuralmente la pertenencia y se cotejan los
clasificadores con las API de ejecución y pruebas numéricas independientes.

## Reproducir y consultar la base anterior

El clasificador C++ no cocina matrices ni mantiene un Pool por PID. El recorrido
final tardó 11,52 segundos en esta máquina. Su máximo working set observado fue
aproximadamente 7 MiB; el proceso coordinador Python se mide por separado.
Los dos mapas usan juntos **8 MiB**, dos bits por PID, dentro de SQLite.

```powershell
.\census_l0_build.ps1
python -B census_l0.py --validate --samples 20000
python -B census_l0.py --run
python -B census_l0.py --query 2420
python -B -m unittest -v UTests.test_census_l0
```

Los archivos `census_l0_32m.json` y `census_l0_validation.json` conservan cuentas,
ejemplos, hashes, convenciones y controles. Se cotejaron 21.006 programas contra
un clasificador Python independiente y 1.001 con la API del motor. El conteo
D0 sin condiciones coincide con
el algoritmo combinatorio independiente en ambos intervalos completos.

La base predeterminada es `build/census_l0.sqlite3`: dos filas, una por rango.
Cada consulta de estado lee un byte del BLOB, no millones de filas.
Para compartir archivo con la caché numérica, se añade el censo a una caché del
motor previamente inicializada mediante `--database ruta`. Guardar y recuperar
el motor conserva esa tabla adicional.

## Después de esta tanda

Para lo restante hay que distinguir fuentes alimentadas por bucles D0 externos
y circuitos que incluyen deltas, manteniendo condiciones y orden de ejecución.
Las componentes fuertemente conexas describen dónde circulan cantidades; no
demuestran por sí mismas un método rápido.

Un núcleo cerrado que no duplica cantidades pierde masa en cada delta positiva.
Eso prueba que hay finitas actuaciones delta, pero la cota puede depender de
las cantidades iniciales: no basta para prometer velocidad. Cuando el núcleo
queda reducido a dos cantidades móviles, los retornos euclídeos ofrecen un
siguiente certificado amplio. El núcleo no duplicante de hasta tres variables
leídas de Final es un precedente general; los reconocedores históricos de tres
instrucciones concretas no equivalen a resolver todos los circuitos mayores.
