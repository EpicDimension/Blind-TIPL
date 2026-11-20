# Decoder y traductor C/GMP

Misma numeración `pid-tree-v1` que [pid.py](../pid.py), definida en
[FORMAT.md](FORMAT.md). El código usa C99, la biblioteca estándar y GMP.
No depende de Python al ejecutarse y no contiene un evaluador.

`pid.c` comparte el recorrido entre decoder y traductor. Mantiene una pila
explícita y los controles bloqueados; no construye un AST ni conserva todos
los eventos. El traductor tampoco necesita un diccionario de nombres porque
el decoder introduce índices canónicos consecutivos.

## Compilar

En un sistema con compilador C, make, cabeceras y biblioteca GMP:

```sh
make build/pid
make check
```

O directamente, sin make:

```sh
mkdir -p build
cc -std=c99 -Os -Wall -Wextra -Wpedantic Codepp/pid.c Codepp/main.c -lgmp -o build/pid
```

`CPPFLAGS`, `CFLAGS`, `LDFLAGS` y `LDLIBS` pueden indicarse a make para localizar
una instalación GMP específica. El código no requiere APIs Windows o POSIX.
Las compilaciones ejecutadas aquí son Windows x64; las instrucciones Unix
anteriores se ofrecen para reproducir el build, sin afirmar una ejecución local
en Linux o macOS.

En Windows con Visual Studio C Tools y GMP compatible:

```powershell
.\build.ps1
python -B UTests/test_c.py -v
```

El script localiza Visual Studio y, por conveniencia en este equipo, el GMP
incluido en gmpy2. Sólo usa Python para encontrar esos archivos, sin importar
gmpy2. También permite indicar `-Include`, `-Library`, `-Runtime` y `-VcVars`
explícitamente. Todos los productos se escriben dentro de `build/`, ignorado
por Git. Una segunda compilación reutiliza los objetos y ejecutables cuyas
fuentes, dependencias y opciones coincidan. `-Rebuild` fuerza compilación y
enlace. `-PassThru` devuelve el directorio del perfil seleccionado.

Una segunda compilación y la variante de comprobación de memoria:

```powershell
.\build.ps1 -Compiler clang -OutputName pid-clang.exe
$asanDir = .\build.ps1 -Compiler clang -Sanitize -OutputName pid-asan.exe -PassThru
$env:PID_C_EXE = Join-Path $asanDir 'pid-asan.exe'
python -B UTests/test_c.py -v
Remove-Item Env:PID_C_EXE
```

`-Sanitize` instrumenta nuestro código con AddressSanitizer; la DLL GMP externa
conserva su compilación original. MSVC y clang-cl se invocan con `/std:c11`
porque es la opción disponible en MSVC, manteniendo el código fuente C99.
Las advertencias propias se tratan como errores; las cabeceras GMP son externas.

## CLI

```text
pid decode PID [PROFUNDIDAD DELTAS VARIABLES HIJOS]
pid translate PID [ORIGEN4 [DESTINO4]]
pid --batch
```

Los cuatro límites se proporcionan juntos, en ese orden. `-` significa sin
límite. Si se omite un grupo, ese espacio es ilimitado. `translate` usa por
defecto el destino canónico ilimitado. Un destino que no admite el programa
produce un error, sin simplificar ni modificar instrucciones.

Ejemplos Windows desde esta carpeta:

```powershell
.\build\pid.exe decode 415
.\build\pid.exe decode 343 0 - - -
.\build\pid.exe decode 12345 1 0 4 1
.\build\pid.exe translate 343 0 - - -
# 507
.\build\pid.exe translate 507 - - - - 0 - - -
# 343
```

El tercer ejemplo usa L1, D0, V4, H1. Hijos y deltas conservan sus presupuestos
globales. La condición de una CALL permanece accesible en el cuerpo y los
temporizadores/acumuladores ancestrales quedan bloqueados.

El decoder devuelve una lista JSON plana de eventos `[tipo, instruccion]`:
`0` es ordinaria, `1` abre CALL y `-1` cierra CALL con instrucción `null`.
Incluye los cierres finales implícitos para describir el árbol completo.
Por ejemplo, `decode 415` devuelve:

```json
[[1,[[0],[],[]]],[1,[[1],[],[]]],[0,[[2],[],[]]],[-1,null],[-1,null]]
```

El traductor devuelve el PID decimal. El modo batch acepta una orden por línea
con la misma sintaxis y entrega una respuesta por línea, evitando un proceso
por PID. Una orden inválida o traducción rechazada devuelve `null`, diagnóstico
en stderr y estado de salida no cero. El lote continúa tras esos errores.
Como el decoder escribe en streaming, un fallo de recursos o de salida puede
dejar una respuesta parcial; debe comprobarse el estado de salida.

## API C

La API pública está en [pid.h](../Codepp/pid.h):

```c
pid_limits l0 = {{0, 0, 0, 0}, 1u << PID_DEPTH};
mpz_t input, output;
mpz_init_set_ui(input, 343);
mpz_init(output);
int status = pid_translate(output, input, &l0, NULL); /* output = 507 */
mpz_clear(input);
mpz_clear(output);
```

`pid_limits.value` contiene profundidad, deltas, variables e hijos.
Cada bit de `mask` indica que el límite correspondiente está presente:
el cero sigue siendo un límite válido para L/D/H. Variables exige mínimo uno.
Un puntero de límites `NULL` significa ilimitado.

`pid_decode` entrega cada evento a un callback. La fila recibida es prestada
y sólo es válida durante esa llamada. Devolver un valor distinto de cero
detiene el recorrido con `PID_CALLBACK`. Puede omitirse el callback para
recorrer sin emitir salida. No hay estado global mutable ni cachés.

`pid_translate` permite que resultado y entrada sean el mismo `mpz_t`.
Ante un error deja intacto el resultado anterior. `pid_error` describe el
estado devuelto. El PID y los acumuladores son GMP de precisión arbitraria;
los índices, contadores y límites usan `unsigned long`. Un límite textual que
no cabe en ese tipo se rechaza y el núcleo comprueba desbordamientos de índices
y tamaños; nunca trunca el PID. En Windows x64 `unsigned long` tiene 32 bits.
Estos límites físicos de la implementación no cambian la numeración de los
programas que puede representar.

Las divisiones positivas usan [mpz_fdiv_q_ui de GMP](https://gmplib.org/manual/Integer-Division),
obteniendo cociente y residuo. El escritor conserva cada dígito y su peso
en GMP, incluidos los productos de radices de todos los operandos.

## Comprobación y tamaño

[test_c.py](../UTests/test_c.py) compara el JSON completo contra árboles del decoder
público Python y los PID traducidos contra `translate`. No usa `_events`
como oráculo. Por cada compilación comprueba 38.907 órdenes batch y seis
órdenes individuales, incluyendo:

- Las 384 combinaciones pequeñas de L/D/V/H y los presupuestos globales.
- PID de hasta 4.096 bits y traducciones entre espacios en ambas direcciones.
- Destinos imposibles, entradas inválidas y reutilización después de errores.
- Cierres por EOF y retornos explícitos consecutivos a profundidad 1.500.

[test_api.c](../Codepp/Testing/test_api.c) comprueba además alias de entrada/salida, conservación
del resultado ante errores, cancelación de callbacks, cierres EOF y uso posterior
de la API. En Unix se ejecuta con `make check`. En Windows:

```powershell
.\build.ps1 -ApiTest
.\build\test-api.exe
$asanDir = .\build.ps1 -Compiler clang -Sanitize -ApiTest -OutputName test-api-asan.exe -PassThru
& (Join-Path $asanDir 'test-api-asan.exe')
```

El [registro de validación](../Information/c_validation.json) conserva hashes de fuentes y
binarios, versiones y resultados. Pasan MSVC, Clang y AddressSanitizer,
además de ambos ejecutables de pruebas de la API.

Tamaños locales de los ejecutables normales, compilados para tamaño:

| Archivo | Bytes |
|---|---:|
| `build/pid.exe`, MSVC | 17.920 |
| `build/pid-clang.exe`, Clang | 16.896 |
| `build/libgmp-10.dll`, GMP compartido | 1.083.865 |

El tamaño del ejecutable excluye GMP. La variante Clang más su DLL GMP suma
1.100.761 bytes; el runtime C del sistema es otra dependencia. Los binarios
instrumentados y sus DLL de comprobación no forman parte de esa medida.
No se ha medido todavía una compilación estática de GMP.
