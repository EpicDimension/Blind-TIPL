# Una frontera precisa para la terminación de L0

El horizonte finito y la decisión ilimitada de terminación son problemas
distintos. El primero tiene un ejecutor exacto para todos los L0. Para el segundo,
el lenguaje actual permite representar máquinas de dos contadores, sin hijos y
sin alterar ninguna instrucción. La siguiente reducción explica por qué el
complemento general debe poder devolver una respuesta acotada sin afirmar “nunca”.

La indecidibilidad de la terminación de máquinas de dos contadores está
establecida para conjuntos de instrucciones precisos; véase
[Dudenhefner, *Certified Decision Procedures for Two-Counter Machines*, FSCD 2022](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.FSCD.2022.16).
La representación en nuestro L0 que sigue es una deducción propia, comprobada
además con intérpretes independientes. No se deduce sólo del parecido entre dos
lenguajes.

## Representación de un paso

Sean `a,b` los contadores naturales. Para cada estado `i` usamos dos variables
distintas, `p_i` y `q_i`. Al principio de una pasada exactamente un `p_i` vale uno,
los demás valen cero y todos los `q_i` valen cero. Los `q_i` reciben el estado de
la pasada siguiente, de modo que ninguna transición posterior puede ejecutarse
anticipadamente dentro de la misma pasada.

Una instrucción de máquina «incrementar `a` e ir a `j`» se representa como:

```text
(p_i, , [a,q_j])
```

Si el estado está activo, transfiere una unidad tanto al contador como al estado
siguiente. Si no lo está, su cantidad transferida es cero.

«Si `a>0`, decrementar `a` e ir a `j`; si no, ir a `k`» se representa como:

```text
([a,p_i], , q_j)
(p_i, , q_k)
```

Con `p_i=1` y `a>0`, la primera fila transfiere exactamente uno: disminuye `a`,
consume el estado y activa `q_j`. La segunda ya no actúa. Con `a=0`, la primera
transfiere cero y la segunda activa `q_k`. Para un estado inactivo ambas
transfieren cero. Funciona igual usando el contador `b`.

Después de todas las filas de transición, se añaden las transferencias:

```text
(q_0, , p_0)
(q_1, , p_1)
...
```

Las fuentes y destinos de cada instrucción son disjuntos. Ninguna fila necesita
más de dos fuentes o dos destinos. Por inducción se conserva el estado de control
con una única unidad y se simula exactamente un paso de máquina por pasada L0.

## La variable de terminación

El estado de parada `H` no tiene transición saliente. Se añade una variable
`h=1` y, al final de cada pasada, la única instrucción condicionada necesaria:

```text
(h, p_H, )
```

Al entrar en `H` se borra `h`; antes de entrar permanece en uno. El primer cero
de `h`, comprobado después de la pasada completa, coincide con el paso de parada
de la máquina. Un estado inicial ya detenido se representa con `h=0`.

Por tanto, un procedimiento que, para **todos** los L0 y todas sus entradas,
decidiera siempre un primer cero finito o demostrara que nunca existe resolvería
el problema de parada de esas máquinas. No puede exigirse esa propiedad global
al ejecutor general. Sí se puede exigir una respuesta exacta para cada `T`, una
separación explícita de los certificados y aceleraciones correctas donde se
demuestren.

Esto tampoco convierte en difíciles todos los programas con varios deltas o con
control no plano. Muchos tienen soluciones simples. La reducción identifica un
límite del conjunto completo, no una regla para rechazar una topología concreta.

El experimento reproducible está en
`build/implementation_l0_20261021/study_counter_embedding.py`. Compara cada paso
de la máquina con las instrucciones L0 originales y contrasta evaluación completa,
primer cero acotado y una muestra de PID codificados con la API pública.
