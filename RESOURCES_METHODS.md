# Qué resuelven las nuevas familias L0

Las tres ampliaciones conservan el programa original y su PID. Se aplican a los
componentes independientes de un L0: uno puede estar resuelto aunque otro siga
pendiente. Las optimizaciones de esta tanda no cambian ese criterio de cobertura.

El clasificador aplica los certificados en este orden. Las propiedades pueden
solaparse; la etiqueta de cada componente corresponde al primer certificado
que lo admite.

| Etiqueta | Condición de admisión |
|---|---|
| D0 | No contiene deltas. |
| Irreponible estricto | Ninguna fuente de sus deltas tiene productores. |
| Delta finito | Todas sus instrucciones delta pertenecen al cierre F. |
| Reservas | Cada delta tiene alguna fuente cuyos productores están todos en F. |
| Reducido | Tras retirar filas inactivas y contraer parejas, admite el certificado numérico anterior o queda D0. |
| Pendiente | No satisface ninguno de esos certificados. |

La condición se comprueba para todas las deltas del componente. Un componente
pendiente puede contener deltas con fuentes finitas: basta que otra delta no
tenga una fuente certificada y que las reducciones no resuelvan ese obstáculo.
Los demás componentes independientes del programa conservan sus soluciones.

En los ejemplos, `a -> (b,c)` vacía a y suma su cantidad a b y c. Una instrucción
`delta(a,b) -> c` resta `min(a,b)` a ambas fuentes y suma ese mínimo a c.
`si g,h` exige que ambas condiciones sean positivas en el momento de ejecutar
esa instrucción. Se observa la terminación al acabar una pasada completa.

## Una fuente de suministro finito en cada delta

Una fuente tiene suministro finito certificado si sus productores sólo pueden
actuar un número finito de veces. Esto no significa que su valor actual sea
pequeño, que vaya a llegar a cero ni que una delta sólo actúe una vez.

El certificado se obtiene por productores, sin probar entradas concretas:

1. Una instrucción cuyas fuentes no tengan productores entra en F.
2. Se añade una instrucción cuando todos los productores de todas sus fuentes
   ya estén en F.
3. Se repite hasta cerrar el conjunto.

Si una instrucción actúa positivamente, deja vacía alguna fuente. Para volver a
actuar necesita una reposición intermedia. Por tanto, si sus productores tienen
cotas finitas de actuaciones, ella también. Las condiciones pueden retrasar o
impedir actuaciones, pero no crear suministro. Sus lecturas sí se conservan al
separar componentes y al ejecutar el programa.

Una cota estructural posible es `B_i = 1 + sum(B_j)` sobre los productores
distintos de las fuentes de i; el orden de construcción de F permite calcularla.
Entonces `B_F = sum(B_i)` acota las actuaciones positivas de F. Esta cota no
indica cuándo se cumplirán las condiciones: una única actuación puede esperar
muchas pasadas o no llegar a ocurrir.

Una variable está certificada cuando todos sus productores pertenecen a F.
El componente se admite si cada delta tiene al menos una fuente así certificada.
La otra fuente puede pertenecer a un ciclo D0 que crezca indefinidamente. También
se permiten varios deltas que compartan una reserva y suministradores finitos
que repongan varias reservas a la vez.

Por ejemplo:

```text
delta(a,r) -> b
b -> a
s -> r  si g
```

s nunca se produce, por lo que su transferencia sólo puede actuar una vez.
r recibe suministro finito, aunque a y b realimenten la delta. En estas tres
instrucciones g es constante. Si se inserta el ejemplo en un programa con un
reloj D0 que modifique g, la recarga puede esperar muchas pasadas; si su condición
nunca se cumple, no se inventa una recarga ni se gasta esa reserva por anticipado.

El certificado examina todos los productores originales. No basta con encontrar
uno finito, ni con borrar las deltas y observar que las ordinarias restantes
se agotan. En `delta(a,b)->c; c->(a,b)`, ambas instrucciones pueden repetirse
para siempre. Ese ejemplo se resuelve por la reducción de parejas explicada
después, mediante una prueba distinta.

F es un cierre estricto y suficiente. Su construcción no incorpora recursivamente
la garantía de una delta que sólo resulta finita mediante el propio método de
reservas. Por ello no caracteriza todos los componentes cuyas deltas actúan
un número finito de veces; véase el ejemplo de suministro entre deltas al final.

## Cómo se transforma el problema en D0 por tramos

Se elige un conjunto de reservas certificadas que toque todas las deltas.
Mientras una reserva r siga positiva y ninguna instrucción la reponga:

```text
delta(v,r) -> destinos
```

equivale a transferir v por completo y registrar cuánto ha consumido de r.
Esta equivalencia sólo se usa antes de alcanzar la reserva disponible. Una
transferencia de la propia reserva, una delta entre dos reservas elegidas o una
reposición positiva marca el final del tramo seguro.

El fondo conserva el orden de las instrucciones y sus condiciones. Para un
bloque seguro se guardan dos operadores:

```text
y_siguiente = M*y
consumo     = B*y
```

M es una matriz D0 ordinaria. B contiene una fila de consumo por reserva, sin
añadir variables observadoras a la máscara de positividad. La composición es:

```text
(M2,B2) después de (M1,B1) = (M2*M1, B1+B2*M1)
```

Se saltan únicamente pasadas cuyo consumo acumulado sea estrictamente menor que
todas las reservas positivas. La primera pasada que alcance una reserva se
ejecuta completa con el programa original. La igualdad ya es crítica: una
reserva puede quedar cero y cambiar una condición posterior de esa misma pasada.
También puede vaciarse y recargarse antes de la frontera; ese cero intermedio
no cuenta como terminación.

Si las reservas nunca se producen, cada pasada crítica agota alguna para
siempre. Hay como máximo tantas pasadas críticas como reservas. Cuando existen
recargas finitas, sólo F puede reactivar una reserva agotada. Si B_F acota las
actuaciones positivas de F, una cota conservadora de pasadas críticas es
`numero_de_reservas + 3*B_F`. No se itera una vez por unidad de combustible.

La cota cuenta dos casos. Las pasadas con alguna actuación positiva de F son
como máximo B_F. Si no actúa ninguna instrucción de F, una pasada crítica agota
alguna reserva y ninguna puede reponerse en ella. Hay inicialmente como máximo
una etapa positiva por reserva; cada actuación de F puede reactivar a lo sumo
dos, porque una instrucción tiene como máximo dos destinos. Esto añade como
máximo `numero_de_reservas + 2*B_F` pasadas críticas. Las pasadas literales que
se eligen por conveniencia para un horizonte pequeño, o para recorrer un
transitorio del fondo D0, no son eventos adicionales de este argumento
matemático. Un calendario del fondo puede detectar transferencias que sólo son
finitas mientras las deltas están desactivadas; no deben confundirse con las
instrucciones certificadas en F sobre el programa original.

## 1771, 1879, 2402 y 2420

Estos son PID del sublenguaje **L0**, sin límite de deltas ni de variables.
No son índices del lenguaje canónico con hijos.

**1771** decodifica como:

```text
a -> b
delta(b,r) -> a
```

Con `(a,b,r)=(3,0,10)`:

| Pasadas | a | b | r |
|---:|---:|---:|---:|
| 0 | 3 | 0 | 10 |
| 1 | 3 | 0 | 7 |
| 2 | 3 | 0 | 4 |
| 3 | 3 | 0 | 1 |
| 4, crítica | 1 | 2 | 0 |
| 5 | 0 | 3 | 0 |

El consumo estable es 3 por vuelta: el primer agotamiento se obtiene mediante
una división entera. La pasada crítica y la posterior explican por qué el
primer cero de r es 4 y el de a es 5. **1879** añade una segunda salida a la
delta; el mismo consumo permite resolverla, acumulando también esa salida.

**2402** tiene el orden:

```text
delta(a,r) -> c
c -> a
```

Con `(a,r,c)=(3,10,2)`, la primera pasada deja `(5,7,0)`, la segunda `(5,2,0)`
y la tercera `(5,0,0)`. El primer consumo es 3; los siguientes son 5 hasta la
pasada crítica. No se puede aplicar el cociente estable sin respetar el arranque.
Después del agotamiento, a permanece positiva: una reserva agotada no implica
que todas las variables terminen en cero.

Tampoco hay que confundir primer cero con agotamiento permanente. En
`delta(a,r)->b; b->a; s->r si g; u->g`, desde
`(a,r,b,s,g,u)=(2,1,0,5,0,1)`, r vale cero en la frontera 1 y cinco en la 2.
La consulta de primer cero termina en 1; una evaluación hasta T=2 debe conservar
y ejecutar la recarga posterior.

**2420** es:

```text
delta(a,r) -> c
delta(c,s) -> a
```

a+c es invariante. Si las reservas permiten una pasada segura, ésta deja
`(a,c)=(a_inicial+c_inicial,0)`. La primera pasada consume respectivamente
`a_inicial` y `a_inicial+c_inicial`; las siguientes consumen esa suma de ambas
reservas. Por ejemplo, desde `(a,r,c,s)=(3,10,0,11)`:

| Pasadas | a | r | c | s |
|---:|---:|---:|---:|---:|
| 0 | 3 | 10 | 0 | 11 |
| 1 | 3 | 7 | 0 | 8 |
| 2 | 3 | 4 | 0 | 5 |
| 3 | 3 | 1 | 0 | 2 |
| 4, crítica | 3 | 0 | 0 | 1 |

La segunda reserva conserva una unidad, pero ya no recibe un portador: el
programa queda fijo. El algoritmo no supone que todas las reservas se gastarán.
Anillos más largos y reservas compartidas usan el mismo método, sin reconocer
un PID concreto ni exigir exactamente dos instrucciones.

## Los atajos de consumo cambian el coste, no la cobertura

En un ciclo de máscaras, M conserva el soporte de entrada. Una fila b de B
observa el consumo de una vuelta. Las comprobaciones algebraicas se restringen
a las columnas positivas de ese soporte y se hacen con coeficientes exactos.

* Si `b*M=b`, el consumo es constante. Una división localiza la vuelta crítica.
* Si `b*M=q*b`, el consumo de k vueltas es
  `b*y * (q**k-1)/(q-1)`; q=1 usa el caso anterior. El cruce usa logaritmos
  enteros exactos, incluyendo las fronteras inmediatamente antes y después de
  una potencia. No hay logaritmos de coma flotante.
* Con `N=M-I`, si las filas `b*N**j` son no negativas y finalmente se anulan,
  el consumo es `sum(comb(k,j+1) * (b*N**j)*y)`. El caso cuadrático usa raíz
  cuadrada entera. Los grados mayores usan cotas y Newton entero con verificación
  del cruce. Se limita el coste del reconocimiento; el resto conserva el método
  general.
* Cuando cada fila del núcleo copia una sola coordenada con coeficiente uno,
  el estado sigue un grafo funcional: hay un transitorio y ciclos numéricos.
  No hace falta recorrer el mínimo común múltiplo de sus períodos. Las sumas
  de cada ciclo y su tasa media exacta sitúan el cruce en una ventana cuyo
  ancho depende de las longitudes de esos ciclos, no de los bits de combustible.
* Para cualquier otro consumo no negativo, la búsqueda por potencias mantiene
  el estado y el débito del prefijo ya seguro. Prueba bloques de tamaño
  `2**j` de mayor a menor y acepta sólo los seguros. Evita volver a calcular
  desde el origen cada candidato de una bisección.

También puede ocurrir que los valores alternen entre dos fases y que el
observador de una vuelta no admita las fórmulas anteriores, aunque sí lo haga
el de dos vueltas. Se prueba esa composición cuando el método general resulta
costoso: `M2=M*M`, `B2=B+B*M`. Sólo se utiliza si las comprobaciones algebraicas
certifican el atajo sobre esa composición. Por ejemplo:

```text
a_siguiente = b+c
b_siguiente = a
c_siguiente = c
consumo     = a
```

Después de `2*k` vueltas el estado es `(a+k*c,b+k*c,c)` y el consumo acumulado
es `k*(a+b)+k*k*c`. Después de `2*k+1` vueltas el estado es
`(b+(k+1)*c,a+k*c,c)` y el consumo añade `a+k*c`. Se puede resolver el cruce con
una raíz cuadrada entera en vez de construir miles de potencias.

El agrupamiento no cambia qué pasadas existen: sólo salta bloques cuyo consumo
completo sea estrictamente seguro. Todos sus prefijos son seguros porque los
consumos no son negativos. Al acercarse al agotamiento se vuelve a las fases
originales; se conservan los horizontes impares, las condiciones y los ceros
que puedan aparecer entre las dos vueltas agrupadas.

El crecimiento de las cantidades D0 puede ser permanente. Por ejemplo:

```text
delta(a,r) -> u
u -> a
b -> (v,w)
v -> b
w -> a
```

Con u, v y w inicialmente cero, cada pasada incrementa a en b, incluso después
de agotarse r. Antes del agotamiento el consumo es
`k*a_inicial + comb(k,2)*b_inicial`. Se obtiene el
primer cero de r sin iterar ese número de pasadas, y se conserva el crecimiento
posterior de a. No se confunde «se acabaron las deltas» con «el D0 quedó fijo».

## Primer cero sin construir cantidades desmesuradas

Sea V el menor conjunto que contiene las reservas R y que incluye todas las
fuentes numéricas de cualquier instrucción con algún destino en V. Las guardas
no entran por el mero hecho de ser leídas. Por construcción, una instrucción
que escribe V sólo lee cantidades de V: no puede inyectar una cantidad saturada
del exterior. El certificado por productores hace acíclica esa parte.

Se asignan pesos enteros positivos W, en orden topológico inverso, de modo que
el peso de cada fuente cubra la suma de pesos de sus destinos en V. Así:

```text
P = sum(W[v]*valor[v])
```

no aumenta en ninguna instrucción original. Las condiciones no invalidan la
desigualdad: una instrucción deshabilitada simplemente no modifica P.

Para decidir ceros se mantienen las cantidades de V exactamente y se saturan
las demás en `P+1`. El invariante es preciso: fuera de V, el valor es exacto o
tanto el valor real como su representación son mayores que el P actual. Todo
mínimo toca una reserva de R y vale como máximo P. Si una delta resta m a una
fuente exterior, no puede escribir V y hace disminuir P al menos en m. Por
ello, una representación saturada sigue siendo al menos
`P_anterior+1-m >= P_nuevo+1`; no aparece un cero falso. Las transferencias D0
y las condiciones también conservan el invariante por positividad. Esta
saturación sirve para ceros y umbrales; `apply` devuelve cantidades exactas.

M y B se internan con coeficientes exactos derivados del programa. En Python,
`_Capped` y sus cuadrados sólo viven en el diccionario local `capped` de la
consulta; no pasan por el internado de operadores. SQLite recorre los
operadores exactos del pool, no ese diccionario. Una prueba saturada que cruza
el umbral sólo decide `consumo >= reserva`: su estado especulativo no se usa
como salida real ni se persiste. C++ mantiene la misma separación.

Cuando P llega a cero, las reservas y todos sus posibles suministradores quedan
agotados. Las deltas no volverán a actuar. Desde ahí se reutiliza directamente
el motor D0 ordinario, con sus componentes y su caché. Ese fondo puede seguir
creciendo o tener ciclos; no se lo sustituye por una constante.

Hay otro intervalo útil: todas las reservas están cero, pero P sigue positivo
porque queda algún suministrador. Hasta la primera reactivación, las deltas
están deshabilitadas y el programa se comporta como su fondo ordinario. Se usan
los calendarios de ese D0 para buscar las próximas transferencias finitas y
sus condiciones en los cortes originales. Los relojes independientes pueden
conservar sus períodos por separado; no hace falta materializar todo su período
conjunto para esperar una recarga. El salto termina antes de la pasada que
pueda reactivar una reserva, y esa pasada vuelve a ejecutarse con las deltas
originales. Este atajo también tiene una ruta general cuando su preparación
no resulta ventajosa.

## Parejas sincronizadas

Si u y v aparecen siempre juntas como fuentes y siempre juntas como destinos,
`u-v` es invariante en cada corte. Se sustituyen por `z=min(u,v)` y se conservan
sus desplazamientos constantes para reconstruir la salida.

Por ejemplo:

```text
delta(u,v) -> (p,q)
delta(p,q) -> (u,v)
```

se convierte en `z -> w; w -> z`. Desde `(u,v,p,q)=(7,2,4,1)`, el cociente
parte de `(z,w)=(2,1)` y termina en `(3,0)`. Los desplazamientos 5 y 3 permiten
reconstruir `(8,3,3,0)`.

Las condiciones no se pierden: si u-v es positivo, u siempre es positiva; en
otro caso, una condición sobre u equivale a comprobar z. Para v se aplica la
regla simétrica. Si ningún miembro de una pareja aparece como condición, sus
tres signos comparten una sola receta. Si sólo se observa un miembro, bastan
dos casos. Los valores concretos de las diferencias siguen perteneciendo a
la entrada y no se convierten en respuestas compartidas por máscara.

Después de contraer las parejas se vuelve a comprobar el certificado numérico.
La reducción no permite declarar resuelto cualquier circuito de deltas.

## Instrucciones inactivas en su corte

```text
a -> b
b -> a
delta(a,b) -> destino
```

La delta nunca actúa porque b acaba de vaciarse, para cualquier entrada. Puede
retirarse antes de clasificar el componente. El análisis conserva sólo ceros
demostrados: una transferencia condicionada no demuestra que su fuente haya
quedado cero, y una delta no demuestra por sí sola cuál de sus fuentes se vació.
El programa original y su índice siguen conservándose.

## Qué sigue fuera

Por ejemplo:

```text
delta(a,b) -> c
d -> (a,b)
delta(a,c) -> d
```

Todas las fuentes tienen productores recurrentes y no hay parejas sincronizadas
que reduzcan el circuito al certificado anterior. Este componente sigue pendiente.
Eso no afirma que no termine ni que todos los pendientes sean difíciles: sólo
que estos métodos no lo certifican. Hay que estudiar otros invariantes y retornos
sin atribuirles las garantías de las reservas agotables.

Otro ejemplo pendiente es `delta(a,b)->c; c->(a,d); d->b`. Desde
`(a,b,c,d)=(1,1,0,0)` repite exactamente ese estado en cada frontera, aunque
la delta actúa positivamente en todas las pasadas. a y b se reponen en
instrucciones distintas, por lo que no forman una pareja sincronizada en cada
corte. Un estado fijo en las fronteras no demuestra suministro finito.

También hay componentes realmente finitos en sus deltas que necesitan otro
certificado. El PID L0 `655841392100` es:

```text
delta(a,r) -> s
delta(s,b) -> a
b -> (t,u)
t -> b
u -> b
```

r nunca se produce, así que la primera delta entrega a s como máximo r inicial.
El suministro total disponible para la segunda delta es, por tanto, como máximo
`r_inicial + s_inicial`. Ambas deltas actúan positivamente sólo un número finito
de veces, aunque el D0 restante pueda crecer. El cierre estricto F no obtiene
esa conclusión: a y b tienen productores recurrentes, y s procede de una delta
que no entró en F. El componente sigue pendiente. Propagar la garantía de reserva
de la primera delta para certificar la segunda ampliaría la cobertura y no se
ha incluido en estas optimizaciones.

Incluso dentro de la cobertura, el número de máscaras D0 puede ser grande y una
salida exacta puede tener muchos bits. Los atajos evitan costes innecesarios;
no prometen tiempo constante ni optimalidad universal.

El atajo algebraico de dos vueltas reconoce alternancias de dos fases. Un ciclo
de tres o más fases con alimentación creciente puede conservar la búsqueda por
potencias; sigue cubierto por el certificado general. Los grafos que únicamente
copian coordenadas sí admiten cualquier período mediante sus sumas de órbitas.
De igual modo, el calendario de recargas evita períodos conjuntos cuando las
reservas están vacías; una trayectoria condicional con reservas activas puede
necesitar todavía su ciclo conjunto de máscaras.

## Caché y SQLite

Se comparten las matrices exactas, consumos, aristas por máscara, bloques,
reducciones y recetas. Las reservas disponibles, los desplazamientos numéricos,
los umbrales y las matrices saturadas son datos de cada consulta. Python y C++
con GMP conservan el formato compartido de SQLite y la numeración original.

Las pruebas de `test_resource_optimizations_math.py` usan sumas geométricas,
binomiales e invariantes independientes del evaluador para verificar los
umbrales exactos, las pasadas críticas, los signos de las parejas y el D0 que
sigue evolucionando después del agotamiento.

La preparación también se adapta al horizonte: en Python, si sólo quedan una
o dos pasadas, las reservas están vacías y queda suministro finito, un programa
de hasta 32 instrucciones termina mediante pasadas literales cuando aún no
ha preparado su calendario. Un calendario ya aprendido se reutiliza. El límite
conservador evita el coste caliente observado en palabras largas al aplazar
esa preparación. Es una decisión de coste; la cobertura y la semántica son
idénticas en ambas rutas.

## Decisiones de coste comprobadas

Los ensayos distinguen la primera entrada, repeticiones, entradas nuevas con
otra máscara y alternancia entre máscaras. Una mejora para una sola entrada
repetida no basta para adoptar un atajo.

* Un macro aprendido con combustible enorme encarecía las consultas de cuatro
  o siete pasadas. El horizonte se comprueba antes de reutilizarlo; para un
  horizonte acotado, un consumo que sigue siendo seguro permite terminar sin
  calcular una raíz que no afecta a la respuesta.
* Con dos reservas de tamaños muy distintos, Python evita preparar o consultar
  el macro cuando una reserva que está consumiéndose tiene presupuesto pequeño.
  La decisión de C++ conserva su ruta medida con GMP: el mismo reparto de
  trabajo no tiene el mismo coste en ambos lenguajes.
* Omitir la comprobación literal de una cola D0 ya preparada aceleraba algunas
  colas infinitas, pero encarecía una máscara nueva que se estabiliza en una
  pasada: en un control, de unos 0,74 a 1,82 microsegundos. Se descartó.
* Memorizar sólo la última máscara de esa comprobación mejoraba repeticiones,
  pero una alternancia real entre dos máscaras pasó de 2,30 a 2,66 microsegundos.
  También se descartó. Ese resultado evita introducir un caché adicional sin
  una ventaja suficiente.
* La optimización durante el enlace con MSVC (`/GL`, `/LTCG`, `/OPT:REF`,
  `/OPT:ICF`) sólo redujo el ejecutable de 898.048 a 896.000 bytes. En seis
  cargas, once muestras alternadas y 16 magnitudes por carga, las aplicaciones
  variaron entre −4,4% y +2,3%, sin una mejora general. El candidato pasó 37
  pruebas dirigidas, pero se conservó la compilación habitual ya validada.
  El ejecutable inicial `5072aae`, con las mismas opciones habituales, ocupaba
  798.208 bytes: la reducción de memoria de las cachés tiene un coste de código.

Permanece un intercambio de costes pequeño en la preparación de parejas. En un
control dirigido de 21 rondas, el caso de dos parejas pasó de 132 a 148
microsegundos para análisis, preparación y primera aplicación en Python;
las aplicaciones siguientes bajaron de 4,04 a 3,28 microsegundos. Con la misma
entrada, unas 21 consultas posteriores amortizan esa diferencia. Con entradas
de signos distintos, la receta compartida evita además preparar un modo por
combinación: un ensayo de 32 parejas y 1.024 entradas conservó un único modo,
frente a 1.024 del código inicial. Esas medidas son locales y no constituyen
una garantía de mejora para cada primera consulta.

`resource_optimizations_benchmarks.json` conserva las muestras alternadas contra
5072aae y separa análisis, preparación y primera aplicación de las consultas
calientes. `resource_optimizations_memory.json` mide por separado la memoria
solicitada por GMP y C++, incluyendo la liberación completa del motor; no son
medidas de RSS ni incluyen las cabeceras del asignador. Los metadatos adicionales
pueden aumentar unos cientos de bytes ciertos casos pequeños, aunque las
trayectorias y potencias grandes ocupen mucho menos.

La auditoría de PID comprueba la clasificación contra los mapas persistidos y
usa semántica literal hasta 257 pasadas. Un resultado ausente más allá de ese
horizonte se registra como `beyond_257_not_validated`; describe el alcance del
oráculo, no una respuesta desconocida del evaluador. Las pruebas algebraicas
independientes comprueban además combustibles y horizontes enormes.

## Resultados de esta optimización

Comparación local contra `5072aae`: siete muestras alternadas, afinidad de CPU
fijada para el motor nativo y tiempos calientes sin IPC. En los 23 programas
pequeños, la media geométrica de tiempo actual/anterior es 0,528 en Python y
0,425 en C++. No representa una media de todos los PID ni garantiza una mejora
para cada entrada.

| Aplicación caliente | Python anterior → actual, µs | C++ anterior → actual, µs |
|---|---:|---:|
| 1771 | 50,24 → 18,19 | 3,81 → 2,44 |
| 2420 | 22,71 → 17,18 | 4,19 → 2,32 |
| Relojes 11 y 13, T=31 | 95,06 → 27,32 | 45,84 → 3,57 |
| Consumo Fibonacci, 128 reservas | 9.614,5 → 825,7 | 644,13 → 29,27 |

Los casos grandes se informan por separado. En un consumo polinomial de dos
fases con combustible de 5.001 bits, el tiempo Python pasa de unos 19,3 segundos
a 139 microsegundos, y C++ de 2.272 a 10 microsegundos. Es un caso construido
para comprobar el coste de la búsqueda general frente a la fórmula exacta;
no se extrapola esa proporción a programas corrientes.

La memoria nativa retenida solicitada por C++ y GMP, sin cabeceras del asignador,
pasa de 8.852.804 a 138.955 bytes en los relojes T=31, de 10.695.958 a 396.954
bytes en las 128 reservas, y de 26.363.661 a 27.253 bytes en el caso polinomial
de 5.001 bits. Los 37 casos de memoria liberan todo el incremento atribuible
al motor al destruirlo. Los informes conservan también los casos pequeños
donde aumentan algunos metadatos y el coste frío de preparación.

La auditoría nativa final de `resource_optimizations_exhaustive.json` terminó
PASS sobre los intervalos L0 `[1,2**24)` y `[2**32-2**24,2**32)`: 33.554.431
clasificaciones idénticas a los dos mapas SQLite del censo. En conjunto siguen
resueltos 32.916.378 programas completos (98,098454%); quedan 195.127 parciales
y 442.926 pendientes. Las familias de recursos y reducción intervienen en
3.387.683 programas completos. Esta tanda optimiza esos certificados sin
ampliar su cobertura.

| Certificado del componente, en el orden de prioridad inicial | Apariciones en ambos intervalos |
|---|---:|
| D0 | 11.287.695 |
| Irreponible estricto | 17.052.398 |
| Delta finito | 15.068.620 |
| Reservas | 3.047.912 |
| Reducido | 339.808 |
| Pendiente | 638.053 |

Son apariciones de componentes, no componentes únicos ni programas: un
programa puede aportar varios. Las etiquetas son disjuntas por su prioridad;
no se pretende estimar con estos intervalos la densidad de todo L0.

Los programas completos se contrastaron con cinco clases de entrada cada uno:
164.581.890 entradas, 1.152.073.230 aplicaciones hasta T=257 y 164.581.890
repeticiones calientes. El oráculo confirmó 751.283.273 primeros ceros y
603.715.417 respuestas NEVER mediante pruebas independientes. Otros 2.298.625
resultados más allá de T=257 quedan explícitamente sin validar por ese oráculo.
Las pruebas algebraicas y la campaña diferencial de 100.000 candidatos son
complementarias. La suite final pasa 407 pruebas con MSVC y 407 con Clang,
393 con ASAN y 81 sin SQLite; el informe de validación identifica las 14
exclusiones ASAN debidas al fallo previo de excepciones del entorno Windows.
