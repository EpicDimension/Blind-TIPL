# Caché L0 SQLite v1/v2/v3

Formato compartido por Python y C++/GMP para todo L0-D0, con cero, una o dos
condiciones por instrucción, sus recetas de separación y los planes de deltas
irreponibles estrictas o con reposiciones estructuralmente finitas. Los criterios
exactos están en `COVERAGE_MAP.md` y `FEEDBACK_METHODS.md`.
Lee `format=pid-d0-sqlite-v1`, `pid-d0-sqlite-v2` y `pid-d0-sqlite-v3`, conservando la
enumeración `pid-tree-v1`. Los planes históricos ampliados requieren v2; el
ejecutor genérico L0 y las potencias compactas de 4–16 variables requieren v3.
Una instantánea que sólo contiene conocimiento anterior puede seguir en v1/v2.
Un lector que desconoce la versión la rechaza explícitamente. Los identificadores SQLite son locales al archivo;
no son PID ni identidades portables del lenguaje. El snapshot conserva el
conocimiento residente, incluidos compiladores parcialmente expandidos, sin
ejecutar instrucciones durante la recuperación.

## Tablas

```sql
CREATE TABLE IF NOT EXISTS d0_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS d0_objects(
  id INTEGER PRIMARY KEY, kind INTEGER NOT NULL, hash BLOB NOT NULL, data BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS d0_object_hash ON d0_objects(kind,hash);
CREATE TABLE IF NOT EXISTS d0_entries(
  owner INTEGER NOT NULL, slot INTEGER NOT NULL, key BLOB NOT NULL, value BLOB NOT NULL,
  PRIMARY KEY(owner,slot,key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS d0_programs(key BLOB PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS d0_guard_programs(key BLOB PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS l0_programs(key BLOB PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS l0_runtime(key TEXT PRIMARY KEY, value BLOB NOT NULL) WITHOUT ROWID;
```

Metadatos obligatorios: `format` con una de las tres versiones anteriores y
`enumeration=pid-tree-v1`.
No se aceptan versiones incompatibles. No se modifican otras tablas.
`d0_guard_programs` amplía el formato existente: puede faltar en una base que
sólo contiene conocimiento uniforme. No necesita otro metadato de versión;
la identidad y el snapshot condicionado contienen su propia versión 1.
Las escrituras se agrupan en una transacción `BEGIN IMMEDIATE`; un error
revierte el lote. Se conserva el journal y sincronización de SQLite.

`hash` es FNV-1a de 64 bits, en ocho bytes little endian: inicio
14695981039346656037, multiplicador 1099511628211, módulo 2**64. Sólo es
un índice: se compara siempre `data` completa, por lo que una colisión no
identifica objetos distintos. Deduplicación e inserción ocurren en la misma
transacción de escritura.

## Primitivas binarias

- `U(x)`: entero no negativo ULEB128 canónico, cero = `00`.
- `N(x)`: `U(numero_de_bytes)` y magnitud unsigned little endian mínima.
  Cero tiene longitud cero. No depende de limbs GMP ni del ancho de máquina.
- `S(x)`: `N(2*x)` si x>=0, `N(-2*x-1)` en otro caso.
- Todas las secuencias de tamaño variable indican su longitud mediante U.
  Los blobs se consumen completamente; se rechazan truncamientos, residuos
  y codificaciones no canónicas.

`Tree` codifica únicamente `None`, enteros y tuplas. Cada valor empieza por
un byte de tipo; los elementos de una tupla siguen en orden:

| byte | valor | continuación |
|---:|---|---|
| 0 | `None` | ninguna |
| 1 | entero `x >= 0` | `N(x)` |
| 2 | entero `x < 0` | `N(-x-1)` |
| 3 | tupla | `U(count)`, seguido de `count` valores Tree |

Por ejemplo, `None = 00`, `0 = 01 00`, `-1 = 02 00`, `() = 03 00`.
El codec Python usa una pila iterativa. El codec C++ procesa la estructura
de tuplas con profundidad acotada. El DAG y el programa se representan como
tablas y referencias: su longitud o número de estados no aumenta la
profundidad de anidación del snapshot. No se serializan objetos ejecutables,
pickles, punteros ni instrucciones de carga.

## Objetos por contenido

1. **Matriz**: `U(n), U(code), payload`. Filas = salidas. Coeficientes
   unsigned. Se escoge la representación más corta indicada abajo; en empate
   se prefiere la densa. Puede ser una matriz completa o un núcleo reducido;
   el mapa de un preparado establece la relación con las coordenadas públicas.
2. **Soporte**: exactamente el mismo codec de matriz, con coeficientes 0/1,
   ancho original y coordenadas originales. No contiene cantidades.
3. **Preparado**: `U(width), U(active_count), U(active[i])..., U(matrix_id), U(support_id)`.
4. **Ciclo**: `U(support_id), U(count), N(mask[i])...`. Máscara mínima primero;
   pertenece a un soporte uniforme de tipo 2. El ciclo se guarda una sola vez.
5. **Programa condicionado**: `Tree((1, width, program))`, donde `program` es
   una tupla de instrucciones `(sources, guards, targets)`. Cada papel es una
   tupla de índices de variable: `sources` contiene una variable y los otros
   dos papeles contienen de cero a dos. Los papeles de una instrucción son
   disjuntos. Las variables mencionadas ocupan exactamente los índices de 0 a
   `width-1`. Al menos una instrucción tiene guarda. No admite deltas ni llamadas.
   Este objeto identifica el programa, no una matriz ni un soporte uniforme.
   Su conocimiento mutable reside en el slot80.

Las máscaras usan las coordenadas originales: un bit 1 significa variable
positiva y un bit 0 significa variable cero. Las matrices actúan sobre vectores
columna; filas = salidas y columnas = entradas.

Los tipos positivos desconocidos, actualmente mayores que 17, quedan reservados
para otras cachés. Sus objetos y entradas no se interpretan ni borran al
guardar sobre el mismo archivo. El lector usa el identificador y el tipo para
validar las referencias propias. No se garantiza copiarlos a un archivo nuevo:
sus referencias podrían usar un formato futuro desconocido. Una referencia
de un objeto D0 conocido a un tipo incompatible sí se rechaza.

Codec de matrices:

| code | payload |
|---:|---|
| 0 | cero, sin payload |
| 1 | identidad, sin payload |
| 2 | 0/1, bits por filas, bit menor primero, longitud ceil(n*n/8) |
| 3 | n*n uint8 |
| 4 | n*n uint16 little endian |
| 5 | n*n uint32 little endian |
| 6 | n*n uint64 little endian |
| 7 | n*n valores N para coeficientes mayores |
| 8 | `U(nnz)` y parejas `U(gap), N(value)` por posiciones crecientes |

Para code8, primer gap=posición inicial; siguientes gap=posición-previa-1.
Se usa code0 antes de code1; después code2 si todos los valores son 0/1;
en otro caso el menor ancho entre codes3..7. Code8 sólo se elige si es
estrictamente menor que esa representación densa completa.

## Asociaciones y conocimiento

La clave de `d0_programs` es `N(pid), U(limit_mask)` y, en orden L,D,V,H,
`U(limit)` para cada bit presente (bits 0..3). Un bit ausente significa
ilimitado. `value` referencia un objeto preparado de tipo 3. La clave de
`d0_guard_programs` es idéntica y su valor referencia un programa de tipo 5.
Se preserva el espacio de numeración de origen; dos claves pueden referenciar
el mismo contenido compartido. Una asociación existente no se reemplaza por
otro programa.

Los objetos preparados se conservan aunque no tengan asociación PID, incluidos
los creados mediante `from_matrix`. Su descriptor incluye anchura, índices
activos, núcleo y soporte completo. Sólo se retira una coordenada cuando su
fila y su columna son ambas cero; el mapa activo conserva las coordenadas
públicas y el caso T=0 conserva la entrada original. También se conservan las
matrices conocidas que todavía no tengan preparado ni otra referencia de uso.

Cada entrada identifica a su objeto propietario mediante `owner`:

| slot | owner | key | value |
|---:|---|---|---|
| 1 | matriz | N(T) | U(matriz M**T) |
| 2 | matriz | U(i) | U(matriz del cuadrado binario i) |
| 3 | matriz | N(T) | coeficientes exactos, véase debajo |
| 4 | matriz | U(i) | vector de coeficientes del cuadrado binario i |
| 5 | soporte | N(mask) | N(sucesor),U(distancia),U(ciclo_id),U(fase) |
| 6 | soporte | U(variable),N(mask) | U(0) para NEVER; U(1),N(pasos) para primer cero |
| 7 | matriz izquierda | U(matriz derecha) | U(matriz producto) |
| 8 | matriz | vacío | U(núcleo de filas vivas) |
| 32 | matriz | N(mask) | proyección Python: U(count),U(indices)...,U(matriz) |
| 64 | matriz | N(mask) | alcance C++: N(mask alcanzada) |
| 65 | matriz | N(mask alcanzada) | plan C++: U(count),U(indices)...,U(matriz) |
| 80 | programa condicionado de tipo 5 | vacío | Tree del snapshot completo descrito debajo |

Vector de coeficientes: `U(count)` y por elemento `U(0)` para ausente o
`U(1),S(valor)` para presente. Slot3 antepone `U(role)`: 0=escalar,
1=factores diagonales, 2=par Cayley–Hamilton, 3=triple. Slot4 contiene sólo
el vector; su longitud distingue pares/triples. El factor escalar de una
matriz 1×1 es base**T; el de rango uno es traza**(T-1), con T positivo.
Los factores diagonales parciales se fusionan, conservando los ya conocidos.
Los pares usan el orden `(u,v)` en `u*A+v*I`; los triples usan `(c0,c1,c2)`
en `c0*I+c1*A+c2*A²`.

Slot7 expresa el producto ordenado `izquierda @ derecha`. Slot8 conserva el
núcleo formado por los índices de las filas no nulas, tomando esos mismos
índices en las columnas. No equivale a una división en componentes.

En slot32 los índices son crecientes, la matriz es la submatriz indicada y el
conjunto es cerrado bajo las dependencias desde esas columnas. Slot64 conserva
el alcance desde una máscara de entrada; slot65 guarda los índices de las
filas que reciben algún término de ese alcance. Los índices de slot65 pueden
ser un subconjunto de la máscara alcanzada: una fuente puede consumirse y
quedar a cero después de la primera aplicación.

Los slots 32,64,65 son planes internos específicos de backend. Ambos lectores
conservan también los registros conocidos que no utilizan para evaluar. Las
referencias de slots7/8/32/64/65 se conservan como referencias tipadas y se
remapean al guardar en otro archivo; copiar sus bytes con IDs SQLite antiguos
sería incorrecto. Los coeficientes parciales conocidos tampoco se descartan.

Los prefijos no se copian por máscara. Sus sucesores, distancias, ciclos y
fases bastan para reconstruir vistas/enlaces compartidos sin volver a calcular
transiciones booleanas. Para un operador uniforme, las matrices inicial y de
ciclo son las potencias compartidas M**mu y M**p.

## Snapshot condicionado: slot80

Cada objeto de tipo 5 tiene una entrada slot80 de clave vacía cuyo valor es:

```text
Tree((1, root, rows, facts, states, resolved, cycles, nodes, zeros, products, aliases))
```

Son exactamente once campos, todos enteros, tuplas o `None`. Los índices de
`rows`, `facts`, `states` y `cycles` son locales al snapshot y empiezan en cero;
su orden no constituye identidad portable. Sólo los `matrix_id` indicados en
la tabla siguiente referencian objetos globales de `d0_objects`, siempre de
tipo 1.

| campo | contenido |
|---|---|
| 0 | versión `1` |
| 1 `root` | índice del estado raíz, o `None` si todavía no se ha creado |
| 2 `rows` | tupla de matrices simbólicas dispersas; cada una tiene `width` filas |
| 3 `facts` | tupla de hechos `(zeros_mask, positive_clauses, negative_pairs)` |
| 4 `states` | tupla de `(pc, rows_id, facts_id, false_child, true_child, matrix_id, certificate)` |
| 5 `resolved` | tupla de `(mask, leaf_state_id)` para máscaras completas ya resueltas |
| 6 `cycles` | tupla de ciclos; cada ciclo es una tupla de máscaras, rotada para empezar por la mínima |
| 7 `nodes` | tupla de `(mask, successor, distance, cycle_id, phase)` |
| 8 `zeros` | tupla de `(mask, variable, answer)`, donde `answer=None` significa NEVER |
| 9 `products` | tupla de `(start_mask, count, matrix_id)` para productos ordenados aprendidos, con `count>0` |
| 10 `aliases` | tupla de `(pc, rows_id, facts_id, target_state_id)` para avances simbólicos memorizados |

Una fila dispersa es `((column, coefficient), ...)`, con columnas estrictamente
crecientes dentro de `width` y coeficientes enteros positivos. Una matriz
simbólica es una tupla de esas filas. Cada fila expresa una cantidad como
combinación de los símbolos de la entrada al programa. En los estados se
eliminan las columnas que sus hechos prueban cero. Las filas de un contexto
de alias pueden ser las anteriores a esa limpieza.
Python conserva los alias recibidos al volver a guardar. Los nuevos tramos
simbólicos se guardan mediante sus estados canónicos y los enlaces del DAG.

Los hechos describen exactamente una región de entradas:

- `zeros_mask`: todos esos símbolos son cero.
- `positive_clauses`: cada máscara exige al menos un símbolo positivo.
- `negative_pairs`: cada pareja `(A,B)` exige `A` enteramente cero **o** `B`
  enteramente cero. No significa que todos los símbolos de `A|B` sean cero.

La forma normal retira símbolos conocidos cero, conserva las cláusulas
positivas mínimas ordenadas por `(popcount, máscara)` y ordena/deduplica las
parejas con sus lados en orden numérico. La intersección de los lados de una
pareja se vuelve cero; una cláusula positiva contenida en un lado fuerza el
otro a cero. Esta propagación se repite hasta estabilizar. No incorpora una
enumeración de universos ni una prueba SAT completa.

`pc` es la posición de la siguiente instrucción; `pc==len(program)` identifica
una hoja. Los soportes de las pruebas se obtienen de las filas actuales de
sus variables de condición. La condición verdadera exige que todas sean
positivas; con dos condiciones, la rama falsa conserva la disyunción de que
alguna es cero. Los hijos van siempre en orden **falso, verdadero**.

Un hijo `None` está pendiente, no es una rama falsa ni el fin del programa.
`matrix_id=None` conserva una hoja cuya matriz densa todavía no se ha
materializado. `certificate=None` significa no intentado, `0` significa que
el criterio conservador no ha probado invariancia, y `1` significa invariancia
probada. El valor 0 no demuestra que la región no sea invariante. Las hojas
no tienen hijos y los nodos de decisión no tienen matriz ni certificado.
La raíz no restringe la entrada: sus hechos son vacíos.

La identidad de un estado es `(pc, contenido de rows, contenido de facts)`.
Hijos, materialización y certificado son conocimiento añadido a esa identidad;
descubrir un hijo no cambia los IDs de sus antecesores. Los alias conservan
contextos anteriores a un avance determinista y apuntan a un estado con los
mismos hechos y `pc` igual o posterior. Así se recupera también el trabajo
intermedio del compilador, no sólo sus hojas finales.

Los nodos de máscara pertenecen al programa condicionado completo y no al
soporte de una de sus matrices seleccionadas. La distancia indica el número
de pasos hasta el ciclo y la fase identifica el punto de entrada en el ciclo
canónico. Cada sucesor ya poblado tiene su nodo correspondiente. Una consulta
de primer cero puede guardar respuesta 0 sin poblar ningún nodo si la variable
ya era cero; una respuesta positiva o NEVER requiere la trayectoria conocida.

Los productos representan `A[t-1] @ ... @ A[0]` desde la máscara indicada;
`count` puede ser un entero arbitrario. Para acelerar una trayectoria se usa
el tramo inicial, el tramo hasta la fase canónica, potencias del producto
canónico del ciclo y el prefijo final, sin invertir ni conmutar matrices.
Una petición explícita de matriz de ciclo desde otra fase puede materializar
su producto ordenado particular. Todas esas matrices y sus potencias utilizan
el mismo almacén numérico de tipo 1 y los mismos slots universales.

## Fusión, recuperación y alcance del checkpoint

`save` añade o fusiona conocimiento dentro de una transacción y no elimina
registros. Se compara el contenido completo, no sólo hashes o índices locales.
Al fusionar snapshots se remapean filas, hechos, estados y ciclos por sus
identidades; un hijo o matriz pendiente no sobrescribe un resultado conocido.
Los certificados se fusionan en el orden `None < 0 < 1`, conservando cualquier
prueba de invariancia ya obtenida. Resultados conocidos incompatibles para una
misma selección, arista, alias, producto o asociación PID hacen fallar el lote.

`load` requiere un pool/engine vacío. Lee una instantánea consistente, crea
los objetos y enlaza sus referencias en un pool temporal; sólo reemplaza el
destino después de completar la carga. Una carga independiente cierra su
conexión al retornar. La evaluación posterior usa exclusivamente RAM. Los ciclos y sufijos compartidos del D0 básico se
reconstruyen desde los datos guardados, sin calcular de nuevo sus sucesores.

La carga completa sigue siendo el modo por defecto. `Pool.load(path,
programs=...)` selecciona un lote de PID canónicos o pares `(pid, Limits)` y
recupera las dependencias de sus asociaciones. `learned=False` carga las
recetas, matrices de base y enlaces a hijos. Las caras y trayectorias se
pueblan al evaluar. Esta opción también admite la carga estructural de toda
la base si se omite `programs`. Un PID ausente puede analizarse después.

En C++ con GMP, `Engine::load_selected(path, requests, learned)` devuelve
el número de claves solicitadas encontradas. El protocolo de `d0 --batch`
ofrece `loadselected` para la cocción y `loadselectedlearned` para recuperar
también los hechos.
Ambos comandos reciben el número de peticiones, los grupos `PID L D V H` y
la ruta del archivo. Cada `-` indica un límite ausente. `preparechildren ID N`
prepara hasta `N` enlaces visitados en un análisis ya abierto.

Cuando se conocen todos los PID de antemano, una selección conjunta deja que
las raíces compartan en el mismo pool los hijos y las matrices recuperadas.
Por ejemplo, `pool = Pool(); pool.load(path, programs=pids)` carga la lista en
Python. Para reutilizar una conexión entre grupos, se puede usar
`pool = d0_sqlite.load(path, programs=pids, connection=window)` para obtener
un pool por grupo. En GMP la llamada equivalente es
`engine.load_selected(path, requests, true, &window)`.
Agrupar suele reducir el tiempo total y la memoria frente a mantener un pool
por PID, a cambio de esperar a que se complete el grupo antes de evaluar la
primera raíz. Un tamaño de 4 a 8 PID permite probar ese intercambio en lotes
cortos. `console` recupera cada PID bajo demanda.

El guardado compara los registros exactos del archivo dentro de la misma
transacción que fusiona y escribe los cambios. El volcado a un archivo nuevo
exporta todo el conocimiento residente. Guardar sobre el archivo de origen
conserva también los datos añadidos por otras sesiones.

La consola puede guardar las entradas pendientes y sus dependencias en una
sola transacción, usando las mismas reglas de fusión que el volcado. El
registro en RAM se confirma al completar `COMMIT`. Si el archivo se sustituye,
la consola vuelve a escribir los datos residentes necesarios. Las rutas de
aprendizaje sin registro incremental conservan el volcado como respaldo.

Con `--batch --db`, la consola reutiliza una conexión durante hasta 32
salidas de PID en DELETE y hasta 64 si la base ya usa WAL y SQLite incorpora
la corrección. Cada guardado confirma su propia transacción antes de emitir
la medición. El reinicio y el final del lote también cierran la conexión.
La conexión reutilizada conserva el modo de journal. Los demás procesos
pueden leer y guardar con normalidad entre transacciones. Cambia
`journal_mode` desde otro proceso después de cerrar la ventana.
Si la base ya usa WAL, la ventana requiere SQLite con la corrección del
reinicio de WAL y fija `synchronous=FULL` en su conexión. En las versiones
anteriores se usa una conexión por operación. Tras salir de un PID, si el
archivo WAL alcanza 4 MiB, la consola intenta truncarlo sin esperar a otros
clientes. Si un lector o escritor lo impide, mantiene la conexión y vuelve a
intentar a partir de 16 salidas más o en una ventana nueva. Un commit grande
o un lector fijado puede dejar el archivo por encima del umbral.

Las operaciones que reciben un `SqliteWindow` comparten la conexión y
mantienen su transacción individual. Para activar WAL desde una base en
DELETE se usa `SqliteWindow(path, wal_full=True)` en Python y
`SqliteWindow::Mode::wal_full` en GMP. En Python el objeto se pasa como
`connection` a `d0_sqlite.load`, `save` o `checkpoint`. Esta opción está
pensada para bases cuyos clientes de SQLite incorporan la corrección del
[reinicio de WAL](https://sqlite.org/wal.html#the_wal_reset_bug). Los dos
motores fijan `synchronous=FULL` en la conexión y conservan el formato de
caché. En las versiones afectadas, una base que ya usa WAL mantiene la
apertura independiente por operación.

Al cerrar la ventana que activó WAL se intenta truncarlo y volver a DELETE.
Si otro cliente mantiene una transacción abierta, el cierre libera la
conexión de inmediato y los commits confirmados siguen accesibles desde el
WAL. Cierra las ventanas y drena el WAL antes de mover o reemplazar el
archivo. Python usa la SQLite de su intérprete. En Windows, `build.ps1`
acepta opcionalmente `-SqliteInclude`, `-SqliteLibrary` y
`-SqliteRuntime` para enlazar un motor con otra SQLite. La consola conserva
el modo existente.

A partir de 128 objetos de plan, un guardado con cambios puede crear el
índice parcial `d0_learned_owner_v1` sobre el ID del Word codificado en la
cabecera del plan. SQLite lo actualiza al insertar los objetos. Las tablas,
los blobs y la versión del formato conservan su estructura. Si la base
carece del índice o contiene cabeceras que éste no puede identificar, la
selección usa el recorrido completo de cabeceras para validar y resolver
los enlaces.

Se validan el codec, versiones, dimensiones, tipos y límites de referencias,
filas dispersas, mapas, aceptación de máscaras, coherencia de fases/distancias,
avance de los hijos y conservación de hechos de sus regiones. La condición
de cada hijo debe quedar probada o refutada por sus hechos. Estas comprobaciones
estructurales del D0 básico no vuelven a ejecutar el programa, el avance
simbólico, las multiplicaciones, las potencias ni las demostraciones de
certificados. Otros tipos añaden comprobaciones matemáticas: en reservas,
ambos motores vuelven a derivar las aristas originales y contrastan los bloques
y las potencias mediante composición exacta, como se detalla más abajo.

Las cachés que sólo realizan comprobaciones estructurales confían sus valores
matemáticos al productor del snapshot: en ellas, un producto o certificado
alterado que conserve una estructura válida no se verifica reproduciendo todo
su cálculo. Las verificaciones matemáticas específicas se describen para cada
tipo. FNV sirve para deduplicar y no constituye una prueba de corrección ni una
firma. La versión identifica las reglas bajo las que se aprendió el conocimiento.

El checkpoint incluye todo el conocimiento residente conocido por el formato:
preparados sin PID, matrices internadas, estados parciales, hijos pendientes,
hojas aún perezosas, alias, trayectorias, certificados, productos, potencias y
planes de ambos backends. No es una imagen literal del proceso: contadores,
direcciones, capacidades de contenedores y temporales no son identidades.
Índices de búsqueda, enlaces de propietario y perfiles numéricos derivados
pueden reconstruirse de forma económica al cargar.

La secuencia `Python.load(A) -> save(B) -> C++.load(B)`, y la inversa, conserva
el conocimiento conocido aunque `B` sea un archivo nuevo con IDs distintos;
no depende de que el archivo de origen permanezca abierto. Guardar sobre un
archivo existente conserva la unión del conocimiento de ambas sesiones,
que puede contener más datos que la RAM de una sola de ellas. La conservación
de tipos futuros desconocidos sólo se garantiza al conservar ese mismo archivo.

## Composición y cuerpos hijos: objetos 6, 7 y 8

Estos objetos amplían el conocimiento estructural, sin cambiar la enumeración
ni los metadatos obligatorios de la base. `l0_programs` utiliza exactamente la
clave PID/límites de las otras tablas y referencia un objeto de tipo 7. El nombre
de la tabla se conserva también para raíces con llamadas: el namespace de origen
indica cómo interpretar su PID. Las tablas D0 siguen apuntando sólo a sus tipos
anteriores; un padre mixto no se asocia al preparado de uno de sus hijos.

| tipo | data |
|---:|---|
| 6 | `Tree((1,width,program))`, palabra plana uniforme o con deltas |
| 7 | `Tree((1,width,parts))`, donde cada parte es `(word_id, local_to_global)` |
| 8 | `Tree((1,width,events))`, palabra que contiene una o más llamadas |

Una palabra plana utiliza las mismas triples de roles que el tipo 5. Las
palabras D0 con condiciones reutilizan directamente ese tipo 5 y su snapshot80,
que puede conservar raíz e hijos aún sin explorar. El tipo 6 no sustituye a un
tipo 5 condicionado. Los eventos del tipo 8 son `(tag,row)`: 0=ordinaria,
1=CALL y 2=RETURN con `row=None`. Se incluyen todos los RETURN finales; es una
representación de caché y no cambia los cierres implícitos del codec PID.
Su profundidad de tuplas es fija aunque crezca la profundidad del programa.

Las palabras usan índices locales densos. Sus roles y controles de ancestros
se validan, incluida la prohibición de acceder a temporizadores/contadores
desde sus descendientes. Las partes del tipo 7 se ordenan por su menor
coordenada global escrita. Cada mapa es inyectivo y queda dentro de `width`;
las escrituras son disjuntas, los parámetros compartidos no se escriben en
ninguna otra parte y se cubren todas las coordenadas. Las rutas y los índices
de resultados conocidos se reconstruyen de esos datos, sin ejecutar union–find.

La receta no contiene otra copia del IR del padre ni los índices originales
de todas sus instrucciones. Basta el orden interno de sus componentes y los
mapas para componer su efecto; las instrucciones independientes conmutan.
El binding del PID conserva la identidad fuente, como los bindings D0 existentes.

| slot | owner | key | value |
|---:|---|---|---|
| 81 | palabra tipo 6 uniforme | vacío | `U(prepared_id)` de tipo 3 |
| 82 | palabra tipo 8 | vacío | `Tree((1,entries))` |

La ausencia de slot81 significa que la palabra uniforme aún no se ha cocinado.
Una palabra con deltas nunca lleva ese enlace. Guardar y copiar una base no
fuerza su compilación. Un preparado antiguo de tipo 3 que no conserve su palabra
sigue siendo recuperable por sus bindings; reconocer una palabra local nueva
puede requerir su primera compilación. Sus matrices, potencias y soportes
anteriores siguen internados y el nuevo enlace81 evita repetir ese trabajo.

Cada registro de `entries` en slot82 es `(call_index,recipe_id,body_map)`.
`call_index` numera sólo las llamadas directas de esa palabra; `body_map` lleva
las coordenadas de la receta del cuerpo a las de la palabra propietaria. Se
valida su correspondencia con el cuerpo y los roles/orden de sus instrucciones,
sin volver a separar el programa ni cocinar matrices. Los enlaces se fusionan
por índice de llamada; un dato ausente no elimina uno conocido y dos enlaces
incompatibles hacen fallar la transacción.

Analizar un cuerpo es perezoso. Una vez consultado, su receta y su enlace82
forman parte de la instantánea, aunque no tengan un PID independiente. Su
horizonte cuenta pasadas de ese cuerpo. El evaluador de llamadas utiliza el
enlace cuando prepara el cuerpo y determina las vueltas efectivas con el
temporizador y la guarda de la entrada. Los tramos preparados y la pila de
una consulta se reconstruyen en RAM a partir de las recetas y sus eventos.

El índice de cuerpos recupera recetas por instrucciones normalizadas exactas.
Cada padre conserva su enlace y su mapa. `analysis.prepare_children(max_links=128)`
permite preparar el árbol estructuralmente por adelantado. El presupuesto
cuenta los enlaces visitados y el resultado cuenta los enlaces nuevos.

Todos los word_id, prepared_id y recipe_id son referencias tipadas del archivo.
Se remapean al copiar Python→C++→archivo nuevo y en la dirección inversa.
Las recetas, los enlaces de hijos y los preparados pendientes se recuperan en
RAM junto con todo el conocimiento D0; no requieren SQL durante las consultas.

## Eventos de deltas irreponibles: objeto 9

La identidad del plan es `Tree((1,word_id,background_id,mapping))`. `word_id`
referencia una palabra plana de tipo 6 con alguna delta y todas sus fuentes
fuera de todos los destinos originales. `background_id` referencia una receta
tipo 7 estrictamente D0; `mapping` lleva sus coordenadas compactas a las de la
palabra original. Si no hay instrucciones ordinarias, `background_id=None` y
`mapping=()` representan identidad. Un mapa `None` no es válido.

La receta del fondo contiene exactamente las instrucciones de una fuente del
original, en el orden correspondiente a cada componente independiente. Se
validan los roles levantados, la cobertura y las dependencias sin ejecutar
union–find ni cocinar el fondo. No hay PID sintético ni otro binding del programa
original a una palabra reducida. El slot81 sigue admitiendo únicamente un
preparado D0 de tipo 3; no se utiliza para los planes irreponibles.

| slot | owner | key | value |
|---:|---|---|---|
| 83 | plan tipo 9 | `N(mask)` original completa | `Tree(hit)` |
| 84 | plan tipo 9 | `Tree((cut,variable,local_mask))` | `Tree(positive)` |

Los resultados `hit` son:

- `(0,)`: se demostró que no existe ningún evento futuro desde esa máscara.
- `(1,delay,pc)`: primer evento tras `delay` pasadas seguras; `pc` es su posición
  original y corresponde a una instrucción de dos fuentes.
- `(2,next_mask)`: ninguna delta tiene flujo en la pasada local; se conoce el
  sucesor, pero la búsqueda futura puede seguir pendiente.

La ausencia de entrada significa desconocido. Un horizonte agotado nunca se
guarda como NEVER. Los tiempos y máscaras tienen precisión arbitraria.
Al fusionar, una respuesta exacta sustituye a un sucesor parcial compatible;
dos respuestas exactas distintas, dos sucesores distintos o un sucesor frente
a un evento inmediato hacen fallar la transacción.

En slot84, `cut` y `variable` usan las coordenadas del original. La variable
pertenece a las fuentes o guardas de la delta de ese corte; su componente
propietario en el fondo determina el ancho de `local_mask`. `positive` es el
entero 0 o 1 observado antes de la delta, después de las instrucciones ordinarias
anteriores de ese componente. Los parámetros constantes y coordenadas omitidas
no necesitan esta entrada. Las guías de prefijo/ciclo se ensamblan temporalmente
desde esas observaciones y las trayectorias D0 compartidas; no se guardan copias
de todos los sufijos ni un ciclo cartesiano.

El snapshot conserva planes aún no visitados, enlaces a fondos parcialmente
preparados, observaciones y búsquedas parciales. Guardar no fuerza su preparación.
Al recuperar se reconstruyen perfiles de roles y cortes, pero no se repiten
observaciones, sucesores ni búsquedas de eventos conocidas. Las referencias
6/7/9 se remapean entre archivos y backends como las referencias anteriores.
La instantánea contiene conocimiento reutilizable, no los vectores numéricos
privados de evaluaciones ni resultados por entrada.

## Transferencias D0 finitas: objeto 10

Identidad: `Tree((1,word_id,background_id,mapping,finite))`. La palabra de
tipo 5 o 6 es estrictamente D0. `finite` enumera, por PC creciente, el cierre
no vacío de transferencias cuya fuente sólo tiene productores ya incluidos;
las fuentes sin productores constituyen la base. Se valida el cierre mínimo
completo mediante contadores estructurales, sin ejecutar instrucciones.

`background_id` referencia una receta 7 con exactamente las instrucciones que
no pertenecen al cierre, respetando su orden por componente. `mapping` lleva
sus coordenadas compactas al original. Fondo vacío usa `None,()`. Las fuentes
retiradas permanecen constantes durante los tramos del fondo. El plan no
modifica el PID ni amplía los deltas admitidos.

| slot | key | value |
|---:|---|---|
| 85 | `N(mask)` | `Tree(hit)`, con las etiquetas 0/1/2 del slot83 |
| 86 | `Tree((cut,variable,local_mask))` | `Tree(positive)` |
| 87 | `N(mask)` | `Tree((delay,next_mask,additions))` |
| 88 | `N(mask)` | `Tree((steps,terminal_mask,matrix_id))` |
| 89 | `Tree((mask,variable))` | `Tree((pass,pc))` |
| 91 | `N(phase_mask)` | `Tree(None)` o `Tree((1,blocks,pred))` |
| 94 | `Tree((mask,variable))` | `Tree(None)` o `Tree(first_zero)` |

En slot85 el PC corresponde a una transferencia del cierre. El resultado
`NEXT` conserva una pasada completa sin evento; agotar un horizonte no produce
`NEVER`. La fusión tiene las mismas reglas del slot83.

Slot86 observa una variable justo antes de `cut`, con `0 <= cut <= len(program)`;
el último corte está después de la pasada completa. La variable tiene un
propietario mutable en el fondo, que fija el ancho de `local_mask`. El valor
es el entero 0 o 1. Esto incluye los cortes solicitados por el motor de deltas
irreponibles al observar su fondo D0; no se limita a los marcadores finitos.

Slot87 contiene un salto hasta una pasada crítica completa. `delay` cuenta
las pasadas seguras previas: el enlace consume `delay+1`. `additions` es una
tupla ordenada de `(variable,last_pc)` para las últimas sumas positivas de esa
pasada a variables cuyos productores pertenecen todos al cierre. Los enlaces
permiten compartir sufijos sin guardar una trayectoria completa por entrada.

Slot88 referencia una matriz numérica de tipo 1: el producto ordenado de todo
el prefijo finito, hasta `terminal_mask`, donde slot85 demuestra ausencia de
eventos futuros. `steps` es positivo. La cola D0 no forma parte de ese producto.
La aplicación de la cola conserva su partición en componentes; no necesita
construir una matriz global de cola en cada consulta.

Slot89 guarda sólo consultas realizadas. `pass` es la pasada, contada desde 1,
de la última suma positiva futura; `pc` mantiene el corte de la palabra fuente.
`(0,-1)` significa que no habrá ninguna suma positiva. La variable debe tener
todos sus productores en el cierre; no certificar una variable no significa
que sus sumas sean infinitas. El valor inicial no cuenta como suma.

Las guías por fases son vistas temporales sobre enlaces y observaciones. Una
espera enorme se guarda como un entero, sin expandir sus máscaras ni construir
un bitset de esa longitud. Los objetos 9 y slots83/84 anteriores conservan
su significado y validadores. Todas las referencias 5/6/7/10 y matrices se
remapean entre archivos y backends. La recuperación valida estructura y adopta
el conocimiento sin separar, cocinar, observar, buscar eventos ni multiplicar.

Slot91 certifica que el fondo, desde esa máscara de fase, es una permutación
parcial unitaria sobre las coordenadas alcanzables. No está indexado por la
máscara anterior al prefijo. `blocks` contiene, en orden de componente,
`(part_index,local_mask,reachable_indices,matrix_id)`. En partes uniformes,
la matriz y los índices usan las coordenadas compactas del núcleo preparado;
en partes condicionales, las coordenadas completas de su palabra. La hoja
condicional debe tener un certificado de invariancia ya recuperado. La matriz
es de tipo 1; todas sus referencias se remapean al cambiar de archivo.

`pred` contiene una entrada por variable original: `-1` para una fila cero o
el índice de su único predecesor, con coeficiente 1. Ningún predecesor se usa
dos veces. Los ciclos y las cadenas a cero se reconstruyen en espacio lineal;
no se guardan órbitas duplicadas por variable ni matrices dependientes de T.
`None` conserva un rechazo de esta especialización y mantiene el motor general.
El prefijo numérico sigue compartiendo la matriz del slot88.

Slot94 guarda sólo respuestas de primer cero solicitadas al plan finito D0.
`None` significa que nunca se alcanza cero; los demás valores son enteros no
negativos de precisión arbitraria. Un cero inicial corresponde exactamente a
tiempo 0. Esta caché no exige materializar una trayectoria completa.

## Prefijo transitorio fijo de una matriz: slot90

Owner: matriz tipo 1; key vacía. Value:
`Tree((1,k,I,kernel_id,rows))`. Se retiran las filas sin predecesores vivos
hasta alcanzar el soporte estable `I`. `k >= 1` es la profundidad máxima de las
filas retiradas: en `A^k` todas las filas fuera de `I` ya son cero. El núcleo
es `A[I,I]`; `rows` contiene únicamente las filas `I` de `A^k`, cada una como
tupla ordenada de `(column,coefficient)` con coeficientes positivos.

Un descriptor aprendido por una consulta corta puede tener simultáneamente
`kernel_id=None, rows=None`; guardar no fuerza su producto. Con `I=()` el
descriptor completo usa `None,()` y evita construir cualquier prefijo numérico.
Un prefijo completo amplía el descriptor incompleto de la misma estructura al
fusionar instantáneas. La recuperación comprueba el pelado del soporte, los
índices, las dimensiones, el núcleo y el formato disperso; adopta los
coeficientes aprendidos sin recalcular potencias. Slot8 conserva su significado
anterior de una sola capa de reducción y no se reinterpreta.

## Prefijos cortos por destinos unitarios: slot99

Owner: matriz tipo 1; key vacía. Value:
`Tree((1,destination,squares,powers))`. Cada columna tiene como máximo un
coeficiente no nulo, igual a uno. `destination[j]` es su fila de destino,
o `-1` si la columna es cero. Varias columnas pueden tener el mismo destino;
sus cantidades se suman. La especialización se consulta sólo con dimensión
al menos ocho y un horizonte corto, anterior al agotamiento del prefijo fijo.
No altera la selección de los núcleos para horizontes largos.

`squares` contiene los mapas de saltos `2^k`, empezando por `destination`.
`powers` contiene pares `(T,map)` ordenados, sólo para exponentes solicitados
`2 <= T < k`, siendo `k` la profundidad del slot90. Todos los mapas tienen
la dimensión de la matriz y usan índices `-1..n-1`. No contienen cantidades
de entradas concretas. El rechazo aprendido se representa mediante
`Tree((1,None,(),()))` y evita volver a comprobar una matriz no apta.

La recuperación comprueba el mapa base contra la matriz, los cuadrados por
composición de índices y los mapas solicitados con esos saltos. No multiplica
matrices ni ejecuta consultas. La fusión conserva el prefijo común de
cuadrados y la unión compatible de exponentes. La ausencia del slot conserva
la carga de las instantáneas anteriores.

## Deltas con reposición finita: objetos 11 y 12

El objeto 11 tiene identidad
`Tree((1,word_id,ordinary_id,mapping,finite))`. `word_id` referencia una
palabra delta de tipo 6, sin llamadas y con alguna reposición. El cierre
`finite` se calcula sobre todas las instrucciones originales: una instrucción
entra cuando todos los productores de todas sus fuentes ya han entrado.
Todas las deltas deben estar incluidas. Las guardas no añaden productores.
Los irreponibles estrictos conservan el objeto 9.

`ordinary_id` referencia una receta 7 con **todas las instrucciones ordinarias**,
eliminando sólo las deltas. `mapping` conserva el mapa compacto al original.
Se valida la misma separación y el mismo orden usados por el objeto 9.
La familia sintáctica y la enumeración del programa original permanecen iguales.

| slot | key | value |
|---:|---|---|
| 95 | `N(mask)` | `Tree(hit)`, etiquetas 0/1/2 como slot83 |
| 96 | `N(mask)` | `U(operator_id)`, referencia a objeto 12 |
| 97 | `Tree((cut,variable,local_mask))` | `Tree(positive)` |
| 98 | `N(mask)` | `N(endpoint)`, máscara al inicio de la pasada delta |

En slot95, `(1,delay,pc)` es la primera **delta** positiva después de `delay`
pasadas ordinarias seguras, en el PC original. `(2,next_mask)` demuestra una
pasada completa sin deltas positivas; puede incluir reposiciones ordinarias.
`(0,)` demuestra que nunca habrá una delta positiva siguiendo ese fondo.
Un horizonte censurado nunca se convierte en ausencia definitiva.
La fusión de conocimiento parcial y exacto conserva las reglas del slot83.

Slot97 conserva observaciones sobre las fuentes o guardas de una delta en su
corte original; el ancho de `local_mask` lo fija su propietario en la receta
ordinaria. Las observaciones y los prefijos de sus planes D0 internos se
guardan también en sus propietarios existentes, sin duplicarlos aquí.

El conjunto cuantitativo `Q` se deriva de todas las fuentes delta, cerrando
hacia atrás por los productores numéricos originales; las guardas sólo
requieren positividad. Slot96 guarda únicamente el operador ordinario sobre
`Q` hasta el evento exacto del slot95. No representa la pasada delta.
Con `delay>0`, se eliminan todas las columnas inicialmente cero de `Q`,
incluidas las identidades implícitas, que pasan a filas cero explícitas.
Así ambos motores obtienen el mismo operador al aprender por separado.
Con `delay=0` el operador es exactamente la identidad con `rows=()`.

El objeto 12 tiene identidad `Tree((1,width,rows))`, con `width=len(Q)` y
`rows=((i,((j,coefficient),...)),...)`. Se omiten las filas identidad; una fila
cero se representa explícitamente como `(i,())`. Filas y columnas están
estrictamente ordenadas, los índices dentro de dimensión y los coeficientes
son positivos de precisión arbitraria. Una fila identidad explícita se
rechaza para mantener la representación canónica. Los operadores se internan
por contenido en ambos motores y no contienen entradas numéricas particulares.
Pueden conservarse objetos 12 intermedios aún sin referencias desde slot96.

Slot98 conserva el punto de llegada **al inicio** de la pasada delta para un
evento exacto de slot95 con `delay>0` y operador guardado en slot96. El salto
es enteramente D0 y su máscara depende sólo de la máscara inicial. Permite
reutilizar el prefijo booleano aunque no exista una matriz numérica completa.
La carga comprueba los anchos y que los bits de `Q` coincidan con la positividad
del operador disperso aplicado a la máscara inicial. Las cantidades y el
resultado posterior a la delta permanecen privados de cada evaluación.

La carga remapea las referencias 6/7/11/12, valida el cierre y los propietarios,
y adopta los operadores sin recomponerlos. No se guarda un sucesor único tras
una pasada delta, ni un primer cero mixto por máscara: dependen de cantidades.
Los objetos 9/10 y sus slots anteriores mantienen sus reglas.

## Calendario de ejecución y censo

El calendario no añade tipos ni slots al snapshot. Su índice CSR de primeras
fuentes se obtiene de las instrucciones, perezosamente en pasadas largas y
dispersas. La última máscara densa recordada en Python sólo elige entre dos
recorridos exactos. Estos metadatos de ejecución se pueden reconstruir; todos
los hechos matemáticos aprendidos siguen usando los objetos y slots anteriores.

El censo opcional puede compartir un archivo previamente inicializado por el
motor. Su tabla es independiente de los objetos y no cambia la versión:

```sql
CREATE TABLE census_l0_ranges(
  start INTEGER, stop INTEGER, report_json TEXT NOT NULL,
  map_sha256 TEXT NOT NULL, map_2bit BLOB NOT NULL, PRIMARY KEY(start,stop));
```

El intervalo es `[start,stop)`. El estado del PID `p` ocupa los bits
`2*((p-start)%4)` del byte `(p-start)//4`: 0 significa completo, 1 parcialmente
resuelto y 2 ningún componente resuelto. El código 3 no se usa; los bits sobrantes
del último byte son cero. El SHA-256 cubre todo el BLOB.

Cada rango de 2^24 PID requiere 4 MiB, sin una fila por programa. La consulta
usa la lectura incremental de BLOB de Python 3.11 o posterior; en versiones
anteriores conserva una alternativa con `substr`. Guardar y cargar el motor
preserva esta tabla adicional.

## Fuentes finitas, parejas y cortes: objetos 13–15

Los tipos y slots anteriores conservan su codificación. Estas extensiones son
opcionales: las instantáneas antiguas se pueden recuperar con el motor nuevo.
Las evaluaciones siguen usando sólo RAM; SQLite es una instantánea entre sesiones.

| Objeto | Identidad |
|---:|---|
| 13 | `Tree((1,word_id,dead_pcs,pairs))` |
| 14 | `Tree((1,word_id,resources,weights))` |
| 15 | `Tree((1,matrix_id,debit_rows))` |

El objeto 13 referencia la palabra original de tipo 6. `dead_pcs` enumera sus
instrucciones universalmente inactivas en sus cortes; `pairs` contiene parejas
disjuntas con las mismas incidencias de consumo y producción. No guarda una
palabra original modificada. Un modo contiene sólo los signos de las diferencias
invariantes, nunca sus magnitudes.

El objeto 14 selecciona una fuente de suministro finito por delta (se reutiliza
una ya seleccionada cuando es posible). Los índices son coordenadas originales,
ordenados. `weights` tiene el ancho original, con pesos positivos sólo en los
antecesores numéricos de las reservas, y certifica una masa no creciente;
el valor de esa masa depende de la entrada y no se almacena. Una condición
que sólo se lee no aporta masa.

El objeto 15 referencia una matriz cuadrada exacta existente de tipo 1. Las filas
de consumo son rectangulares: una por reserva, cada una una tupla ordenada de
pares `(column,positive_coefficient)`. Una fila vacía significa consumo cero.
Su composición es `(M2*M1, B1+B2*M1)`. Ambos motores internan estos objetos por
contenido. Las identidades iniciales conservan todas las columnas, también las
que están a cero para una entrada particular.

| slot | propietario | key | value |
|---:|---:|---|---|
| 100 | 13 | `Tree(signs)` | `Tree((1,recipe_id_or_None,mapping))` |
| 101 | 14 | `Tree((active_resources,input_mask))` | `Tree((1,next_mask,barrier_pc_plus_one,operator_id))` |
| 102 | 15 | `U(bit)` | `U(operator_id)` |
| 103 | 14 | `Tree((active_resources,masks))` | `U(operator_id)` |
| 104 | 14 | vacío | `Tree((1,recipe_id_or_None,mapping))` |
| 105 | 14 | vacío | `Tree((1,recipe_id_or_None,mapping))` |

Los signos de slot100 son -1/0/+1 (menor/igual/mayor), uno por pareja y en el mismo
orden. Cada modo se prepara perezosamente. Su receta se reutiliza sin repetir la
separación de componentes al cargarla. `None` expresa una receta vacía.
Los modos se pueden compartir cuando las condiciones no distinguen sus signos:
si ningún miembro aparece como condición se usa igualdad; si sólo se observa el
primero, menor e igual comparten igualdad; si sólo se observa el segundo, mayor
e igual comparten igualdad. La carga valida también los modos antiguos antes de
reducirlos a estas claves. La diferencia numérica de una pareja pertenece a la
entrada y no se guarda en el modo.

`active_resources` usa bits de las coordenadas originales. Slot101 describe una
pasada D0 segura o su prefijo anterior a la primera barrera habilitada. Una
barrera es una producción sobre una reserva, su transferencia ordinaria o una
delta entre dos reservas. `barrier_pc_plus_one=0` significa que no hay barrera;
en otro caso la máscara de llegada corresponde al corte anterior a ella. Nunca
se guarda como sucesor único la salida numérica de una pasada delta crítica.

Slot102 guarda potencias exactas de exponente `2**bit`, con `bit>=1`; el objeto
base es la potencia de bit cero. Slot103 conserva productos de prefijos o ciclos
de aristas consecutivas. La secuencia vacía representa la identidad. Las rutas
booleanas y los descriptores aritméticos baratos se pueden reconstruir desde las
aristas y matrices guardadas. Las potencias saturadas de búsqueda, umbrales de
combustible y resultados concretos no entran en la instantánea matemática.

Slot104 es opcional y conserva la receta D0 utilizada cuando el potencial
certificado vale cero. Su mapa usa coordenadas originales ordenadas; `None` y
el mapa vacío representan una cola sin instrucciones. La carga comprueba que
la receta contiene exactamente las instrucciones originales cuya fuente y
condiciones no dependen de ninguna coordenada de peso positivo, y que sus
componentes son D0 completos. No repite la separación para una receta guardada.
Su ausencia en una instantánea antigua es válida: la cola se prepara cuando se
necesita. Un motor anterior que desconozca este slot no puede leer instantáneas
que lo contengan.

Slot105 conserva de la misma forma el calendario ordinario utilizado cuando
todas las reservas seleccionadas están a cero y el potencial aún es positivo.
La receta contiene exactamente las instrucciones ordinarias originales, con
sus condiciones y orden relativo; se excluyen todas las deltas. Su ausencia
también es válida en instantáneas antiguas. Las primeras actuaciones finitas y
las trayectorias de sus componentes usan los objetos y slots D0 ya existentes.
Antes de una posible actuación finita se pueden saltar pasadas ordinarias;
la pasada crítica se ejecuta entera con el programa original. Los atajos de
terminación sólo se usan cuando el avance numérico mantiene la cota demostrada.

La proyección de un operador a un soporte invariante reutiliza matrices de tipo
1 y operadores de tipo 15 existentes; sus filas de consumo siguen siendo exactas.
Los perfiles diagonales, binomiales y de copia entre coordenadas se derivan de
esas matrices en RAM. No modifican los hechos de slot101 ni conservan cantidades
de una evaluación. Las rotaciones de un ciclo pueden compartir un único origen
canónico y un operador de ciclo; el prefijo conserva la fase original de entrada.

## Extensiones v2

El objeto **16** contiene `(1, word_id, familia, certificado)`. Las familias son
1 prefijo alcanzable, 2 parejas con fases y 3 retornos de respuesta finita. La
identidad incluye el Word original; no cambia el PID ni mezcla equivalencias
válidas sólo después de un prefijo con identidades globales.

* Prefijo: `(1, H, instrucciones_conservadas, receta_cola_o_None, mapa)`.
* Parejas: `(1, parejas, reservas, pesos_PR, pesos_PL, variante_unaria)`.
* Retornos: `(1, tipo, ancho, programa, datos)`; tipo 1 comparable, 2 un retardo
  por retorno, 3 euclidiano y 4 condiciones constantes o terminales. Los datos
  contienen enteros, tuplas y matrices de enteros exactos, nunca flotantes.

El objeto **17** contiene `(1, word_id)` y pertenece a un calendario opcional
del Word D0 original. No se comparte el calendario sólo por igualdad de matriz:
la actividad interna de dos instrucciones puede ser distinta.

| Slot | Propietario | Clave / contenido |
|---:|---:|---|
| 110 | 16, familia 2 | `(signos, reservas_activas, máscara)` → `(sucesor, barrera_o_None, operador_15)` |
| 111 | 16, familia 2 | `(signos, reservas_activas, máscaras_del_bloque)` → `operador_15` |
| 112 | 17 | clave vacía → `(1, huellas_de_ciclos, últimos_suministros)` |
| 120 | 16, familia 3 | `(ruta_de_caras, signos, máscara)` → `(sucesor, operador_15)` |
| 121 | 16, familia 3 | `(ruta_de_caras, signos, máscara, longitud)` → `(sucesor, operador_15)` |
| 122 | 16, familia 3 | identidad de ciclo → array canónico de máscaras |
| 123 | 16, familia 3 | identidad de segmento → `(máscaras, unión)` |
| 124 | 16, familia 3 | máscara → sucesor, distancia, ciclo, fase y referencias al segmento compartido |
| 125 | 16, familia 3 | cara → certificado anidado o `None` para una cara D0 |
| 126 | 16, familia 3 | lectores monomiales: H, proyector, pesos y transformación posterior |
| 127 | 16, familia 3 | máscara y variable → primer cero booleano o `None` |
| 128 | 16, familia 3 | máscara → primera activación de condición terminal o `None` |
| 129 | 16, familia 3 | fase sin condiciones → columnas binarias del soporte global compartido |

Los objetos de matrices (1), soportes (2), ciclos (4) y operadores positivos con
filas de consumo (15) mantienen sus formatos anteriores. Slot129 referencia el
soporte internado por sus columnas; sus nodos se conservan mediante el formato
global existente, sin repetir arrays por fase. Las claves de las otras fases
incluyen la ruta de caras anidadas para que una misma máscara conserve su
contexto correcto.

La carga comprueba los certificados contra el Word, las composiciones y los
enlaces de las trayectorias. Los lectores monomiales se verifican estructuralmente
una vez. Sólo se adopta la nueva RAM después de completar la carga. Las
envolventes, diferencias, presupuestos y potencias saturadas de cada entrada
son temporales y no se guardan bajo claves de máscaras. No se accede a SQLite
desde una evaluación caliente.

## v3: estado genérico y pruebas compartidas

El slot **140**, propietario Word de tipo 5 o 6 y clave vacía, contiene:

```text
(4, numeric, bounds, calendar, flat)
```

`numeric` es `(2, width, limits, decisions, denied, clock_states)`.
Los seis límites son nodos, bytes normalizados, celdas, bits de coeficiente,
trabajo y estados de ciclo. `decisions` contiene caminos binarios de los PC
originales: al cargar se reconstruyen y verifican las caras. `denied` conserva
prefijos rechazados; `clock_states` distingue no intentado, probado y rechazado.
No guarda cantidades ni exponentes propios de una consulta.

`bounds` es `(0,)` si no se ha clasificado, `(1,)` si se aplazó y
`(2, kind, weights, method)` si hay certificado. Los tipos son D0, flujo total,
núcleo acotado, RATE y LADDER; los métodos son estructural, cierre OR, pesos
enteros, RATE y LADDER. La carga comprueba sus desigualdades en los PC originales.

`calendar` contiene `(2, roots, nodes, records, orbits)` y lee también su versión
1. Las tablas conservan palabras, pruebas y trayectorias compartidas por
referencias. Una cola abierta y una órbita cerrada tienen representaciones
distintas. Los índices, dimensiones, políticas, transiciones y enlaces se validan.

`flat` distingue no intentado, rechazado y plan admitido. El plan admitido guarda
su perfil de control, capacidad de órbitas y qué operadores completos ya estaban
preparados o rechazados. Su formato interior actual es
`(3, control_limits, orbit_buffer, scalar_ids, cycle_ids, scalar_denied, cycle_denied)`;
lee también las versiones interiores 1 y 2. No incorpora una nueva enumeración
del lenguaje.

Los planes de control lineal y extendido escriben las versiones 5 y 6 del
slot. La versión 7 conserva esos campos y añade una receta al final.

```text
(7, numeric, bounds, calendar, flat, (linear_depth,),
    (phase_kind, phase_prefix, phase_weights, quadratic_depth, geometric_depth),
    (stage, depth, kind))
```

`stage` identifica cruce temprano (1), cara invariante (2), lector con dos
raíces (3) o historial de tres políticas (4). `depth` es 1 o 2 para las tres
primeras rutas y 3 para la cuarta. `kind` distingue calendario afín (1),
cuadrático (2) y garantía de fecha global (3). Los cruces y los lectores de
dos raíces declaran la garantía de fecha. Los campos anteriores pueden estar
vacíos como en sus representaciones de ausencia.

La receta se verifica contra las instrucciones del Word al cargar y se
reserva en el mismo presupuesto compartido. La instantánea conserva una
receta por Word. Al unir sesiones se elige el menor `(stage, depth, kind)`
admitido y se reconstruye el plan antes de guardar. El slot y los formatos
anteriores de SQLite siguen disponibles.

`l0_runtime` conserva el presupuesto global en `ledger`:

```text
(1, max_nodes, max_bytes)
```

La entrada `proofs` usa tablas compartidas, versión 2:

```text
(2, max_nodes, max_bytes, forms, matrices, clocks, records)
forms    = tuplas de coeficientes enteros con signo
matrices = tuplas de índices de forms
clocks   = (warm, period, factor, base_form_ids, drift_form_ids)
records  = (matrix_id, reader_form_id, coefficient_bits, clock_id_plus_one)
```

`clock_id_plus_one=0` representa un rechazo de reloj demostrado por el mismo
procedimiento de certificación. Se lee el formato anterior de registros completos
`(1, max_nodes, max_bytes, records)`, pero se escribe el nuevo. Se rechazan índices
fuera de rango, duplicados, entradas huérfanas e identidades de reloj incorrectas.
Los relojes y filas iguales se comparten también en RAM; esta compartición no
cambia el coste normalizado del presupuesto ni la admisión de los certificados.
La carga selectiva reutiliza una base validada entre raíces de la misma sesión
cuando el perfil y el registro coinciden byte a byte en la transacción de
lectura. Cada raíz conserva sus admisiones locales y comprueba su propio
slot 140. El checkpoint de consola fusiona las pruebas nuevas con el registro
vigente y registra como guardadas solo las novedades confirmadas por `COMMIT`.

El escritor v2 ordena las pruebas por (matriz, lector, límite de bits) y
numera las tablas por primera referencia. Una adición estrictamente al final
de ese orden permite copiar las secciones codificadas y añadir únicamente
las nuevas entradas. El escritor verifica el orden y las referencias de la
instantánea vigente. Los BLOB antiguos o con otro orden válido siguen
pasando por la fusión general.

La unión de instantáneas conserva pruebas compatibles de ambas sesiones.
Una incompatibilidad o una unión que no cabe en su perfil explícito revierte la
transacción; no borra pruebas antiguas para hacer sitio. Los formatos de lectura
y el presupuesto de admisión no son una promesa de RSS máximo del proceso.

## v3: potencias compactas de matrices de 4–16 variables

El slot **141**, propietario matriz de tipo 1 y clave vacía, contiene:

```text
(1, modulus, basis_matrix_ids, coefficient_ladder)
```

Para ancho `n`, `modulus` son los `n` coeficientes con signo de la identidad
`A^n = sum(modulus[i] * A^i)`. La base contiene referencias a las matrices
existentes `I, A, ..., A^(n-1)`. Cada escalón contiene sólo `n` coeficientes,
en lugar de otra matriz de `n*n` entradas. El escalón inicial representa `x` y
cada siguiente es el cuadrado del anterior reducido por el polinomio.

La carga verifica la sucesión de matrices, el polinomio característico canónico,
la identidad de Cayley–Hamilton y todos los cuadrados de la escalera. La unión
de dos sesiones exige la misma base y prefijos compatibles, y conserva la
escalera más larga después de validarla. Una cola antigua corrupta tampoco puede
reemplazar un prefijo válido en RAM durante `save`.

Las matrices diagonales y funcionales, y los polinomios de raíz repetida con
fórmula directa, evitan escaleras innecesarias. El umbral que selecciona cada
algoritmo puede cambiar; los exponentes y las matrices calculadas mantienen sus
identidades y formatos anteriores. La caché de resultados sigue siendo la misma
del propietario matriz.


Para propietarios de ancho 7–16, el mismo slot 141 usa versión interior 2:

```text
(2, modulus, basis_matrix_ids, coefficient_ladder)
```

Aquí el grado `d=len(modulus)` puede estar entre 1 y el ancho `n` del propietario.
La identidad es `A^d=sum(modulus[i]*A^i)` y las referencias son `I,...,A^(d-1)`.
Cada matriz referenciada conserva ancho `n`; el grado del polinomio no reduce
el espacio de variables. Para grado 1 la escalera está vacía; en los demás grados
comienza por el vector que representa `x` y conserva sus cuadrados exactos.

La cocción intenta, en este orden, una diagonal escalar con parte acíclica,
rango pequeño de `A` o `A-I`, una relación de grado a lo sumo cuatro y el
polinomio característico. Las búsquedas limitadas que no prueban una identidad
caen al método siguiente. Las relaciones cortas se verifican sobre toda la
matriz; una coincidencia de algunas entradas no es un certificado.

Al recuperar versión 2 se verifican dimensiones, base positiva consecutiva,
identidad completa del polinomio y cada escalón, sin repetir la búsqueda del
certificado. La unión exige el mismo polinomio y las mismas referencias, y
verifica la cola completa de la escalera más larga antes de incorporarla.
Versión 1 conserva su significado canónico anterior para anchos 4–6. Los
umbrales de selección y los atajos de Jordan, ciclos ponderados y sumas
geométricas no introducen formatos propios ni modifican la numeración PID.

## Compartición en RAM y escritura compacta

Las escaleras escalares dependen del polinomio, no de la matriz que lo
anula. Los propietarios conservan sus bases numéricas y comparten la escalera
validada. Para slot 141, una instantánea nueva escribe la escalera completa
en el propietario con menor blob canónico; los demás declaran sólo su base.
LOAD compara el prefijo conocido, verifica todos los cuadrados nuevos y reúne
las referencias después de validarlos. Una coincidencia de hash no sustituye
la igualdad exacta del polinomio ni la comprobación de su identidad matricial.

El slot 4 mantiene su formato anterior para matrices de dos o tres variables.
Sus filas son respectivamente `(coef_A, coef_I)` y `(coef_I, coef_A, coef_A2)`.
También se comparten las escaleras grandes con el mismo polinomio
característico, y se usa un representante canónico entre los propietarios que
declaran la base correspondiente. LOAD comprueba toda la recurrencia antes
de reunir tablas. Los atajos de raíz triple producen exactamente las mismas
filas que el cuadrado polinómico anterior. Una unión con una DB antigua conserva
sus registros compatibles; no elimina las copias antiguas para hacer sitio.

La potencia intrínseca `A^1=A` se declara siempre en slot 1 aunque una matriz
intermedia aún no haya solicitado ninguna potencia. Python puede mantener
vacíos sus mapas hasta la primera consulta. Esa representación no cambia el
contenido matemático guardado ni requiere cocinar otra matriz al recuperar.
Los mapas vacíos compartidos son inmutables; la primera escritura crea un mapa
privado del propietario.

Las rutas cerradas del calendario se reconstruyen empezando por las cabezas de
sus prefijos y después por los ciclos restantes. Así un orden distinto de las
claves de SQLite no fragmenta segmentos ni hace superar artificialmente el
presupuesto que admitió la instantánea. La recuperación comprueba y carga en
estado temporal antes de adoptar el nuevo grafo y su cargo compartido.

Un primer cero `None` sin nodo asociado sólo se acepta cuando una prueba
estructural del propietario demuestra que una coordenada inicialmente positiva
nunca puede anularse. En una matriz uniforme basta una diagonal positiva; en
un flujo basta que la coordenada nunca se consuma. Las demás fechas necesitan
la transición y el cierre local correspondiente. Los grafos de condiciones se
reproducen simbólicamente contra los PC originales antes de aceptar sus hojas.

Los lectores inferiores booleanos del solver global son datos derivados del
Word: prueban `salida[v] >= entrada[v]` para todas las entradas y guardas. Su
resultado positivo o negativo se recuerda una sola vez en RAM, usando bits de
metadatos existentes. LOAD los deriva de las instrucciones sólo para perfiles
globales ya certificados y anchos admitidos. No añaden slots, valores de entrada
ni una nueva interpretación de los registros anteriores.
