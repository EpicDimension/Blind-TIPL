# Compilador textual de PID

Desde la raíz de `0_PID_system`, ejecuta `python -m compiler`. Para usarlo
desde otro directorio, instala el paquete desde la raíz con
`python -m pip install .`. El compilador forma parte de `pid-system` y usa
el códec canónico ilimitado `pid-tree-v1`.

De forma predeterminada, el intérprete usa el motor Python. Para ejecutar
con GMP, compila el motor nativo con `./build.ps1 -D0` en Windows o
`make build/d0` en Linux y pasa su ruta a `--gmp`. La instalación Python
incluye el adaptador GMP y el ejecutable se compila por separado.

## Árboles

Una ordinaria tiene forma `(restas|condiciones|sumas)`. Admite una o dos
restas y hasta dos variables en cada uno de los demás roles. En un rol con
dos variables se usa una coma. Una llamada tiene forma
`[temporizador|guarda|contador instrucciones]`. El temporizador es obligatorio,
y la guarda y el contador son opcionales. Se pueden omitir los roles vacíos
del final.

- `(x)` consume `x`.
- `(x|g)` consume `x` si `g` es positiva.
- `(x||y)` mueve `x` a `y`.
- `[t||c (x||y)]` usa `t` como presupuesto y añade a `c` las pasadas completadas.

Cada cuerpo y la raíz contienen al menos una instrucción. Los roles de una
instrucción son disjuntos. El temporizador y el contador de una llamada son
inaccesibles en todo su cuerpo, incluso dentro de otros hijos. La guarda
sigue accesible. Espacios, tabulaciones y saltos de línea separan tokens.
Un `#` inicia un comentario hasta el final de la línea, también dentro de
un programa. El formateador canónico omite los comentarios.

El alfabeto de nombres, en orden, es
`0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$abcdefghijklmnopqrstuvwxyz_`.
Las etiquetas internas distinguen mayúsculas y minúsculas. `01` y `1` son
etiquetas diferentes. Se numeran desde cero por primera aparición escrita en
el árbol, con cabecera antes del cuerpo. Dentro de un rol el códec imprime
las coordenadas en su orden canónico.

`tree decompile` y `tree format` producen la misma forma canónica. Cada
instrucción de raíz empieza en su propia línea. Un hijo L0 se imprime junto
a su cabecera con espacios entre instrucciones. Los hijos con otros hijos
empiezan su cuerpo en la línea siguiente, con un tabulador adicional. Sus
corchetes de cierre se pegan a la última instrucción. El texto termina en un
salto de línea. Para el PID `5633207` el resultado es

```text
[0
	[1 (2)]]
(3)
```

El formato elimina espacios sobrantes y normaliza los nombres. Conserva el
árbol y el PID. La minimización semántica de instrucciones queda fuera de
este formateador.

## Programas y expresiones

```text
program $dup(x) {
    0=[a,b]
    (x||a,b)
}

program $add(x,y) {
    0=[r]
    (x||r)
    (y||r)
}
```

Los nombres de programa y de variables globales empiezan por `$` y llevan
al menos otro carácter del alfabeto. Por ejemplo, `$9` es un nombre y `9` es
un literal decimal en una expresión. Los parámetros y las demás etiquetas
del árbol son locales a su definición y siguen admitiendo todo el alfabeto.
Si se declara `0=[...]`, va antes de las constantes
positivas y enumera las salidas en el orden deseado. Una salida puede repetirse
o ser también un parámetro o una constante. Una variable se inicializa a
partir de un parámetro o una constante una sola vez. Todas las variables
declaradas aparecen en el árbol. Las demás empiezan a cero. El formateador
ordena las constantes por valor y agrupa las que tienen el mismo valor.

`$add($dup(7).1,9)` selecciona la segunda salida de `$dup`. Cada argumento
puede ser un literal decimal no negativo, una llamada anidada o una referencia
global. Una llamada anidada y una referencia global seleccionan `.0` si se
omite el índice. Cada aparición de una llamada se compila con sus propias
variables. Los argumentos se expanden de izquierda a derecha y se conectan
directamente a los parámetros del consumidor.

En el ejemplo, la expresión genera el PID `7`, el vector inicial
`(9, 7)` y la salida `16` en la coordenada `1`. Con `--no-optimize` genera
el árbol expandido, PID `2597795`. El PID identifica el árbol. Para reutilizar
la firma, las constantes y las salidas, guarda el artefacto JSON o la definición
que genera `--text`. En JSON el PID y las magnitudes de las constantes se
representan como cadenas decimales exactas.

La optimización de expresiones elimina escrituras que no influyen en la
salida, combina transferencias cuando sus variables se pueden compartir y usa
hechos de cero, uno o positividad para simplificar guardas y llamadas de una
sola pasada. Conserva las dependencias entre pasadas de los hijos que pueden
repetirse. En árboles pequeños también prueba permutaciones de nombres y
pares de instrucciones ordinarias que conmutan. Se compara el PID exacto de
cada candidato con el árbol expandido y se elige el menor entre los probados.
La compilación de árboles y definiciones sigue conservando las instrucciones
escritas. La búsqueda se limita a transformaciones que preservan las salidas
seleccionadas y no evalúa los programas de la expresión. La garantía es el
mínimo entre los candidatos generados. Un mínimo absoluto requeriría definir
qué implementaciones y qué valores iniciales son admisibles.

## Archivos de ejecución

Puedes intercalar definiciones, importaciones, asignaciones y expresiones.
Define o importa cada programa antes de llamarlo. Por ejemplo, tras las
dos definiciones anteriores:

```text
$par = $dup(7)
$add($par.1,9)
$dup($par)
$par = $dup(4).1
$par
0
```

El intérprete imprime

```text
16
7 7
4
0
```

Cada expresión se compila y ejecuta por separado. Una llamada exterior sin
selector devuelve todas sus salidas en orden. Un selector como `.1` deja
una sola salida. Una asignación guarda esas salidas como una secuencia y
omite la impresión. Un nombre sin paréntesis lee una variable global y
`$par` equivale a `$par.0`. Una reasignación puede leer el valor anterior
en su lado derecho. Los nombres de programas están reservados durante la
ejecución y una asignación con ese nombre da error.

Las expresiones pueden abarcar varias líneas. Los espacios separan
instrucciones de nivel superior. Cada expresión sin asignar imprime una
línea con sus valores separados por espacios. El intérprete comprueba el
script y todas sus importaciones antes de ejecutar la primera expresión.
Un error de compilación indica archivo, línea y columna y deja la salida
vacía. La extensión sugerida es `.XD`. El intérprete también acepta `.txt`
y otras extensiones.

### Importaciones

```text
# main.xd
import "libreria/operaciones.xd"
$importe(12,19)
```

Una importación lee UTF-8 y usa una ruta entre comillas dobles relativa a
la carpeta donde reside el archivo que importa. Admite `/` y `\` como
separadores. Un `#` dentro de las comillas es parte del nombre. Cada archivo
importado aplica el mismo límite desde su propia carpeta. Se rechazan las
rutas absolutas, los segmentos `..` y los enlaces que salgan de esa carpeta.
Para usar importaciones, ejecuta el script desde un archivo con nombre.

Las expresiones de la biblioteca se ejecutan al llegar a su importación.
Los programas que define o importa quedan visibles en el importador después
de ese punto. Cada archivo ve sus propias variables globales y los programas
que ha definido o importado hasta entonces. Dos definiciones del mismo
programa en el conjunto de importaciones son un error e indican ambas
ubicaciones. Volver a importar un archivo que solo contiene expresiones las
ejecuta otra vez con sus propias variables. Los ciclos se rechazan.

## Comandos

```text
python -m compiler script.txt
python -m compiler script.XD --gmp build/d0.exe
python -m compiler tree decompile 5633207
python -m compiler tree compile arbol.txt
python -m compiler tree format arbol.txt
python -m compiler program compile definiciones.txt
python -m compiler program format definiciones.txt
python -m compiler program run definiciones.txt '$add' 7 9
python -m compiler expr compile definiciones.txt '$add($dup(7).1,9)' --text
python -m compiler expr run definiciones.txt '$add($dup(7).1,9)' --gmp build/d0.exe
python -m compiler expr run 0
```

`-` lee el archivo de stdin. Los subcomandos técnicos `program` y `expr`
leen un archivo de definiciones. `program compile` devuelve un objeto JSON
para una definición o una lista para varias. `program run` y `expr run`
devuelven una lista JSON de cadenas decimales. El modo directo lee las
definiciones una vez y mantiene el motor y sus análisis en memoria.
Cada ejecución hace una pasada raíz sin
`STOP` externo y respeta las guardas y temporizadores internos. Para GMP se
usa `d0 --batch`, con el ejecutable indicado por `--gmp`.

La API Python expone `compile_tree`, `decompile`, `format_tree`,
`compile_program`, `compile_programs`, `format_program` y
`compile_expression`. `run_script` valida la fuente y devuelve un iterador
de las salidas de las expresiones sin asignar. Usa `path=...` para indicar
la ruta del archivo cuando haya importaciones. `Program.initial_values`
construye el vector del motor.
`Program.evaluate` devuelve las salidas seleccionadas con un adaptador de
`compiler.backends`.

Desde el checkout, ejecuta `python -B -m unittest test_compiler` para comprobar
la sintaxis, el PID y las expresiones. La prueba GMP usa `build/d0.exe`
en Windows, `build/d0` en otros sistemas o el ejecutable indicado en
`D0_CPP_EXE`.
