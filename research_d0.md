# L0 D0 sin condiciones: decisiones y fundamentos

Revisión acotada del 17 de octubre de 2026. Se han consultado en solo lectura
`Final_pid_system/linear.py`, `small.py`, `structured.py`, `inverse.py`,
`census.py`, `D0.md` y `D0_OPTIMIZATIONS.md`. Esta nota documenta candidatos y
sus condiciones; no afirma que todos estén implementados o sean más rápidos.
No se propone todavía dividir el programa en componentes.

## La transformación exacta

Filas = salidas, columnas = entradas, vector columna. La instrucción
`s -> (a,b)` suma la fila de `s` a las dos filas destino y después deja la
fila de `s` a cero. Fuente y destinos son distintos. Empezar con la identidad
y efectuar estas operaciones obtiene `M`, válida para todas las entradas
no negativas. Sus coeficientes son enteros no negativos.

La última instrucción de un programa no vacío deja su fuente vacía, de modo
que toda matriz de un PID de esta familia tiene al menos una fila cero.
Una fila cero por sí sola no permite eliminar su coordenada: su columna
podría alimentar las otras filas en la primera pasada. Se puede retirar una
coordenada de una representación global cuando **su fila y su columna son
ambas cero**, conservando el mapa de coordenadas y la reconstrucción del
resultado. En `T=0` hay que devolver la entrada original, incluso en las
coordenadas retiradas. No se identifican matrices sólo por tener filas
iguales tras un cambio de ejes: ese cambio debe conservarse explícitamente.

La compilación puede mantener filas dispersas (diccionarios) mientras añade
variables. Cada nueva variable aporta su propia fila identidad. Borrar la
fuente intercambia o separa la fila antes de modificar destinos. Nunca se
usa `uint8` para una suma si ésta puede superar 255.

## Dos identidades de caché

`PID + límites del lenguaje -> matriz + mapa` evita cocinar otra vez el PID.
`contenido de M -> núcleo numérico` permite que distintos PID compartan
potencias y cualquier análisis numérico. `contenido de B=(M!=0) -> núcleo
de soporte` permite que matrices con distintos coeficientes compartan todas
las trayectorias. Tamaño y coordenadas forman parte de la identidad.

Las columnas de `B` se representan con enteros bitset. Si los bits positivos
de la entrada son `S`, la salida es `OR(B_col[j] para j en S)`. La exactitud
se sigue de que no existen sumas negativas ni cancelaciones.

Para una matriz constante, si una ruta tiene prefijo de longitud `mu` y ciclo
de longitud `p`, sus productos numéricos son **M^mu y M^p**, independientes de
la máscara y de la fase de entrada. Cada universo puede referenciarlos en
una caché común por exponente, en lugar de copiar matrices por universo.
El salto `T>=mu` satisface `T=mu+q*p+r` y aplica
`M^r (M^p)^q M^mu x`. Todos los factores conmutan aquí porque son potencias
de la misma matriz. Esto deja de justificar la misma simplificación cuando
una futura guarda elija matrices distintas.

La ruta se puebla hasta una máscara conocida o una repetición, aunque el T
consultado sea menor. Todos los nodos nuevos reciben sucesor, distancia al
ciclo, identificador de ciclo y fase. Un ciclo puede almacenarse con rotación
canónica (mínima máscara primero). Los prefijos deben usar segmentos/vistas
o enlaces compartidos: copiar la lista de cada sufijo ocupa O(k²) referencias
en una cola de longitud k. Una propiedad que materialice una ruta solicitada
puede ofrecer un array sin retener todas esas copias.

El ciclo de soportes no implica ciclo de cantidades: `[2]` mantiene la
máscara positiva mientras multiplica el valor por dos en cada paso.

La periodicidad de las potencias booleanas y su interpretación mediante
caminos tienen fundamentos publicados; no son una novedad de este motor.
El artículo [De Schutter y De Moor (1999)](https://www.dcsc.tudelft.nl/~bdeschutter/pub/rep/97_67.pdf)
caracteriza esa periodicidad y sus transitorios. Para nuestro algoritmo
perezoso basta, además, la finitud de las máscaras visitadas.

## Aritmética compacta y exacta

Guardar el resultado en el menor tipo de `uint8/uint16/uint32/uint64/object`.
**El tipo de almacenamiento no decide el del acumulador.** Para `A @ C`
con coeficientes no negativos, una cota válida de cada salida es

```
min(max_i(sum_k A[i,k]) * max(C),
    max(A) * max_j(sum_k C[k,j])).
```

Para `A @ x` sirve `max_i(sum_j A[i,j]) * max(x)`. Las sumas y el cálculo de
la cota deben efectuarse sin overflow; usar `sum(..., dtype=uint64)` sólo
si `n*max_cell <= 2**64-1`, y enteros Python en otro caso. El tipo de cómputo
debe alojar también las entradas, no sólo la cota de salida. La monotonía de
las sumas parciales garantiza que ninguna acumulación supera esa cota.

Si la cota rebasa `uint64`, se pasa a enteros Python/GMP **antes** del
producto. Un array `object` debe contener `int` de Python: guardar escalares
`np.uint64` en él puede conservar operaciones de ancho fijo. Al final puede
comprimirse de nuevo. Los floats no sustituyen esta ruta exacta.

[NumPy documenta el overflow de enteros de ancho fijo](https://numpy.org/doc/stable/user/basics.types.html#overflow-errors).
[`matmul` permite seleccionar `dtype`](https://numpy.org/doc/stable/reference/generated/numpy.matmul.html),
pero no promete BLAS para enteros. Para matrices diminutas, medir el coste
de preparar arrays y cotas frente a un núcleo escalar; no suponer que NumPy
gana siempre. La selección de umbrales debe quedar respaldada por medidas.

## Especializaciones pequeñas, sin componentes

1. **T=0/1, vector cero, matriz cero o identidad.** Resolver antes de crear
   potencias. Para `T=1` no merece preparar un producto general de exponentes.
2. **Una o dos filas vivas.** Tras `y=Mx` sólo esas coordenadas evolucionan.
   El núcleo es `A=M[live,live]`. Una fila usa un escalar. Dos filas usan
   Cayley–Hamilton `A²=tr(A)A-det(A)I`, y `A^k=uA+vI`; cada exponente guarda
   dos enteros en vez de cuatro y evita multiplicaciones de matrices grandes.
   Para duplicar: `(u,v)->(tr*u²+2*u*v, v²-det*u²)`; para un paso adicional:
   `(u,v)->(tr*u+v,-det*u)`. Son coeficientes con signo aunque M sea positiva.
   Si `A*y=y`, devolver y sin construir potencias crecientes inactivas.
3. **Matriz funcional ponderada.** Como máximo un no cero por fila (gather),
   o por columna (scatter). Se conserva al elevar potencias. Guardar destino
   y factor por coordenada evita n² coeficientes por potencia. La orientación
   y la acumulación de scatter deben estar probadas separadamente.
4. **Rango uno exacto.** Si `M=u*v^T`, `M^t x=u*(v^T u)^(t-1)*(v^T x)`
   para `t>=1`. Detectar con gcd y comparaciones enteras, sin SVD. Casos
   `v^T u=0/1` evitan un registro por cada exponente enorme equivalente.
5. **General.** Escalera compartida de cuadrados y aplicación por bits de T.
   Guardar el operador de un exponente reutilizado evita repetir aplicaciones
   de sus bits. Con exponente frío, aplicar los cuadrados al vector evita
   formar un producto completo. La estrategia exacta óptima depende del uso.

El motor general debe resolver cualquier matriz aceptada aunque ninguna
especialización resulte aplicable. Los reconocedores aportan rendimiento,
no cobertura matemática adicional. No incorporar Strassen ni empaquetado
Kronecker sin medir: en tamaños diminutos sus conversiones y temporales
pueden costar más que el producto que pretenden ahorrar.

## GMP y portabilidad

La [guía oficial de eficiencia](https://gmplib.org/manual/Efficiency) advierte
que llamadas, inicialización y asignación pesan en operandos pequeños.
Reutilizar temporales; evitar `init/clear` dentro de cada producto escalar;
considerar reservar bits con `mpz_init2` cuando exista una estimación útil.
[`mpz_addmul`](https://gmplib.org/manual/Integer-Arithmetic) acumula un
producto directamente en el resultado. Saltar ceros y sumar directamente
cuando un factor vale uno evita trabajo. La ruta nativa de enteros acotados
necesita detectar overflow antes de cada operación o usar una cota global.
`__int128` puede ser una optimización opcional, pero no una dependencia
obligatoria de una implementación portable.

## Tres variables, cuatro variables y Cayley–Hamilton

La especialización histórica de `Final_pid_system/small.py` para tres
variables usa la última fila borrada: después de `y=Mx` quedan como máximo
dos salidas vivas. El problema se reduce al par de coeficientes 2×2 descrito
arriba. No es una fórmula de autovalores para una matriz 3×3 arbitraria.

Con cuatro variables pueden quedar tres salidas vivas. Para su núcleo A,
sean t la traza, s la suma de los tres menores principales 2×2 y d el
determinante. Cayley–Hamilton da

```
A³ = t*A² - s*A + d*I.
A**T = c0*I + c1*A + c2*A².
```

Los tres coeficientes son el resto de `x**T` módulo
`x³-t*x²+s*x-d`. La exponenciación binaria de esos polinomios reemplaza
cuadrados de matrices por operaciones sobre tres enteros, posiblemente
negativos. Sólo se materializa la matriz final, reutilizando A². No necesita
raíces, autovalores distintos ni invertir A. La justificación general se
encuentra en las [notas de UNSW sobre Cayley–Hamilton](https://web.maths.unsw.edu.au/~angell/2501/9.pdf).
La elección de este camino requiere contrastar su coste con los cuadrados
de matrices para los tamaños y exponentes usados.

El caso `A=I+N`, `N³=0`, tiene además la fórmula directa
`A**T=I+T*N+T*(T-1)//2*N²`. Un programa real de cuatro variables que la
produce es

```
borrar x3
x1 -> x0,x3
x3 -> x1
x2 -> x1,x3
x3 -> x2
```

Su matriz es `diag([[1,1,0],[0,1,1],[0,0,1]],0)`. Para T positivo,
`(a,b,c,z)` pasa a `(a+T*b+T*(T-1)//2*c, b+T*c, c, 0)`; para T=0
la entrada completa se conserva. El auxiliar se borra antes de usarse.

## El problema inverso y el censo

No toda matriz n×n corresponde a un PID no vacío con exactamente esos n
ejes: si todas sus filas son no nulas, contradice el último borrado.
En cambio, toda matriz M de enteros no negativos puede realizarse añadiendo
n+1 auxiliares. Sean `x[0:n]` las entradas/salidas, `a[0:n]` un banco y b
un temporal. Primero borrar todos los auxiliares y mover cada x_i a a_i.
Después, para cada pareja (j,i), repetir M[j,i] veces:

```
a_i -> (b, x_j)
b   -> a_i
```

Finalmente borrar cada a_i. La matriz completa es `diag(M,0_(n+1))` sin
suponer auxiliares inicialmente cero, porque se han borrado. Es un testigo
constructivo sencillo, no una longitud mínima ni una buena implementación
para coeficientes grandes. Tras quitar filas y columnas cero, la matriz
normalizada vuelve a ser M.

Para mínimos en ejes fijos: BFS desde I usando las operaciones elementales;
cualquier tope de estados/instrucciones debe devolver `complete=False`, no
imposibilidad. Un cálculo completo conserva predecesores de igual distancia.
No limitar los coeficientes si se desean **todos** los mínimos: un camino
mínimo puede generar basura grande y borrarla después. Final separaba la
prueba de longitud con coeficientes acotados y la enumeración posterior de
caminos de esa longitud sin tal cota.

El censo sintáctico de rangos puede usar DP de intervalos del decoder y el
filtro de formas sin guardas ni deltas. El contenido de matrices debe
contarse aparte: cocinar varios PID que colapsan a una matriz no autoriza a
inferir cuántos otros PID no visitados generan esa misma matriz. Distinguir
siempre cobertura demostrada por clase, PID efectivamente cocinados y número
de matrices/soportes distintos. No hace falta factorizar componentes para
obtener ninguno de esos tres contadores.

## Evidencia mínima exigible a las implementaciones

- Ejecución literal de instrucciones frente a `M @ x`, entradas base y
  aleatorias; poderes contra repetición literal para horizontes pequeños.
- Matrices diferentes con el mismo soporte: comparten rutas, nunca potencias
  numéricas. PID diferentes de igual matriz: comparten ambos núcleos.
- Cola que desemboca en ciclo conocido, dos fases distintas del mismo ciclo,
  y consulta de T menor que la cola: los nodos visitados quedan poblados.
- Fronteras 255/256, 65535/65536, 2**32 y 2**64, productos que desbordan el
  almacenamiento y entradas mixtas Python/NumPy; fallback exacto.
- Coordenada de fila cero y columna no cero: no eliminarla en la primera
  aplicación. Coordenada doblemente cero con entrada no cero y T=0/1.
- Núcleo 2×2 con determinante negativo, nulo, positivo y autovalor repetido;
  rango uno y gather/scatter contrastados con el motor general.
- Medir por separado preparación fría, consulta caliente, bytes retenidos y
  números de matrices/soportes/rutas/potencias creados. El coste de escribir
  un entero de millones de bits no desaparece por repetir su soporte.
