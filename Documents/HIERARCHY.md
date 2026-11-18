# Evaluación jerárquica

## Llamadas y fronteras de parada

Una pasada ejecuta las instrucciones de la raíz en el orden del PID. Al
llegar a una llamada, el motor toma como presupuesto el valor del temporizador
en ese instante. Ejecuta pasadas completas del cuerpo mientras queden
pasadas por pagar y la guarda opcional sea positiva. Comprueba la guarda
antes de la primera pasada y entre pasadas del cuerpo. Al retornar, resta
del temporizador las pasadas completadas y añade ese mismo número al
contador opcional. El cuerpo y sus descendientes pueden acceder a la guarda,
según las restricciones de ámbito del formato. [Sintaxis y límites](FORMAT.md#sintaxis-y-límites)

Por ejemplo, una llamada con temporizador 3, guarda 5 y contador 0 cuyo
cuerpo traslada el valor de la guarda a una cuarta variable ejecuta una
pasada. Al retornar quedan temporizador 2, guarda 0 y contador 1. La cuarta
variable aumenta en 5.

`analysis.apply(values, T)` ejecuta `T` pasadas de la raíz.
`analysis.evaluate(values, T, stop_variable=v)` observa `v` en la entrada
y al final de cada pasada de la raíz, y devuelve el estado en la primera
de esas fronteras donde `v` vale cero, o en `T` si no la encuentra.
Un cero inicial se alcanza en el paso 0. Una guarda de llamada se comprueba
en fronteras de su propio cuerpo. Un cero intermedio que vuelve a ser
positivo antes de la siguiente frontera de la raíz no activa `STOP`.

`first_zero_until` devuelve `FOUND` con la primera fecha, `UP_TO` cuando
la variable sigue positiva en las fronteras observadas hasta `T` y `NEVER`
cuando hay una prueba de que seguirá positiva para todo horizonte. Para
calcular solo la fecha, el motor puede excluir variables y cuerpos que no
afectan a la observación ni a sus controles. En C++ las operaciones
correspondientes son `Engine::apply_analyzed`, `Engine::evaluate_analyzed`
y `Engine::first_zero_known_until`. [API Python](../components.py) · [API C++](../Codepp/d0.hpp)

Las proyecciones de fecha que exceden el conjunto de planes residentes se
guardan en motores privados. Cada motor principal reserva hasta 1 MiB de
memoria contabilizada para estos planes regenerables. Cuando falta espacio,
libera los menos recientes. Los planes con conocimiento durable permanecen
en su dueño original y se guardan por las rutas SQLite habituales.

## Grupos y tramos de ejecución

La receta separa grupos según las lecturas y escrituras, incluidas las de
los descendientes. Dentro de cada grupo mantiene el orden de los tramos
ordinarios y las llamadas. Dos grupos pueden aportar a un mismo acumulador
de solo escritura. Sus incrementos se suman y el saldo inicial se cuenta
una vez. Si alguna operación necesita leer ese acumulador, se reúnen los
grupos afectados. Para devolver el estado en una parada, cada grupo se
evalúa hasta la misma frontera efectiva de la raíz.

Las hojas y tramos planos reutilizan el motor L0. El recorrido general
mantiene una pila explícita con la posición de cada cuerpo, el presupuesto
restante y sus controles de retorno. Cuando puede demostrar que se repite
el estado que determina las decisiones, omite vueltas completas y acumula
los incrementos de los acumuladores que quedan fuera de esas decisiones.
El despacho puede usar trabajadores para grupos de la raíz suficientemente
costosos mediante `executor=` en Python o `Engine::set_hierarchy_workers`
en C++. [Recorrido Python](../hierarchy.py) · [Motor GMP](../Codepp/d0.cpp) · [Métodos L0](L0_TOTAL.md)

## Métodos de aceleración

| Caso | Transformación |
| --- | --- |
| Llamada con pocas pasadas certificadas | Incorpora el cuerpo a un tramo L0 manteniendo el orden y el efecto de la guarda. |
| Recarga y reloj autónomo | El controlador calcula cuántas pasadas paga en el lugar de la llamada. El cuerpo se evalúa con el total y se ejecuta por separado la pasada de cruce si una guarda se agota durante el pago. |
| Hermanos y relojes anidados | Los cuerpos independientes reciben sus propios totales. Los cuerpos idénticos pueden usar la suma de los pagos. Para cuerpos interactivos se conserva el orden de la secuencia certificada. En una cadena, las muestras se componen hasta la raíz. |
| Realimentación | Las dependencias del temporizador y de la guarda determinan qué parte del estado debe observar el controlador. Una repetición certificada permite preparar la secuencia como L0. Otros casos admiten saltos afines o polinómicos si las guardas y los mínimos permanecen válidos en los cortes de instrucción. |
| STOP jerárquico D0 por máscaras | Si el cuerpo estabiliza su soporte después de una pasada y su guarda sigue positiva, se conoce el soporte al pagar todo el temporizador. Una máscara repetida en la frontera de la raíz permite demostrar `NEVER`. Un pago parcial ambiguo cede al evaluador exacto. |
| Calendario de pagos D0 | Al conservar los valores exactos que alimentan los temporizadores y el soporte del resto, un grupo con hijos planos puede demostrar que repite el mismo calendario. Compone las caras en orden, incluye el retorno de cada llamada y eleva el operador de un ciclo completo. |

[Llamadas acotadas](../hierarchy_lower.py) · [Relojes autónomos](../hierarchy_clock.py) · [Composición entre hermanos](../hierarchy_siblings.py) · [Realimentación](../hierarchy_feedback.py)

Cuando un cero del hijo es absorbente, basta encontrar la primera muestra
del padre que llega a ese cero. Si puede restaurarse, las muestras se
cruzan con el calendario de ceros certificado. Un salto para estado acoplado
solo usa la trayectoria propuesta cuando se verifican su transición y las
condiciones que gobiernan la ejecución. Las proyecciones de pagos pueden
usar sumas exactas en base binomial. Si la prueba solo abarca un prefijo,
se conserva el estado de su última frontera y se continúa desde allí con
el evaluador exacto. [Proyección de pagos](../hierarchy_feedback_split.py) · [Certificados polinómicos](../hierarchy_feedback_newton.py)

El calendario observa STOP en las fronteras de la raíz. El operador
numérico cubre solo las fases recorridas hasta esa fecha o hasta el horizonte.
Una cota de masa por columna cubre los estados intermedios y permite
comprobar la cuota antes de usar el operador. Los calendarios y operadores
dependen de la entrada y se retienen en RAM con un presupuesto acotado.
Una llamada exterior puede delegar en un cuerpo admitido. Su retorno
descuenta solo las pasadas que el cuerpo completó, incluida la posibilidad
de un pago parcial por su guarda.

## Preparación y persistencia

El cuerpo de una llamada se analiza de forma perezosa. Su receta se
identifica por las instrucciones normalizadas y puede compartirse entre
padres, con un mapa de coordenadas propio de cada llamada. `analysis.child(...)`
expone ese mapa y `analysis.prepare_children(max_links=...)` permite adelantar
la preparación de un conjunto acotado de enlaces.

SQLite conserva la receta, las palabras con llamadas y los enlaces de los
hijos preparados. Las hojas aportan los preparados y hechos del motor L0
que el formato admite. Una carga estructural recupera las recetas y enlaces
y puebla los hechos al evaluar. La carga con conocimiento recupera también
los hechos persistidos. Los marcos de ejecución y las trayectorias
polinómicas dependientes de los valores de una consulta se reconstruyen
durante la evaluación. [Objetos y enlaces SQLite](SQLITE_FORMAT.md#composición-y-cuerpos-hijos-objetos-6-7-y-8)

Las pruebas contrastan ambos motores con un intérprete literal del árbol y
comprueban composición, proyección de fechas y recuperación cruzada desde
SQLite. [Intérprete y pruebas base](../UTests/test_hierarchy.py) · [Relojes compuestos](../UTests/test_hierarchy_composition.py) · [Fechas proyectadas](../UTests/test_hierarchy_projection.py) · [Realimentación polinómica](../UTests/test_hierarchy_feedback_polynomial.py)
