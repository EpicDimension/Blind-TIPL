# Revisión del núcleo uniforme y preparación para D0 con condiciones

Estudio del 17 de octubre de 2026. Se han leído las implementaciones anteriores
y el núcleo actual, sin ejecutar los proyectos históricos ni modificar sus
archivos. Este documento conserva el diagnóstico previo a la implementación.
Sus propuestas y hashes corresponden a aquella instantánea. La implementación
posterior de todos los L0 D0, con condiciones y persistencia del DAG parcial,
se describe en [D0.md](D0.md); la separación por componentes sigue pendiente.

Las referencias de línea corresponden a la lectura de esta revisión; la nueva
persistencia desarrollada en paralelo puede mover líneas o resolver
algunos candidatos. Los hashes al final identifican los archivos revisados.
**Hecho** significa comprobado en el código; **deducción** es una consecuencia
matemática; **propuesta** requiere implementación y medida antes de aceptarse.
Las cifras históricas documentadas no se presentan como benchmarks nuevos.

En esta ronda se han aplicado claves binarias, buffers compartidos con NumPy,
identidades perezosas compartidas, eliminación de filas escalares redundantes,
fórmula vectorial unipotente y persistencia SQLite interoperable. El resto de
los candidatos de esta revisión sigue siendo una propuesta. Las mediciones
finales están en [cache_d0_benchmarks.json](cache_d0_benchmarks.json); los hashes
al pie de esta revisión identifican la instantánea estudiada, no esas fuentes
finales.

## Conclusiones para la siguiente ronda

La representación matemática actual es apropiada: PID, matriz y soporte tienen
identidades separadas; los recorridos son perezosos y sus sufijos se comparten.
El siguiente ahorro importante puede estar en los propietarios y las claves,
además de en multiplicar menos. Una matriz de nueve bytes puede conservar
cientos de bytes de tuplas, índices, metadatos y referencias.

Priorizaría estos experimentos, uno por uno:

1. Claves binarias de contenido y claves nativas para máscaras pequeñas;
   evitar conversiones decimales en las consultas internas de C++.
2. Medir y reducir las representaciones simultáneas de una matriz y su soporte;
   usar identificadores pequeños en relaciones y nodos.
3. Establecer quién posee las potencias derivadas. Expulsarlas de un índice no
   libera memoria si otro índice global sigue reteniéndolas.
4. Guardar referencias a recetas/operadores, no matrices repetidas por máscara,
   fase, PID o exponente equivalente. Materializar operadores de consulta fría
   sólo cuando su reutilización compense la memoria.
5. Comparar persistencia binaria selectiva, SQLite y JSON bajo el mismo contrato
   de recuperación y durabilidad. El formato de contenedor no decide por sí
   solo ni el tamaño ni la velocidad.

No cambiaría ahora la enumeración, los cortes de observación, la regla de poblar
una trayectoria solicitada ni la separación del soporte y las cantidades.
Tampoco introduciría todavía el compilador condicional ni componentes.

## 1. Qué resolvió Final con condiciones

### 1.1 Las guardas se expresan sobre símbolos iniciales

**Hecho.** Cada fila simbólica es una suma no negativa de entradas iniciales.
Una fila es positiva si contiene algún símbolo inicial positivo. Final conserva
tres clases de hechos en `Facts`: ceros obligatorios, cláusulas positivas y
parejas negativas. La pareja `(A,B)` significa que A entero es cero **o** B
entero es cero. No significa que A y B sean ambos cero ni que exactamente uno
deba serlo.

Evidencia: [partitions.py:154](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:154)
y [GUARDS.md:21](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/GUARDS.md:21).

Para dos condiciones, la rama verdadera añade dos cláusulas positivas; la
contraria añade una sola pareja negativa. Esto conserva una bifurcación binaria
sin enumerar las tres combinaciones falsas. La normalización propaga ceros,
conserva positivos mínimos, fusiona parejas con un lado común y elimina
redundancias. Si esas reglas no bastan, `_satisfiable` realiza una búsqueda
exacta sobre cláusulas e incompatibilidades.

Evidencia: [partitions.py:17](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:17),
[partitions.py:32](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:32)
y [partitions.py:93](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:93).

**Deducción.** La futura selección de una matriz depende del soporte de entrada,
pero no de las magnitudes positivas. Eso no hace al programa globalmente lineal.
`si x1>0: x0->x2` conserva cada vector de la base por separado y transforma
`(1,1,0)` en `(0,1,1)`. Reconstruir una única matriz con los vectores de la base
daría una falsa identidad. El oráculo futuro debe ejecutar las instrucciones.

### 1.2 El objeto reutilizable incluye posición, filas y hechos

**Hecho.** `_advance` recorre instrucciones decididas sin conservar un nodo por
instrucción. Sólo bifurca ante una condición ambigua. Su clave compartida contiene
el programa restante, las filas y los hechos; `Compiler._state` incorpora la
posición. Una fuente vacía evita examinar guardas. `_guard_inputs` obtiene un
superset seguro de los símbolos relevantes para decidir las guardas, y `resolve`
proyecta la máscara con ese selector.

Evidencia: [partitions.py:194](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:194),
[partitions.py:378](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:378)
y [partitions.py:540](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:540).

**Deducción.** Compartir sólo por máscara observada o por matriz final sería
insuficiente para compartir una continuación simbólica. Dos historias pueden
tener la misma salida observada y distintos hechos sobre entradas todavía
posibles. La matriz, el selector y el certificado regional son objetos distintos.

**Hecho.** Las hojas conservan filas dispersas y materializan la matriz densa
cuando se solicita. Para vectores simbólicos grandes, `_Rows` usa páginas de
32 filas, hashes reutilizables y copia sólo las páginas cambiadas; por debajo
del umbral utiliza tuplas sencillas.

Evidencia: [partitions.py:216](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:216),
[partitions.py:249](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:249)
y [partitions.py:488](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:488).

**Propuesta para más adelante.** Reutilizar esa idea de filas persistentes si los
programas condicionales grandes lo justifican. Para los tamaños actuales de tres
o cuatro variables, páginas, hashes y diccionarios auxiliares probablemente
añadirían más coste que el que ahorran; eso debe medirse, no asumirse.

### 1.3 Una hoja no equivale automáticamente a un motor uniforme infinito

**Hecho.** `_invariant` comprueba que la imagen de una región conserva sus ceros,
sus cláusulas positivas y sus parejas negativas. `_uniform_leaf` acepta una
hoja cuando las condiciones son globalmente de sólo lectura o cuando esa
prueba demuestra cierre. Sólo entonces `_uniform_engine` la promueve a un
motor de matriz constante. Los soportes de hojas iguales también se comparten.

Evidencia: [partitions.py:464](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:464)
y [guarded.py:146](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/guarded.py:146).

**Deducción.** Para usar M**T dentro de una hoja no basta comprobar que la entrada
actual la visita. Hace falta que todas las iteraciones relevantes permanezcan
en su dominio o conocer exactamente hasta cuándo conserva validez. Una igualdad
en varias muestras no reemplaza ese certificado.

### 1.4 Con matrices cambiantes se conserva el orden

**Hecho.** Los segmentos se indexan por `(máscara,longitud)`. Un ciclo tiene un
producto canónico y una fase, y las otras fases llegan al comienzo canónico
mediante un sufijo. `_prefix` y `_product` conservan el orden de composición;
`itinerary` reutiliza el motor uniforme para elevar el producto del ciclo.

Evidencia: [guarded.py:278](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/guarded.py:278),
[guarded.py:297](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/guarded.py:297)
y [guarded.py:310](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/guarded.py:310).

La simplificación actual `inicial=M**mu`, `ciclo=M**p` vale para una matriz
constante. En un futuro ciclo condicional, las matrices pueden ser distintas y
no conmutar. No deben reutilizarse las claves actuales por longitud como si
identificaran por sí solas un producto regional.

### 1.5 Qué conviene conservar de su persistencia

**Hecho.** Final distingue recuperación fría, consultas preparadas en RAM y
vaciado incremental. `_ColdDict` recuerda también búsquedas fallidas por revisión
del repositorio, y las descarta al cambiar esa revisión. Los propietarios nuevos
se fijan hasta el commit; un rollback no debe convertir un identificador SQL
revocado en conocimiento persistido. La recuperación de un DAG conserva filas,
hechos, rutas y hojas, evitando repetir instrucciones y pruebas de satisfacibilidad.

Evidencia: [persistence.py:31](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/persistence.py:31),
[persistence.py:146](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/persistence.py:146),
[partitions.py:591](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/partitions.py:591)
y [guard_persistence.py:75](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/guard_persistence.py:75).

**Propuesta.** Adoptar las garantías, no todo su sistema de contabilidad,
propietarios débiles, lectores múltiples y spill. La nueva implementación puede
cumplirlas con menos piezas si sólo existe un pool y un repositorio explícitos.
La prueba importante bloquea recompilar/recorrer/multiplicar tras restaurar;
acertar otra vez mediante recomputación no demuestra recuperación de conocimiento.

## 2. Lecciones concretas de legacy y nuevo

### 2.1 legacy: compartir prefijos no elimina el espacio exponencial

**Hecho.** `legacy_pid_system/analyze.py` mantiene una tabla por prefijo del PID.
`_first_table` itera todos los soportes y `_extend_table` reserva y rellena
`[None]*(1<<n)`. Conserva matrices `int64` y bifurcaciones de deltas; sus rutas
rápidas usan cotas y sus caminos exactos comprueban si el resultado cabe.

Evidencia: [analyze.py:587](C:/Users/bvidd/Documents/Claude/Carpeta/src/legacy_pid_system/analyze.py:587),
[analyze.py:678](C:/Users/bvidd/Documents/Claude/Carpeta/src/legacy_pid_system/analyze.py:678)
y [analyze.py:730](C:/Users/bvidd/Documents/Claude/Carpeta/src/legacy_pid_system/analyze.py:730).

**Deducción.** Es útil compartir un prefijo realmente solicitado por muchos PID,
pero conservar todos sus universos puede dominar cualquier mejora aritmética.
El código actual no debe heredar esa tabla ni su techo de representabilidad
`int64`. NumPy/GMP actuales permiten promociones exactas sin ese techo.

### 2.2 nuevo: almacenamiento compacto y lazy son cuestiones distintas

**Hecho.** `matrices.py` separa tipos de coeficientes y tipos unsigned de máscaras,
utiliza buffers respaldados por bytes inmutables y fallback de tuplas de enteros.
`exact_matrix_kernels.py` usa `memoryview` para leer coeficientes compactos como
enteros Python antes de multiplicar; esto evita heredar overflow de escalares
NumPy dentro de un producto que se pretendía exacto.

Evidencia: [matrices.py:1](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/matrices.py:1),
[matrices.py:160](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/matrices.py:160)
y [exact_matrix_kernels.py:74](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/exact_matrix_kernels.py:74).

**Hecho.** Aunque `_LazyPlanStore` construye planes individuales al pedirlos,
reserva una lista de `2**n` posiciones. `_ensure_graph` obtiene todos los sucesores
y crea arrays completos de grados, distancias y entradas. `UniverseMap` y el
compilador de una pasada también conservan todas las matrices de universos.
El límite explícito de dimensión del compilador exhaustivo es 16.

Evidencia: [zero_delta_power_cache.py:121](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/zero_delta_power_cache.py:121),
[zero_delta_power_cache.py:146](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/zero_delta_power_cache.py:146),
[zero_delta.py:2458](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/zero_delta.py:2458)
y [resource_limits.py:13](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/resource_limits.py:13).

**Deducción.** No trasladar esa clase como sustituto del grafo perezoso actual.
Se pueden reutilizar sus ideas de representación sin asumir su política de
materialización. Una reserva de sólo referencias todavía puede ser exponencial.

### 2.3 nuevo: una cota de entradas no es una cota de bytes

**Hecho.** `SharedPowerCache` limita familias, niveles y resultados mediante LRU,
pero advierte que esos límites no acotan bytes de enteros arbitrarios. Sus
estadísticas incluyen matrices retenidas a través de claves y distinguen payload
lógico de overhead Python. Se evita guardar sistemáticamente el producto final
de cada fase y consulta.

Evidencia: [zero_delta_power_cache.py:418](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/zero_delta_power_cache.py:418)
y [zero_delta_power_cache.py:693](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/zero_delta_power_cache.py:693).

**Propuesta.** Medir por separado número de hechos, coeficientes, bits de enteros,
bytes de claves y memoria retenida por propietarios. Una caché de cien matrices
puede ser enorme si contienen enteros de millones de bits; una de muchos miles
de matrices binarias diminutas puede estar dominada por sus diccionarios.

## 3. Duplicación observada en el núcleo actual

### 3.1 Python: clave, buffer y plan de cálculo

**Hecho.** `Pool._matrix` conserva como clave una tupla de tuplas de todos los
coeficientes. `_Matrix` conserva además el buffer NumPy, sumas de filas, listas
de filas vivas y, en tamaños pequeños o gather, filas dispersas; para dimensión
hasta dos conserva también la tupla plana `small`.

Evidencia: [d0.py:226](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.py:226)
y [d0.py:605](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.py:605).

No todas esas representaciones duplican los objetos enteros: las tuplas pueden
compartir referencias y los arrays `object` pueden referenciar los mismos `int`.
Sí duplican cabeceras, slots y, en tipos numéricos compactos, parte del payload.
Las sumas de filas y otros derivados también tienen sus propios enteros.

**Microobservación nueva, sólo de representación.** En este CPython 3.11.8 de
64 bits, `sys.getsizeof` produjo:

| n | Cabeceras de clave tuple-of-tuples | Clave bytes de 2+n² bytes | Coeficientes uint8 |
|---:|---:|---:|---:|
| 2 | 168 B | 39 B | 4 B |
| 3 | 256 B | 44 B | 9 B |
| 4 | 360 B | 51 B | 16 B |
| 8 | 936 B | 99 B | 64 B |

La columna de tuplas suma la tupla exterior y sus filas, excluye los enteros,
el diccionario y el valor. La clave binaria sólo usa en este experimento un
byte de dimensión, un byte de tipo y el payload; no es todavía un formato
implementado ni una medida del ahorro total del motor. No se ha medido su
velocidad de lookup. Para dimensiones grandes haría falta una longitud variable.

**Propuesta P1.** Para matrices unsigned compactas, formar una clave canónica
`(dimensión,tipo mínimo,payload little-endian)` y hacer que el array cacheado
referencie ese mismo payload inmutable. Para matrices de enteros grandes,
comparar tuplas, magnitudes binarias delimitadas y una representación dispersa.
No elegir una clave sólo por un digest sin comparar contenido en una colisión:
la exactitud matemática no debe depender de que nunca colisione un hash.

**Tradeoff.** Empaquetar y hashear bytes también cuesta; puede ganar en memoria
y perder en cocción de una sola matriz diminuta. Separar el coste de crear la
clave del lookup de una clave ya creada. No serializar otra vez en consultas
que ya tienen una referencia al núcleo.

### 3.2 C++: decimal en claves internas y perfiles simultáneos

**Hecho.** `matrix_key` concatena dimensión y coeficientes en decimal. `powers`,
`rank_factors`, `plans`, `reaches` y los nodos de soporte utilizan claves string;
varios caminos convierten una máscara o un exponente GMP a decimal para hacer
lookup. `profile` conserva los `mpz_t` densos, índices CSR y, cuando caben,
un array denso adicional de `uint64_t`.

Evidencia: [d0.cpp:19](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:19),
[d0.cpp:31](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:31),
[d0.cpp:37](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:37)
y [d0.cpp:114](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:114).

**Propuesta P1.** Exportar una magnitud binaria canónica una vez al introducir
contenido; incluir dimensión y longitudes. Para máscaras de ancho <=64, usar
`uint64_t` como clave de trabajo y conservar GMP como fallback. Para exponentes
pequeños comparar una clave nativa con una clave binaria de magnitud grande.
La clave canónica de disco puede ser común a ambos caminos de RAM.

`mpz_export`/`mpz_import` permiten fijar orden y tamaño de palabra sin acceder
a limbs privados. Con palabras de un byte se evita depender del endian del
host. El cero tiene exportación de longitud cero y el signo debe codificarse
por separado cuando corresponda a coeficientes de Cayley–Hamilton.
[Documentación oficial de GMP](https://gmplib.org/manual/Integer-Import-and-Export).

**Tradeoffs y límites.** Con strings diminutos puede funcionar small-string
optimization; cambiar decimal por binario no elimina automáticamente una
asignación. Conservar ambas representaciones anula parte del ahorro. Las
dimensiones 0, 63, 64 y 65 necesitan pruebas: `1ULL<<64` no es una máscara
válida en C++. Nunca truncar una máscara para usar la ruta nativa.

**Propuesta P2.** Perfilar de forma adaptativa: CSR si hay suficiente dispersión;
denso nativo si la densidad y el tamaño lo favorecen. Decidir si interesa
guardar ambos perfiles para una matriz concreta, no imponer tres formatos a
todas las matrices. Un formato tagged `uint8/16/32/64/GMP` de almacenamiento
podría ahorrar mucho en tiny matrices, pero añade ramas, promociones y código;
compararlo primero con la solución GMP+denso64 existente.

### 3.3 Soporte y nodos: compartir el grafo sin hinchar sus registros

**Hecho.** Python ya comparte un segmento por prefijo nuevo y un objeto por
ciclo; `_Node` conserva sucesor, distancia, ciclo, fase, segmento, offset y join.
C++ conserva sucesores GMP, ciclos con vectores GMP y un `shared_ptr<Cycle>`
por nodo. El soporte de C++ usa filas; el núcleo numérico conserva filas y
columnas binarias adicionales para sus proyecciones.

Evidencia: [d0.py:70](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.py:70),
[d0.py:163](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.py:163),
[d0.cpp:105](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:105)
y [d0.cpp:132](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:132).

**Propuesta P1/P2.** Separar la máscara de su id local: `mask -> node_id`, y
guardar sucesor, distancia, cycle_id y fase en arrays de tipos mínimos según
sus máximos observados. Guardar la máscara una vez por nodo y el ciclo una vez
por cycle_id. Un bloque de nodos compartido admite vistas de sufijo sin copiar
listas; el array de ids no tiene que tener `2**n` posiciones.

Para Python comparar arrays de `array`/NumPy con los slots actuales. Para C++
comparar un vector compacto de registros más mapa nativo con el unordered_map
de nodos. El mapa y sus buckets siguen costando memoria: no anunciar sólo el
tamaño del registro como memoria total por nodo. La promoción de ids/distancias
de 8/16/32 bits debe ser exacta o usar directamente un tipo amplio.

Los ids deben sobrevivir a ampliaciones del vector; no conservar punteros o
referencias que un `realloc` invalide. Para máscaras grandes mantener el mismo
contrato con claves binarias/GMP y sus pruebas.

**Propuesta P2.** Hacer que el perfil de soporte de un núcleo reutilice los
bitsets ya internados si comparte ancho y mapa con el soporte del preparado.
Cuando se han retirado coordenadas, conservar el mapa explícito: el soporte
compacto y el soporte original no son el mismo objeto sin una traducción.
No perder el estado inicial de las coordenadas retiradas en t=0.

### 3.4 Potencias: el problema principal es de propietarios

**Hecho.** `_Matrix.power` guarda el operador de cada exponente y lo interna en
`Pool._matrices`. El mismo operador puede estar referenciado por `powers`,
`squares`, `_products`, proyecciones y el diccionario global. En C++, cada Core
posee sus potencias y comparte algunas por referencias, pero las matrices
derivadas no pasan de forma general por un intern global de resultados.

Evidencia: [d0.py:309](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.py:309),
[d0.py:598](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.py:598)
y [d0.cpp:185](C:/Users/bvidd/Documents/Claude/Carpeta/src/0_PID_system/d0.cpp:185).

**Deducción.** En Python, borrar `powers[T]` no garantiza liberar M**T porque
el índice global conserva una referencia fuerte. Un LRU añadido sólo a `powers`
puede cambiar los contadores sin reducir la RAM. Antes de imponer presupuestos
hay que separar raíces/bases, operadores derivados, índices de interning y
trabajo activo. También hay referencias cíclicas `pool -> kernel -> pool` que
no desaparecen únicamente al eliminar una variable del usuario.

**Propuesta P1.** Hacer explícitos esos propietarios y contar bytes únicos por
identidad. Las opciones a comparar son intern débil con propietarios fuertes
controlados, un almacén de operadores por id con conteo de usos, o expulsión
coordinada hacia persistencia. Las bases activas y el conocimiento pendiente
de commit deben quedar protegidos. No trasplantar toda la infraestructura de
Final si el mismo contrato cabe en un propietario más sencillo.

**Propuesta P2.** Política de admisión: conservar la escalera común o los
coeficientes compactos; para un T frío aplicar la receta al vector, y guardar
el operador completo cuando otra consulta lo reutilice o el usuario lo solicite.
Una señal de segunda consulta puede ser pequeña y acotada: no crear una segunda
tabla ilimitada sólo para decidir qué entra en la primera.

Esto intercambia tiempo frío, tiempo caliente y memoria. El benchmark debe
incluir T repetido y T siempre nuevo. La política no puede transformar un
exponente enorme equivalente a identidad/cero/una fase periódica en una entrada
nueva por consulta. C++ ya normaliza varios de esos casos; revisar el mismo
contrato en Python. La memoria de las propias claves T también cuenta.

## 4. Almacenamiento persistente compacto sin imponer el contenedor

### 4.1 Una identidad matemática, varias recetas de payload

**Hecho.** Final serializa cero, identidad, constante, bitset binario, funcional,
denso y disperso, y prueba compresión sólo cuando tiene sentido. Para payloads
grandes usa una muestra para evitar comprimir datos de alta entropía. La
identidad se calcula antes de elegir la receta física.

Evidencia: [cache_sqlite.py:94](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/cache_sqlite.py:94),
[cache_sqlite.py:107](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/cache_sqlite.py:107)
y [cache_sqlite.py:560](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/cache_sqlite.py:560).

**Propuesta.** Mantener esa separación. Una matriz no debe adquirir otra
identidad porque cambie el nivel de compresión, se guarde dispersa o se mueva
a SQLite. Usar un formato versionado con dimensión y dominio numérico explícitos,
y recetas sencillas seleccionadas por tamaño real o una cota barata:

| Contenido | Receta candidata |
|---|---|
| Cero/identidad | tag y dimensión |
| Binario denso | n² bits, sin un entero por celda |
| Funcional | destino por fila/columna y pesos si hacen falta |
| Unsigned denso pequeño | ancho 1/2/4/8 y bytes canónicos |
| Disperso | diferencias de posiciones y valores |
| Enteros grandes | longitudes más magnitudes binarias; comparar con varints |
| Pares/triples CH | tag, signo y dos/tres enteros, asociados al polinomio |

No guardar una matriz de ciclo por fase: los datos de fase referencian la
misma receta o el mismo operador. No escribir una matriz por cada PID que
la comparte; escribir asociaciones a un id de contenido.

### 4.2 Varints: excelentes para enteros pequeños, no un tipo universal

**Hecho.** Final tiene varints unsigned y zigzag firmado. Nuevo añade un lector
que rechaza encodings no canónicos, truncados y con bytes sobrantes, y permite
límites explícitos por campo.

Evidencia: [cache_sqlite.py:32](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/cache_sqlite.py:32)
y [persistence.py:465](C:/Users/bvidd/Documents/Claude/Carpeta/src/nuevo_pid_system/persistence.py:465).

**Propuesta.** Varints para dimensiones, ids, gaps y distancias pequeñas.
Para enteros de muchos bits, una magnitud binaria de k bits necesita alrededor
de k/8 bytes; LEB128 utiliza aproximadamente k/7, además del trabajo de su
bucle. Decidir por tipo y distribución. Los coeficientes numéricos son no
negativos, pero pares/triples CH pueden ser negativos: no reutilizar un lector
unsigned sin codificar signo.

No confundir nuestro varint arbitrario con el varint interno de SQLite:
el segundo codifica hasta 64 bits y ocupa entre uno y nueve bytes.
[Formato oficial de SQLite](https://www.sqlite.org/fileformat2.html).
PID, máscaras y exponentes arbitrarios deben conservarse como BLOB/texto
exacto u otra representación explícita, no truncarse a `INTEGER` de SQLite.

### 4.3 Qué normalizar y qué agrupar en tablas

**Hecho.** Final separa matrices, soportes, relaciones PID, potencias,
sucesores, ciclos y nodos. Cada nodo referencia un ciclo por id. Al serializar
un ciclo compartido conserva una referencia fuerte mientras memoriza `id(cycle)`
para evitar reciclar ids y rehashear todo el ciclo por nodo.

Evidencia: [cache_sqlite.py:275](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/cache_sqlite.py:275)
y [cache_sqlite.py:909](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/cache_sqlite.py:909).

**Propuesta.** Repositorio base con ids pequeños para matrices y soportes,
asociaciones `(lenguaje,PID)->preparado` y `(base_id,T)->result_id/receta`.
Para muchos nodos de un mismo soporte comparar registros individuales con
chunks binarios de nodos y un índice de máscara. La primera opción favorece
lectura selectiva y actualizaciones; la segunda puede reducir el coste de
cabeceras y B-trees, pero obliga a leer/recomprimir un bloque al cambiarlo.

`WITHOUT ROWID` puede ayudar en relaciones pequeñas de clave compuesta;
no debe aplicarse por costumbre a tablas de payloads grandes o a una única
clave `INTEGER PRIMARY KEY`. SQLite documenta que la ventaja depende del
tamaño de filas y de las claves. [Documentación oficial](https://www.sqlite.org/withoutrowid.html).

La lectura selectiva debe recordar ausencias por revisión para no repetir
SELECT de la misma clave inexistente. Una modificación o rollback debe invalidar
esa memoria de ausencias. Las consultas calientes preparadas no deberían hacer
SQL. El registro de pendientes debe ser explícito si hay expulsión/deleción:
un simple cursor `len(diccionario)` no identifica qué hechos nuevos quedan
por guardar cuando se borran y añaden entradas manteniendo la misma longitud.

### 4.4 SQLite frente a JSON: comparación que sí informa

No se ha medido en este estudio una victoria de SQLite sobre JSON. Son ejes
distintos el payload, la indexación, la carga selectiva y la transacción.

Comparar al menos:

- JSON completo, JSON comprimido y formato binario equivalente para una
  exportación completa de los mismos hechos.
- SQLite con blobs binarios, transacciones por lote y lectura completa o
  selectiva según el escenario.
- Consulta selectiva de una matriz y consulta de todos los hechos; si JSON
  necesita un índice adicional, incluir su construcción y tamaño.
- Vaciado inicial, vaciado sin novedades, pequeño lote nuevo, recuperación
  de proceso nuevo y rollback; misma garantía de durabilidad y mismo cierre.
- Tamaño de archivo, WAL/journal e índices; tiempo frío y caliente separados.

Una prueba de cargas enteras no demuestra lookup selectivo más rápido, y una
prueba con SQLite caliente no debe compararse con volver a parsear JSON entero
en cada evaluación si esa no sería la política real del programa.

## 5. Contratos para reutilizar después el uniforme

Estos son requisitos de diseño futuro, no capacidades condicionales añadidas.

### 5.1 Matriz regional con dominio explícito

Una hoja deberá ofrecer `(filas/M, hechos, mapa_de_ejes, selector, certificado)`.
El contrato es `F(x)=M*x` para toda entrada que satisfaga los hechos, no fuera
de ellos. La caché numérica puede ignorar el origen de M; la selección de hoja
y la prueba regional deben conservar sus propios ids y versiones.

### 5.2 Dominio cerrado o horizonte válido

Promover una hoja a iteración uniforme exige `x en R => M*x en R`, demostrado
para toda R. Alternativamente, un segmento uniforme debe declarar hasta qué
frontera puede aplicarse y devolver el estado al compilador de control después.
Las guardas de sólo lectura permiten fijar una cara por su positividad; una
guarda mutable necesita prueba, aunque no aparezca como fuente de la última
instrucción.

### 5.3 Unas filas uniformes no bastan para un subsistema autónomo

Si un conjunto U tiene las mismas filas en todas las regiones, pero esas filas
leen variables fuera de U, su evolución recibe una entrada externa cambiante.
No basta elevar `M[U,U]`. Es necesario demostrar cierre de dependencias o
representar correctamente ese forzamiento y su reloj. Esta es una condición
para la futura extracción, no una propuesta de descomponer ahora.

Ejemplo: `x0'=x0+x1` es una fila uniforme, pero elevar sólo `[1]` para x0
perdería la contribución de x1 si x1 cambia en el resto del programa.
Un parámetro externo constante puede aumentarse al estado sólo con su
invariancia demostrada y un mapa explícito.

### 5.4 Ceros, soporte y ejes

Retirar una columna conocida cero en una región es una simplificación regional.
No convierte esa variable en globalmente irrelevante. Para retirarla a lo
largo de varias pasadas hace falta conservar la prueba de que no reaparece.
La eliminación global actual requiere fila **y** columna cero y trata t=0
por separado; debe seguir siendo válida sin depender de hechos futuros.

El soporte de M comparte una transición numérica de esa hoja. No identifica
por sí solo la función de selección entre hojas. Distintos programas
condicionales con hojas de igual soporte pueden cambiar de hoja de forma
distinta. Ninguna clave de caché debe confundir esos dos objetos.

### 5.5 Reloj y primer cero

El uniforme devuelve estado y primer cero en fronteras de pasadas completas,
incluido t=0. Una futura composición debe declarar cuántas pasadas representa
cada operador y conservar la parada global antes de evaluar cantidades.
Igualdad del vector final no implica igualdad de todos los primeros ceros
intermedios si se han agregado varias pasadas en un operador.

### 5.6 Persistencia de pruebas y recetas

Separar versión de semántica, formato de payload y versión de una optimización
reconstruible. Cambiar una receta de potencia o el nivel de compresión no debe
cambiar el PID ni la matriz. Al restaurar una región promovida, recuperar la
prueba y sus hechos junto con la referencia a M; no guardar sólo un booleano
sin el objeto que lo justifica. Revalidar forma, ejes y dominio de los datos.

## 6. Especializaciones fiables que aún merecen un experimento

No todas tienen prioridad sobre reducir claves y propietarios.

| Candidato | Condición exacta | Medida decisiva | Riesgo/coste |
|---|---|---|---|
| Producto explícito de matriz con filas muertas | M=E*R, A=R*E; M**T=E*A**(T-1)*R para T>=1 | `power(T)` de PID4 con tres filas vivas | Aplicar T-1 correctamente y reconstruir t=0 |
| Funcional ponderado scatter, además de gather | <=1 no cero por columna o por fila | ciclos/colas con pesos, varios n y T | Orientación y acumulación distintas; detector tiene coste |
| Binomial de grado pequeño | A=lambda*I+N, N**d=0 demostrado | T nuevo enorme, Jordan y triangular | No confundir uniformidad de diagonal con nilpotencia |
| Receta CH compartida por polinomio | mismo polinomio certificado y dominio aritmético | muchos núcleos distintos, mismo T | Operadores siguen siendo propios de cada matriz |
| Cotación más ajustada de productos compactos | cotas por sumas de fila/columna, calculadas sin overflow | matrices dispersas con máximo grande | Calcular la cota puede costar más que el producto pequeño |
| Saltos de soporte por cuadrados booleanos | matriz uniforme constante | `mask_after` con período largo | La consulta explícita de trayectoria sigue teniendo que poblar sus nodos |

Final ya contiene planes funcionales y nilpotentes en
[structured.py:20](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/structured.py:20)
y [matrix_plans.py:167](C:/Users/bvidd/Documents/Claude/Carpeta/src/Final_pid_system/matrix_plans.py:167).
Los casos cúbicos actuales cubren algunos atajos de grado tres; no los
contabilizaría otra vez como una mejora nueva. Para binomiales generales,
detectar un grafo residual acíclico es una prueba de nilpotencia cuando N es
no negativa, no una invitación a factorizar componentes.

Los certificados diagonales de positividad pueden responder ciertos NEVER
sin recorrer toda la órbita, pero no cambiarían silenciosamente el contrato
actual de poblar una trayectoria solicitada. Su utilidad debe medirse en una
consulta que no prometa ese recorrido; si `apply` necesita poblarlo igualmente,
el certificado previo puede no ahorrar trabajo total.

## 7. Protocolo de medición para aceptar cambios

### Tiempo

Separar importación/arranque, decode+cocción, primer análisis de soporte,
primer T, T repetido, T nuevo con escalera caliente y apertura desde disco.
Para cada candidato mantener los mismos PID, límites, ejes, entradas y T.
Las microcomparaciones del núcleo no deben incluir en un brazo JSON/IPC y
en el otro sólo una multiplicación interna.

Cohortes mínimas: tamaños 0/1/2/3/4/8/16; cero, identidad, dispersa funcional,
densa, rango uno, Jordan, nilpotente y genérica; coeficientes en las fronteras
255/256, 65535/65536, 2**32 y 2**64; matrices externas y PID reales. Incluir
una entrada que no alcance el subsistema creciente para comprobar proyecciones.

### Memoria

Contar una sola vez cada buffer, matriz, entero grande o ciclo compartido, y
por separado las referencias que lo mantienen vivo. Reportar payload lógico,
bytes retenidos de objetos/containers y pico de proceso. `ndarray.nbytes`
no incluye objetos referenciados por dtype object. `tracemalloc` no es una
medida completa de todas las asignaciones nativas de GMP.

Prueba de estrés específica: muchos T distintos de una sola matriz; muchos
PID que colapsan a una matriz; muchas matrices del mismo soporte; muchas
trayectorias que desembocan en un ciclo conocido; eliminar preparados y comprobar
qué sigue retenido por el pool. Repetir después de flush y recuperación.

### Correctitud y reutilización

Exigir oráculo literal, potencias pequeñas por repetición y pruebas de fases,
T=0, filas/columnas muertas, signos de CH y promoción. Para persistencia,
recuperar en un proceso nuevo con recompilación y multiplicaciones bloqueadas.
Para claves hash, forzar colisiones en un hash de prueba y comprobar que la
igualdad de contenido sigue protegiendo la reutilización.

No aceptar una reducción de bytes si cambia la numeración o descarta conocimiento
pendiente de commit. No aceptar una mejora caliente que oculte una regresión
de cocción importante sin indicar el umbral de amortización.

## Archivos examinados y huellas

SHA-256, primeros 16 hexadecimales, capturados durante esta revisión:

| Archivo | Huella |
|---|---|
| `0_PID_system/d0.py` | `1d8a31d277f9e95a` |
| `0_PID_system/d0.cpp` | `b0aef09ce4276e8c` |
| `0_PID_system/d0.hpp` | `99bb76b5c2151f97` |
| `Final_pid_system/partitions.py` | `7a858fff33789ced` |
| `Final_pid_system/guarded.py` | `ed80ce7740c93bf5` |
| `Final_pid_system/guard_persistence.py` | `19608d6a6cd580b1` |
| `Final_pid_system/cache_sqlite.py` | `99f6b1b584fa9699` |
| `Final_pid_system/persistence.py` | `4ba265644f6c0242` |
| `legacy_pid_system/analyze.py` | `7a433a616a7b19fb` |
| `nuevo_pid_system/zero_delta.py` | `32e397e3f0a52b82` |
| `nuevo_pid_system/zero_delta_power_cache.py` | `f623436180904890` |
| `nuevo_pid_system/exact_matrix_kernels.py` | `472861bada58de89` |
| `nuevo_pid_system/matrices.py` | `3ecfd0e3c9eaa70a` |
| `nuevo_pid_system/persistence.py` | `d627644cc780f34a` |

También se consultaron `Final_pid_system/GUARDS.md`, `small.py`,
`matrix_plans.py`, `nuevo_pid_system/zero_delta_compiler.py` y
`resource_limits.py`. No se importaron los proyectos históricos, evitando
que rutas Numba con `cache=True` escribieran caches al examinarlos.
