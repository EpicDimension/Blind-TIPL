# Retornos finitos: certificados y consultas exactas

`finite_returns.py` y los encabezados `finite_returns*.hpp` reconocen programas
por identidades estructurales y algebraicas. La admisión no depende de su PID ni
de probar unas cuantas entradas. Una admisión fallida significa que este motor
no cubre el componente; nunca significa que su ejecución sea infinita.

El estado y la terminación se observan en las fronteras de las pasadas completas
del programa original. `T=0` devuelve la entrada y un cero inicial termina en
`T=0`. Se comprueban literalmente los prefijos y las pasadas que cambian de
régimen antes de acelerar el tramo siguiente.

## Familias

* Los bancos privados de uno o varios deltas no tienen otros consumidores.
  El núcleo ordinario que puede devolver valores a esos bancos no tiene
  condiciones y admite respuestas de impulso de duración finita. Los
  coeficientes de retorno hacia las dos fuentes de cada delta deben ser
  comparables, con la misma orientación para todos los deltas emisores y todos
  los retardos. Su diferencia acumulada es monótona: cada pareja puede cambiar
  de signo como máximo dos veces, contando el estado de igualdad. Entre esos
  sucesos se usa el motor positivo D0 existente. Los observadores D0 pueden
  tener condiciones y ciclos si no realimentan el núcleo ni su control.
* Un delta privado puede tener un retorno de una sola edad por cada fuente,
  con ganancias enteras positivas arbitrarias y retardos distintos. Sus dos
  núcleos de retorno pueden ser incomparables. Se minimizan composiciones de
  dos funciones afines crecientes mediante las soluciones diofánticas de sus
  retardos; la elección del óptimo es unimodal. Las lecturas de todas las
  variables originales se recuperan de la suma acumulada de los flujos. El
  fondo ordinario de esta familia debe estabilizar su matriz después de un
  prefijo estructural; no se admiten observadores arbitrarios por analogía.
* Las condiciones de esa familia de una sola edad pueden ser constantes o
  depender de variables que nunca se consumen. El certificado de las edades
  cubre todas las caras, incluidos los consumidores que compiten por una
  variable. Una nueva condición positiva es una barrera: se reproduce la
  pasada original completa y se continúa en la cara correspondiente. Una
  guarda constante y una guarda que sólo puede pasar de cero a positivo son
  conceptos diferentes.
* El núcleo euclídeo se reconoce mediante la transformación de sus dos
  coordenadas y una identidad de la matriz completa de cada carrera. La
  identidad `M^h (M-I)^3 = 0` permite calcular sus observadores originales
  mediante polinomios de grado como máximo dos durante esa carrera. Las
  divisiones saltan carreras completas y las raíces enteras comprueban el
  primer cero, incluidos los observadores. No se reconoce una lista de PID.

Las fuentes finitas de los motores anteriores y estos nuevos certificados no
se mezclan libremente: una composición adicional requiere demostrar que
conserva las hipótesis del certificado.

## Certificado rápido de ausencia de ceros en una sola edad

La consulta general de una sola edad construye envolventes exactas por fases.
Antes de pagarlas, se puede demostrar que algunas variables permanecerán
positivas. Esta prueba usa soporte positivo y no aproxima valores numéricos.

Sea `q_t` el flujo del delta durante la pasada original `t`, y sean `p,q` sus
retardos y `a,b >= 1` sus ganancias. Después del prefijo exterior, las sumas
acumuladas `Q_t` cumplen

```
Q_t = min(A + a Q_(t-p), B + b Q_(t-q)).
```

Restar dos valores consecutivos de esta expresión da la cota

```
q_t >= min(a q_(t-p), b q_(t-q)).
```

Por tanto, una ventana de `max(p,q)` flujos estrictamente positivos, situada
después del prefijo que exige la recurrencia, garantiza que todos los flujos
posteriores serán positivos. No se exige que los retardos sean coprimos.

Para convertir esa propiedad en una prueba sobre cualquier variable original,
se construye una transformación booleana de una pasada **en el orden original**:
las instrucciones ordinarias consumen su fuente y propagan su positividad; el
delta borra ambas fuentes y fuerza una unidad positiva en sus destinos. Borrar
ambas fuentes proporciona una cota inferior del estado real cuando el flujo es
positivo, pues el delta real puede conservar un sobrante en una de ellas.
Esta transformación es monótona y afín en el semianillo booleano. Al iterarla
desde la máscara vacía, su soporte sólo crece y alcanza su menor punto fijo en
como máximo `N` aumentos estrictos.

Durante el prefijo literal de la consulta se comprueban todos los ceros de la
variable solicitada y se cuenta la racha final de flujos positivos. Si esa racha
cubre tanto los retardos como el número de iteraciones del punto fijo, el estado
real ya domina el punto fijo inferior y lo seguirá dominando. Una variable
positiva en ese punto fijo no volverá a ser cero. La respuesta `None`/`NEVER`
queda entonces demostrada sin construir envolventes.

Si falta cualquiera de esas hipótesis se usa la consulta exacta general. En
particular, tener dos fuentes positivas al principio no basta. Una ventana con
ceros o una variable fuera del punto fijo inferior no autorizan el atajo. Tener
retardos con máximo común divisor mayor que uno tampoco permite ignorar los
ceros intermedios: sigue siendo necesaria la ventana positiva completa.
El test de retardos `4,6`, ganancias
`1,2` y entrada `(2^128,1,0,...)` conserva el camino general y encuentra el
primer cero de la fuente en la pasada **769**.

El punto fijo y su profundidad pertenecen al descriptor del programa. La racha
es local a la consulta: no se guardan entradas, valores enormes ni certificados
numéricos por entrada en la caché persistente.

## Reloj escalar positivo para retornos largos

En una fase comparable con una sola delta, `positive_fir.py/.hpp` puede sustituir
la búsqueda matricial del siguiente umbral por una recurrencia escalar. Primero
retiene sólo los antecesores del consumo y exige un certificado exacto
`A = Q + v*l`, con todos los coeficientes no negativos y con el grafo de Q
acíclico. Por tanto Q es nilpotente y los coeficientes de retorno
`alpha_j = l*Q^j*v` son no negativos. La identidad característica resultante es

```
x^k = sum(alpha_j * x^(k-1-j)).
```

Se separa su factor transitorio de potencias de x y se construyen, sólo durante
la consulta, las potencias y sumas de potencias módulo esa identidad. Todas las
reducciones son positivas, por lo que saturar en el combustible conserva
exactamente la decisión de cruce. No se satura un polinomio característico
arbitrario con coeficientes de signos mezclados.

Se selecciona este camino desde orden cuatro, donde las mediciones lo justifican.
Los órdenes pequeños y los certificados fallidos conservan el evaluador
matricial existente. La selección y sus rechazos se recuerdan por operador;
el perfil es derivado y se reconstruye una vez cuando se necesita tras cargar
SQLite. Las entradas, límites y escalas numéricas pertenecen a la consulta.

## Coste y memoria

La cocción guarda el certificado, las matrices lectoras, los operadores D0 y las
caras realmente visitadas. Los relojes numéricos auxiliares no aumentan la
anchura de las máscaras originales. Los prefijos de soporte comparten segmentos
y ciclos; las caras sin condiciones usan los soportes globales existentes.

Las envolventes de una sola edad se combinan por parejas en rondas equilibradas.
La identidad `min(min(f,g),h)=min(f,min(g,h))` permite descartar candidatos
dominados antes de compararlos con los restantes, conservando las mismas
intersecciones enteras exactas. Los umbrales afines por semilla se calculan una
vez por consulta. Ni esos umbrales ni las envolventes dependen sólo del programa,
por lo que no se retienen indefinidamente.

El cálculo de un estado completo debe pagar el tamaño de sus enteros de salida.
La búsqueda del primer cero es diferente: mantiene los déficits negativos
exactos, una marca para los sobrantes que ya permanecerán positivos y un estado
positivo saturado. Así evita materializar observadores exponenciales ajenos a
la variable de terminación. Los temporales de una multiplicación antes de
saturar pueden tener aproximadamente el doble de bits que el límite guardado.

No se promete una solución universalmente óptima ni un coste independiente del
tamaño de la salida. `benchmark_feedback_plan.py` mide la cocción, primera
consulta, consultas calientes, memoria retenida/temporal y SQLite en casos
deterministas, incluidos retardos largos y controles donde el atajo de
positividad no es aplicable. Los tiempos nativos proceden del cronómetro interno
del ejecutable; no incluyen el transporte al proceso trabajador.

## Persistencia y validación

Los registros de retorno usan los slots `120..129` del formato SQLite existente.
El certificado, los operadores y las referencias a soportes se conservan sin
guardar números de una consulta. Las matrices lectoras se verifican al cargar;
no se aceptan matrices arbitrarias sólo porque tengan las dimensiones correctas.
El nuevo atajo de positividad y la combinación equilibrada no cambian ni el
certificado ni el formato SQLite ni la cobertura.

`test_finite_returns.py`, `test_finite_returns_cpp.py` y
`test_feedback_sqlite.py` contrastan ejecución literal, todas las coordenadas,
rotaciones del orden original, ganancias iguales, ventanas con ceros,
terminación astronómica, observadores y carga cruzada Python/C++ con GMP.
`census_feedback_plan.json` contiene el censo de admisión de producción; es una
medición separada del rendimiento de estas consultas.

La comparación reproducible de `monomial_optimization_benchmarks.json` conserva
un ejecutable anterior y el final, con sus SHA-256, y valida las mismas
respuestas antes de medir. En esos casos, el primer cero caliente pasó de
665 a 15,8 microsegundos para retardos `3,5`, de 10,89 milisegundos a 51
microsegundos para `7,11`, y de 151,15 milisegundos a 140 microsegundos para
`17,19`. El control disperso `17,19` sigue usando las envolventes: pasó de
645 a 87,6 milisegundos. El control de crecimiento igual no cambió de forma
significativa. Son mejoras medidas de consultas concretas, no cotas universales.

`feedback_plan_benchmarks.json` añade los tiempos de primera consulta a los de
cocción y ejecución caliente. Los lectores estáticos se preparan perezosamente
en la primera consulta: el tiempo de `analyze` por sí solo no representa toda
esa preparación. La medición final contiene 16 casos, conserva los controles
D0 anteriores y comprueba que repetir las consultas no aumenta las estructuras
retenidas. Algunas aplicaciones pequeñas con GMP tardan más que Python con
enteros nativos; el informe conserva esos resultados.
