# PID tree v1

Esta definición fija la sintaxis y su enumeración. No define nuevos solvers.
`FORMAT_ID = "pid-tree-v1"`. El PID canónico es el del espacio sin límites.
Un PID de un espacio limitado siempre debe acompañarse de sus límites.

## Sintaxis y límites

Un programa y cada cuerpo hijo contienen al menos una instrucción.
Una ordinaria es `(restas, condiciones, sumas)`, con tamaños 1–2, 0–2 y 0–2.
Las variables de sus tres roles son distintas. Se conserva el orden de Final:

```python
[(s, c, a) for a in range(3) for c in range(3) for s in (1, 2)]
```

Después vienen cuatro tipos CALL, en este orden de tamaños de cabecera:
`(1,0,0)`, `(1,1,0)`, `(1,0,1)`, `(1,1,1)`.
La opcionalidad de condición/suma está en el tipo, no en dígitos adicionales.
Una cabecera elige sus variables igual que una ordinaria.
Sus roles son disjuntos. Restas y sumas de todos los ancestros quedan
inaccesibles en sus descendientes; las condiciones permanecen accesibles.

`max_depth=0` es L0; `max_depth=1` es L1. `max_deltas=0` es D0.
`max_children=1` es H1: hay como máximo una CALL en todo el árbol.
Deltas, hijos y variables se cuentan globalmente; la profundidad se mide desde
la raíz, que está a profundidad cero. Un delta es una ordinaria con dos restas.
Cada límite es opcional. Variables admite mínimo 1; los demás, mínimo 0.

Las opciones imposibles se eliminan antes de consumir un dígito, conservando
el orden relativo de las restantes. Si `M = max_variables - controles_bloqueados`,
una ordinaria exige `s+c+a <= M`. Una CALL exige `M >= 2+a`: deben caber su
cabecera y al menos una variable accesible para el cuerpo. También debe quedar
presupuesto de hijos y profundidad. Las cuatro CALL no gastan deltas.

## Consumo del entero y cierres

Se inicia `n = PID`, con `PID >= 1`. **No se resta uno antes del bucle.**
En una posición ordinaria se continúa sólo si `n > 0`, y se calcula
`n, tipo = divmod(n-1, K)`. Después se consumen los operandos sin restar uno.

La raíz no admite RETURN. En la continuación de un cuerpo hijo, RETURN es
siempre la última opción, después de ordinarias y CALL disponibles.
Al seleccionarlo, se vuelve al padre y se aplica `n += 1` **una sola vez por
cada RETURN explícito**, antes de continuar normalmente allí.

La primera instrucción de cada hijo es obligatoria y excluye RETURN:
su selector usa `divmod(n, K)` incluso si `n == 0`.
Equivale a incrementar el cursor al entrar y aplicar el selector habitual.
Por tanto, una CALL cuyo cursor restante es cero contiene la ordinaria mínima.

Si el cursor se agota después de una ordinaria o de consumir su cuerpo final,
se cierran todos los niveles aún abiertos, sin incrementar el cursor y sin
añadir instrucciones. Los retornos explícitos consecutivos repiten la misma
regla; no hay un caso especial para el último nivel.

Sin restricciones de variables, mientras quede presupuesto de deltas:

| Posición | General | D0 |
|---|---:|---:|
| Raíz con CALL disponibles | 22 | 13 |
| Primera instrucción hija con CALL disponibles | 22 | 13 |
| Continuación hija con CALL disponibles | 23 | 14 |
| Raíz o primera hija sin CALL disponibles | 18 | 9 |
| Continuación hija sin CALL disponibles | 19 | 10 |

### Por qué no hay duplicación al terminar

Sea `R` el número de opciones de una continuación hija, incluido RETURN.
Como RETURN es la última opción, al seleccionarlo:

```
n_anterior = 1 + (R-1) + R*q = R*(q+1)
n_padre = q+1
```

Es decir, un RETURN explícito transforma exactamente `n` en `n/R`, y deja
una continuación positiva. Puede seguir otro RETURN y finalmente una instrucción.
No puede codificar por sí solo el final del programa.
El agotamiento representa exclusivamente todos los cierres de la rama final.

El encoder recorre el árbol en profundidad. Emite retornos entre un hijo
terminado y la siguiente instrucción, también los retornos encadenados necesarios.
Omite el sufijo completo de retornos después de la última instrucción real.
Esto resuelve la cascada sin añadir una regla por cada profundidad.

## Selección de variables: compatibilidad L0

Las variables se introducen globalmente por primera aparición, en orden de
restas, condiciones y sumas. Dentro de un rol se eligen antiguas en orden
creciente; luego una opción crea todas las nuevas que faltan. Las nuevas de
un rol no pueden reutilizarse en otro rol de la misma instrucción.

Sin límite de variables, si quedan `t` antiguas elegibles, se divide por `t+1`:
el residuo cero crea todas las posiciones nuevas restantes; un residuo positivo
elige la antigua correspondiente y avanza el comienzo de la selección.
Si no quedan antiguas, las nuevas son obligatorias y el radix uno es neutro.

Con límite V, para un rol con `r` posiciones restantes, `t` antiguas elegibles
y `b = V - variables_introducidas` plazas nuevas:

```
opcion_nuevas = b >= r
antiguas_elegibles = t - max(0, r-1-b)
radix = antiguas_elegibles + opcion_nuevas
```

Si existe, nuevas ocupa el residuo cero. En caso contrario, cero elige la
primera antigua. Se mantiene el algoritmo limitado de Virtual en L0.
Al agotarse el presupuesto global de deltas, desaparecen las formas con dos restas.

`encode` ordena por etiqueta las variables nuevas simultáneas, como Final.
Devuelve el mapa de etiquetas originales a índices, o su inverso si se pide.
Canónico significa sintaxis normalizada en el espacio sin límites; no significa
el menor PID entre todos los renombrados ni equivalencia matemática.

## Totalidad e inversa

La ordinaria mínima siempre está disponible. Una CALL deja capacidad para
un cuerpo no vacío. En raíz, cada instrucción reduce el cursor positivo;
si el radix es uno lo reduce en uno. En un hijo, una primera instrucción
obligatoria puede conservarlo una vez, pero su continuación lo reduce.
Una CALL consume un índice distinto de cero; un RETURN divide por `R >= 2`.
Con cursor cero, la primera hija obligatoria es una ordinaria mínima y se
cierran los niveles restantes. Por tanto, todo PID positivo termina.

Cada decisión tiene una inversa afín `n = digito + radix * cola`.
El dígito de una instrucción es su índice más uno, salvo la primera hija,
cuyo índice es cero-based. Cada decisión de operandos es cero-based.
RETURN tiene dígito afín cero por la cancelación demostrada arriba.
Se acumulan `valor += peso*digito; peso *= radix`.
Las selecciones de variables son inversas y los cierres finales están fijados
de modo único. Así `encode(decode(n)) == n`; recíprocamente, se recupera cada
árbol admitido después de normalizar sus etiquetas.

## Vectores de cierre sin límites

Sea `r(i) = ((i,), (), ())` y `C(i, cuerpo) = Call(r(i), cuerpo)`.

| PID | Árbol |
|---:|---|
| 1 | `(r(0),)` |
| 19 | `(C(0, (r(1),)),)` |
| 415 | `(C(0, (C(1, (r(2),)),)),)` |
| 11151 | `(C(0, (r(1),)), r(2))` |
| 245319 | `(C(0, (C(1, (r(2),)), r(3))),)` |
| 5633207 | `(C(0, (C(1, (r(2),)),)), r(3))` |

L0 PID 343 es `(r(0), r(0))`; su PID canónico ilimitado es 507.
Con V1, PID n contiene n repeticiones de `r(0)`; materializar esa salida
cuesta al menos su longitud, aunque el entero de entrada tenga pocos bits.

`decode(pid, max_instructions=N, ...)` en Python y
`pid decode PID [DEPTH DELTAS VARIABLES CHILDREN] --max-instructions N` en
la CLI C permiten limitar esa materialización. Cada ordinaria y cada CALL
cuentan una vez. Los retornos explícitos e implícitos no cuentan. El límite
es opcional y admite cero. Si el programa lo excede, Python lanza
`ValueError` y la CLI escribe `null` en su línea de salida, informa del
error en stderr y devuelve estado distinto de cero. En V1 basta comparar
el PID con el límite. El límite no forma parte de los espacios de numeración.

Las pruebas finitas contrastan esta definición, pero no sustituyen el argumento
de totalidad e inversa. Cambiar orden de tipos, selección de variables o cierres
cambiaría la numeración; optimizar su implementación debe conservarlos.
