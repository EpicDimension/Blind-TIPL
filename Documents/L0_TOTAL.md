# Evaluación total de L0 con horizonte finito

El PID y la semántica de las instrucciones no cambian. Python y C++ con GMP
pueden evaluar cualquier programa sin hijos hasta un `T` natural finito,
incluyendo una variable opcional de terminación. Los certificados deciden
qué saltos se pueden hacer; su ausencia conserva la ejecución exacta de las
instrucciones originales.

Esto distingue tres propiedades que conviene mantener separadas:

| Propiedad | Significado |
|---|---|
| `analysis.available` | Existe evaluación exacta hasta cualquier `T` finito; todos los L0 sin hijos la tienen. |
| `analysis.complete` | Todos los componentes tienen uno de los certificados históricos de resolución; conserva su significado anterior. |
| Aceleración global admitida | Un certificado cubre todas las entradas del componente mediante un calendario con dominio cuantificado o un control cerrado con lectores exactos. La garantía puede cubrir solo el primer cero. |

Una consulta puede acelerar aunque su componente no tenga un certificado global.
Una ejecución correcta con una entrada concreta tampoco certifica todas las demás.

## Partición completa, con prioridades explícitas

Primero se conserva la separación por escrituras, lecturas, condiciones y
llamadas. Una delta y sus dos fuentes permanecen acopladas; una condición mutable
también puede impedir una separación que parecería válida mirando sólo las sumas.
Las componentes independientes se evalúan hasta la misma fecha real de parada.

La siguiente tabla se aplica a cada componente excluyendo las filas anteriores.
Por tanto, su complemento final está definido sin enumerar familias especiales.

| Parte del espacio | Ruta |
|---|---|
| D0, uniforme o condicional | Matrices, caras perezosas y trayectorias de máscaras; separación de transferencias finitas cuando tiene certificado. |
| Deltas con certificados históricos | Reservas y eventos, reducciones, parejas, prefijos y retornos descritos en `COVERAGE_MAP.md` y `FEEDBACK_METHODS.md`. |
| Resto con control cerrado plano, dominio numérico certificado y todos los lectores requeridos certificados | Calendario completo de fases, con salidas reconstruidas en los cortes originales. |
| Resto con ciclos simples y lectores constantes o lineales, en el grafo de políticas o en su historial de dos políticas | Calendario exacto sin cota de flujo. También puede decidir primer cero sin horizonte. |
| Ciclos simples de grado dos con prueba matricial, en el grafo de políticas o en su historial de dos políticas | Calendario cuadrático exacto para estado y primer cero. |
| Ciclos geométricos sólo en componentes terminales, con los demás ciclos certificados | Calendario de primer cero que conserva únicamente el estado necesario al entrar al ciclo terminal. |
| Resto con potencial entero por PC tras un prefijo de ceros invariantes | El potencial estricto acota el débito delta y reutiliza el calendario de flujo. El débil decide fechas en un cociente finito. |
| Ciclos geométricos con posibles salidas tempranas certificadas | Se calcula el primer fallo de política y se reconstruye el bloque crítico cuando se cruza a otra componente. |
| Ceros o igualdades inductivas en la frontera | Tras el prefijo original, la base simbólica reducida puede admitir un calendario existente. |
| Lectores con dos raíces algebraicas reales | Una recurrencia entera por paridad acota el primer fallo de cada comparación, incluido el primer cero. |
| Grafo que se vuelve plano con tres políticas consecutivas | Se reutilizan los calendarios afines, cuadráticos o de fecha geométrica terminal. |
| Resto con control cerrado que no admite ese calendario, plano o no plano | Ejecutor general, con certificados y saltos locales, detección exacta de ciclos del núcleo y ejecución literal cuando hace falta. |
| Análisis de control que agota su presupuesto | El mismo ejecutor general; se registra `DEFERRED`, sin declarar cerrado el subgrafo visitado. |

“Plano” significa que las componentes fuertemente conexas del grafo de control
son ciclos simples o vértices acíclicos. El grafo puede tener varios ciclos y
salidas. “No plano” permite bifurcaciones recurrentes. Estas son propiedades del
control original, distintas de que el grafo de suministro tenga un ciclo.

El análisis usa desigualdades enteras exactas. Sólo retira una cara o transición
si demuestra su imposibilidad. Una consulta de factibilidad inconclusa conserva
la arista. Si falla el presupuesto del grafo completo, el resultado es diferido.

## Saltos de fase por consulta

Python y C++ con GMP proponen un bloque de pasadas a partir de sus decisiones
en los PC originales. Las diferencias finitas del estado certifican una fase
polinómica y sus lectores determinan el primer cambio de política. Una
recurrencia no negativa que conserva las decisiones también puede certificar
una fase permanente y responder `NEVER` sin construir su estado. La prueba
comprueba los lectores de cada decisión y `STOP` entre las pasadas del bloque.
Las comprobaciones recorren el bloque por tramos y reutilizan las búsquedas
de raíces de lectores idénticos. Así se limita la memoria temporal incluso
cuando muchas instrucciones consultan la misma guarda.

Si una política caduca al inicio del último bloque parcial, el motor se detiene
en esa frontera y ejecuta las pasadas restantes con sus decisiones originales.
Al agotar el presupuesto, devuelve una frontera exacta al evaluador general,
que continúa con el horizonte restante.

En consultas moderadas se prueba el salto por palabra y tipo de salida antes de
cocinar una receta reutilizable. Python puede volver a probar un ciclo directo
barato o una fase demostrada cuando la receta estática todavía necesita muchas
pasadas literales. Las decisiones se verifican para la entrada actual. Los
calendarios preparados tienen prioridad para las salidas que certifican. Para
estado completo desde 16.384 pasadas, un calendario preparado que certifica
solo fechas cede primero el paso al salto. Los prefijos certificados, las
reducciones y los recursos admiten una prueba en su primera consulta fría de
estado. Las recetas estructurales conservan su cobertura y su representación
en SQLite. Las trazas viven durante la consulta.

## Calendario lineal exacto

Cada lector de una componente cíclica se comprueba en todos sus residuos. Tras
el prefijo certificado, el factor de crecimiento debe ser 0 o 1. El lector es
constante o afín y una división entera da el primer cambio de signo o el primer
cero. Un ciclo sin salida ni primer cero permite responder `NEVER` sin horizonte.
Las condiciones y comparaciones se mantienen en el PC original. `STOP` se
observa después de cada pasada, también dentro de un bloque de varias fases.

El calendario de pares recuerda la política anterior y la actual. Una transición
`(A,B) → (B,C)` requiere que los conos de las tres políticas sean compatibles
con una misma entrada, aplicando las matrices de `A` y `B` en ese orden. Las
aristas de factibilidad incierta permanecen. La primera pasada forma el primer
par y respeta `STOP`. Después se usa el calendario lineal si las componentes
fuertemente conexas del grafo refinado son ciclos simples o vértices acíclicos.

Para consultas de fecha sólo hacen falta los valores que leen las instrucciones.
En estado completo, los acumuladores que jamás se leen suman contribuciones
afines y se reconstruyen con una fórmula cuadrática por residuo. Los planes se
admiten en el `Ledger`. Si se agota el presupuesto o hay lectores sin prueba,
se conserva el evaluador exacto hasta `T`.

En una consulta con horizonte, la cocción lineal automática requiere al menos
32.768 pasadas pendientes. Un calendario ya admitido se reutiliza en consultas
más cortas. La fecha sin horizonte puede preparar su certificado al pedirla.

## Cruces, invariantes, raíces e historial de tres políticas

La prueba de cruce geométrico acota la primera salida por el tamaño de los
enteros de entrada. La decisión global conserva solo los lectores de control
y de `STOP`. Cuando hay que cruzar, reconstruye la entrada al bloque crítico
y ejecuta sus PC originales. Para un estado completo, la reconstrucción queda
sujeta al presupuesto de potencias. Si lo supera, sigue disponible el ejecutor
finito exacto.

La cara invariante demuestra un cero o una igualdad en la frontera de pasada,
propaga el hecho por los PC y comprueba que vuelve a cumplirse en la siguiente
frontera. La receta ejecuta el prefijo original, con `STOP`, antes de emplear
la base restringida. Los lectores de dos raíces comprueban la identidad
matricial entera y buscan en hasta dos tramos monótonos por paridad. En el
historial de tres políticas se comprueba la compatibilidad de cuatro políticas
consecutivas para descartar una arista. Las consultas inconclusas la conservan.
[Admisiones y mediciones del censo de 64 bits](../Information/CENSUS64_NEXT_BATCH.md)

## Pesos por instrucción y ciclos de grado superior

Una pasada de máscaras calcula los ceros que están garantizados en cada PC
después de un prefijo finito. El motor ejecuta ese prefijo con las instrucciones
originales y observa `STOP` en cada frontera. A continuación, la búsqueda entera
comprime los pesos que no cambian entre dos usos. Cada desigualdad se vuelve a
verificar con los pesos expandidos. Un certificado estricto pierde al menos el
mínimo de cada delta, de modo que su potencial en el corte acota toda la cantidad
que puede restarse después. Un certificado débil es no creciente y acota el
núcleo que alimenta las fuentes delta. El cociente conserva el valor exacto de
ese núcleo y la máscara exterior.

Para los ciclos cuadráticos se verifica la anulación de la tercera diferencia
de la matriz de transición por residuo. Se calcula el primer cero o cambio de
signo con aritmética entera y se reconstruyen los acumuladores exteriores con
diferencias finitas de grado tres. Se mantienen los cortes originales al salir
del ciclo o encontrar un `STOP`.

Para las fechas geométricas se exige que cada ciclo de crecimiento geométrico
sea simple y terminal en el grafo conservador. La búsqueda del primer cero
compara el lector con un umbral entero sin calcular las magnitudes exponenciales.
Un ciclo geométrico que puede salir a otra componente conserva el tratamiento
general. El certificado terminal se usa para fechas y mantiene separado el coste
de reconstruir el estado completo.

## Dominios numéricos

Los nombres siguientes identifican pruebas, no afirmaciones sobre todos los
programas que no las superen. Los pesos se verifican de nuevo en cada instrucción.

| Certificado | Información que proporciona |
|---|---|
| D0 | No hay mínimos delta; la positividad forma un sistema finito de máscaras. |
| `TOTAL_FLOW` | Un potencial no negativo acota globalmente la suma de todos los mínimos delta futuros. |
| `CORE_BOUNDED` | El potencial acota todas las variables consumidas; las demás sólo acumulan, y se conservan sus bits de positividad relevantes. |
| `RATE` | Acota el flujo delta hasta el horizonte de la consulta mediante un potencial no creciente. |
| `LADDER` | Dos potenciales dan una cota hasta `T`, incluyendo el suministro que puede crecer linealmente por vuelta. |
| Ninguno encontrado | Sigue disponible la evaluación cuantitativa exacta. El fracaso de una búsqueda pequeña de pesos no demuestra que no existan otros. |

El cierre estructural de fuentes finitas usa obligaciones hacia atrás. Una cadena
no necesita pesos exponenciales. Las pruebas con pesos enteros pequeños tienen
límites de trabajo; `RATE` y `LADDER` conservan expresamente su dependencia de `T`.

## Calendario y números grandes

Con una cota de flujo `H`, cada coordenada abstracta conserva su entero exacto
entre cero y `H`, o la marca `BIG`. Esta última significa que el valor supera
el consumo futuro certificado: sigue siendo positivo mientras dura la consulta.
Dos fuentes `BIG` en una delta serían incompatibles con la propia cota del mínimo.
El modo de núcleo acotado conserva todos los consumidos exactos y bits para los
acumuladores exteriores.

Cada palabra de calendario es una secuencia de políticas de las instrucciones
originales. Sus lectores comprueban condiciones, elección del mínimo y primer
cero en sus posiciones originales. El número de vueltas saltadas termina antes
de la primera posición crítica; ésta se ejecuta con el intérprete exacto.

La selección comprueba cuánto puede avanzar cada bloque, aunque su prueba
estructural ya esté en caché. Una ventana corta de una fase no descarta un
bloque de varias fases. Una traza breve sugiere un periodo; la traza no prueba
el salto. Se reutilizan las palabras admitidas y se limitan las compilaciones
especulativas. Cuando el salto numérico de una sola cara no basta, el mismo
calendario puede resolver un tramo certificado y devolver el control al
ejecutor numérico. Se conserva el repertorio de fases de las instantáneas
anteriores.

Para obtener sólo el estado, basta verificar las guardas y los mínimos hasta
el último bloque que ejecuta `T`, incluido su prefijo si queda una fracción
del bloque. Una consulta con STOP conserva la búsqueda de una prueba global.
En consultas largas se puede ampliar la misma traza hasta 64 vueltas si ya
se observan tres bloques compatibles con un periodo más largo y el presupuesto
permite conservarlos.

La parte inicial de una trayectoria y su ciclo comparten segmentos. Una cola
abierta no se trata como ciclo. Si los dígitos finales son todos exactos, ya forman
la respuesta y no se preparan matrices completas adicionales. Cuando sobreviven
salidas `BIG`, se reconstruyen sólo sus dependencias vivas; una cantidad enorme
que se borra antes del final no se materializa por el mero hecho de haber existido.

Las consultas que sólo piden el primer cero tampoco materializan las salidas de
un salto numérico cuando los lectores ya certifican la fecha del cero o toda la
ventana restante. Se conserva `UP_TO` si la prueba sólo cubre ese horizonte.
La evaluación que devuelve el estado completo sigue calculando sus valores.

Las búsquedas de activación de un delta pueden seguir un calendario por
fuente o guarda. Cada calendario parte de las dependencias booleanas en el
PC original, cerradas bajo una vuelta del fondo D0. Las consultas de STOP
repetidas pueden usar el cierre numérico de la coordenada observada. Si ese
plan no demuestra `FOUND` o `NEVER`, se consulta el evaluador original. Los
índices de proyección se reconstruyen en memoria a partir del programa.

El ejecutor también compara el núcleo de variables consumidas entre cortes de
pasada. Si se repite y las guardas exteriores conservan su positividad, el núcleo
seguirá repitiéndose. Las variables exteriores sólo acumulan: se extrapola su
incremento por ciclo y se ejecuta el resto de fase, sin guardar más estados.

Cuando falla un salto numérico en una consulta de primer cero, ambos motores pueden
reconocer además que ese núcleo se repite multiplicado por un mismo entero
mayor que uno, conservando la positividad de las guardas exteriores. Las
instrucciones son homogéneas: el mismo bloque se repetirá con
esa escala y las mismas decisiones, por lo que no aparecerá un primer cero que
no se haya visto ya en el bloque. Sólo se comparan enteros exactos; `BIG` nunca
se usa como valor numérico. El sondeo de la fase inicial también puede dar esa
prueba en `first_zero_global`, aunque otras consultas ya hayan calentado la
caché. El periodo observado sólo guía el sondeo para la próxima entrada. El
censo de certificados estructurales se mantiene.

También se puede comparar un núcleo numérico menor: el cierre hacia atrás de
todas las fuentes de delta por transferencias ordinarias. Ninguna coordenada
exterior puede alimentar numéricamente ese núcleo, aunque su positividad sí
puede aparecer en una guarda. Fuera sólo quedan transferencias D0. Se compara
la máscara exterior completa, que puede oscilar, y los valores exactos del
núcleo. Un bloque observado que repite el cociente prueba repetición de sus
decisiones y sus observaciones de parada. Para reconstruir el estado completo,
el núcleo fijo actúa como aporte constante al exterior; se potencia la
transformación afín del exterior dentro de los presupuestos de trabajo.

## Terminación

La variable se comprueba en `t=0` y después de cada pasada completa. Un cero
intermedio que vuelve a recibir una suma durante esa pasada no detiene el programa.
Los saltos respetan exactamente esta convención, también cuando hay varios
componentes independientes.

`analysis.first_zero_until(values, T, variable)` devuelve:

| Estado | Significado |
|---|---|
| `FOUND`, fecha | Primer cero demostrado, entre cero y `T`. |
| `UP_TO`, `T` | No hubo cero hasta `T`; no afirma lo que ocurre después. |
| `NEVER` | Hay una prueba global de que no habrá cero. |

Una cota dependiente de `T` por sí sola no justifica `NEVER`. Sí lo justifica
repetir el núcleo cuantitativo exacto y todos los bits exteriores del cociente
empleado, después de observar todas las fronteras del bloque. Si queda una
coordenada numérica `BIG` sin una prueba global independiente, el resultado
conserva `UP_TO`.

`analysis.first_zero_global(values, variable)` y `Engine::first_zero_global`
permiten pedir expresamente una decisión ilimitada. Devuelven fecha/`NEVER`
cuando existe una prueba; `None`/`std::nullopt` significa que esta ruta no dispone
de una prueba global. Los certificados dependientes de `T` no se promueven por
su cota de flujo. Si los pesos débiles ya verificados (`RATE`, o la primera
ponderación de `LADDER`) son positivos en todas las coordenadas del núcleo
menor, dan una prueba diferente: sus valores están acotados y las máscaras D0
exteriores son finitas. Se decide sobre ese cociente sin materializar las
magnitudes exteriores. Se conserva la clase original del certificado en disco.
La CLI ofrece `firstzeroglobal id variable ancho valores...`.
Con `FOUND`, `steps` es la fecha del primer cero. Con `NEVER`, es el horizonte
de la prueba; no es una fecha de terminación ni un contador de pasadas ejecutadas.
Los hechos derivados que ya están en caché pueden justificar la respuesta sin
volver a ejecutar esas pasadas.

El certificado `TOTAL_FLOW` también da un límite de decisión global. Sean `C`
el número de variables consumidas, `Hc` el potencial inicial restringido a ellas
y `U0` los acumuladores exteriores inicialmente nulos. Hay como máximo `Hc`
pasadas con delta positiva y `U0` cambios exteriores de cero a positivo. Entre
dos eventos sólo queda un D0 con condiciones exteriores fijas, con `2^C`
máscaras. Por tanto `(Hc+U0+1)*2^C` pasadas bastan para decidir el primer cero.
Un período de máscaras sin eventos no puede esconder un evento futuro.

Para `CORE_BOUNDED` el cociente conserva los valores consumidos exactos. Con
pesos positivos `w`, su número de estados está acotado por
`(U0+1)*min(binomial(Hc+C,C), product(floor(Hc/w[v])+1))`.
Los bits exteriores sólo forman una cadena monótona. Estas cotas garantizan
la decisión; no prometen que recorrer el cociente sea barato. El evaluador
reutiliza los calendarios y saltos disponibles en lugar de enumerarlo de antemano.

`analysis.first_zero` mantiene el contrato histórico de los componentes cubiertos.
No se convierte el límite de una búsqueda en la afirmación global “nunca”.
La [reducción explícita de máquinas de dos contadores](L0_COMPUTATIONAL_BOUNDARY.md)
precisa por qué la decisión ilimitada no puede exigirse para el conjunto completo.

## Caché y sesiones

Los programas se internan por sus instrucciones normalizadas. Las matrices y los
soportes se comparten por contenido. Las potencias polinómicas comparten la
escalera de coeficientes entre matrices con el mismo polinomio, conservando
las bases propias de cada una. Los nuevos compiladores recuerdan decisiones
binarias de sus posiciones originales, relojes admitidos y rechazos de pruebas.
Los calendarios comparten palabras, órbitas y segmentos; las condiciones de entrada
se resuelven una vez y las trayectorias pobladas reutilizan esa información.

El `Ledger` opcional aplica un presupuesto de admisión de nodos y bytes
normalizados. No purga conocimiento admitido. Agotarlo conserva las rutas exactas
con memoria de trabajo acotada, incluida la detección de ciclos de Brent.
Si ya falta el mínimo necesario para admitir un Flat nuevo, no se cocina su
grafo. La preparación también puede parar al encontrar una bifurcación
recurrente demostrada en el grafo parcial. Eso basta para rechazar Flat; el
clasificador público sigue cerrando el grafo o declarando su análisis diferido.
Ese presupuesto no es un límite de RSS: el programa base, las consultas temporales,
las cachés históricas y los costes del asignador se contabilizan por separado.

El motor genérico prepara sus índices a medida que los necesita. Las consultas
de fecha pueden retrasar la reconstrucción de cantidades grandes hasta que
el estado abstracto las necesita. Antes de reconstruir, se identifican las
entradas que todavía influyen en la frontera y se omiten los valores ya
sobrescritos. C++ guarda las aristas rechazadas por su nodo y rama y reconstruye
el prefijo canónico al escribir SQLite. El formato de la instantánea conserva
las mismas claves y certificados.

SQLite sigue siendo una instantánea del conocimiento en RAM. Los formatos v1/v2
se leen; v3 añade el estado genérico compartido y las potencias compactas. La carga
valida identidades y referencias sin ejecutar programas para volver a cocinar sus
trayectorias. La unión de dos sesiones conserva el conocimiento compatible y
rechaza conflictos dentro de una transacción.

Una entrada genérica con calendario lineal admitido guarda la versión 5 de esa
entrada, con la profundidad del grafo. Se reconstruye y se verifica la receta
estructural al restaurarla. Las entradas anteriores se siguen leyendo y una
entrada sin calendario lineal se sigue escribiendo en v4. Un ejecutable anterior
a este cambio sólo reconoce las entradas genéricas hasta v4. El esquema SQLite
permanece igual.

Una entrada con pesos por PC o calendario cuadrático o geométrico guarda la
versión 6. Incluye los pesos y el prefijo comprobados, además de la profundidad
de las recetas admitidas. Al leer se verifican los pesos contra las instrucciones
originales y se vuelven a comprobar las recetas. Una entrada con sólo la ruta
lineal conserva v5. El resto conserva v4. Las entradas nuevas v6 requieren un
lector actualizado.

Las cuatro rutas de la siguiente tanda usan la versión 7 del slot 140 y el
mismo `Ledger`. La receta indica etapa, profundidad y garantía. Al restaurar
se vuelve a comprobar contra los PC originales. Los planes sin esa receta
siguen escribiendo su versión anterior. [Formato SQLite](SQLITE_FORMAT.md)

### Memoria de los componentes con deltas

Las proyecciones de los deltas finitos comparten las coordenadas con su
componente. Las filas identidad son implícitas y, en el motor nativo, la
proyección y la máscara final de una espera comparten la misma clave. Los
irreponibles reutilizan las máscaras de las esperas y proyectan la fecha sobre
el componente que contiene la variable observada.

Los operadores de reservas preparan sus potencias según se usan. Las rutas
comparten los ciclos y la composición aprovecha los operadores existentes.
Para localizar el agotamiento, una aproximación entera o un candidato
logarítmico se comprueba contra las desigualdades exactas antes de aceptar el
cruce. En los retornos, los proyectores y lectores de retardo guardan sus
coeficientes no nulos. Las búsquedas de fecha pueden resolver un prefijo corto
de pasadas originales antes de construir las envolventes por residuo.

Las consultas de estado de una sola pasada de prefijos, parejas y retornos
ejecutan los PC originales y difieren la preparación del acelerador. SQLite sigue
aceptando los registros de las sesiones anteriores y guarda los descriptores
en sus formatos existentes. Las mediciones y las comprobaciones están en
[l0_delta_optimizations_20261111.json](../Information/l0_delta_optimizations_20261111.json).

## Censo reproducible de las dos franjas

Universo: PID L0 en `[1, 2^24)` y `[2^32-2^24, 2^32)`,
33.554.431 programas en total. No se extrapolan estos porcentajes a otros tamaños.

| Situación | PID |
|---|---:|
| Certificados históricos completos | 33.239.758 |
| Nuevo calendario plano admitido para todas las entradas | 176.564 |
| Complemento con ejecutor general exacto | 138.109 |
| Total | 33.554.431 |

Los 314.673 PID históricamente incompletos contienen 291.148 palabras distintas.
Sus grafos cerrados se reparten en 180.032 PID planos y 134.641 no planos.
De los planos, 177.512 satisfacen los lectores de reloj del prefiltro; 948 no
consiguen el dominio numérico cuantificado exigido. La admisión final es 176.564.
Python y C++ coinciden en las 291.148 palabras, sin discrepancias.

La nueva parte cubre más de la mitad del residuo anterior, pero lo reduce sólo
2,28 veces. La reducción de cien veces solicitada aún no está demostrada. El
complemento de 138.109 está identificado y conserva evaluación finita exacta;
algunas consultas seguirán necesitando un número de pasadas proporcional a `T`.

La decisión global es un recuento distinto de la aceleración estática. De los
138.109 PID del complemento, 133.324 tienen ahora una cota global verificada:
129.125 por `TOTAL_FLOW` y 4.199 por `CORE_BOUNDED`. Dentro de ese complemento,
4.785 PID (4.491 palabras) no tienen certificado global: 2.757 `RATE`, 263
`LADDER` y 1.765 diferidos.

Además, 8.706 de los 176.564 PID con acelerador plano usan un dominio dependiente
de `T` (`RATE` o `LADDER`), que por sí solo no justifica una decisión ilimitada.
Sobre los 314.673 PID inicialmente incompletos, los conjuntos exactos son:

| Garantía nueva | PID |
|---|---:|
| Acelerador plano para cada horizonte finito | 176.564 |
| Decisión global de primer cero | 301.182 |
| Ambas garantías | 167.858 |
| Al menos una de las dos | 309.888 |
| Ninguna de las dos; evaluador finito exacto disponible | 4.785 |

El complemento de decisión global es **13.491**, no 4.785; el de aceleración
estática es 138.109. Sus reducciones frente al residuo inicial son 23,32 y 2,28
veces respectivamente. La unión de garantías reduce el complemento 65,8 veces.
Ninguna de estas cifras demuestra la reducción de cien veces solicitada.
`analysis.complete` conserva su contrato histórico y no mezcla estos criterios.

Los manifiestos, hashes de las fuentes congeladas y bases del censo están en
`build/implementation_l0_20261021/validation/`. Los conteos de clasificación y de
admisión se guardan separados de las mediciones de rendimiento.
