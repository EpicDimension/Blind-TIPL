# SQLite WAL/FULL en Python y GMP

Base `697bdff`. Se compiló una sola DLL x64 SQLite 3.54.1 con MSVC /O2,
`SQLITE_THREADSAFE=1` y sincronización FULL por defecto en ambos journals.
Python 3.11 cargó su extensión `_sqlite3.pyd` desde un directorio de prueba
junto a esa DLL. GMP se compiló con la cabecera, biblioteca de importación y
la misma DLL. Se verificaron los SHA3-256 oficiales del ZIP y del amalgamado.
[Descarga de SQLite](https://sqlite.org/download.html)

## Comparación DELETE/FULL frente a WAL/FULL

Cinco pares intercalados por cohorte y motor, con las mismas raíces, el
mismo ejecutable y copias de un SQLite inicial con un tercio de los PID ya
cocinados. Cada ventana abarca hasta 32 PID, con un commit individual por PID.
El total incluye abrir la conexión, activar WAL, resolver el PID, ejecutar,
contabilizar RAM, confirmar el checkpoint, drenar y cerrar. Todas las
mediciones de tiempos usan milisegundos.

| Motor y lote | Total DELETE → WAL | Guardados DELETE → WAL | p95 por guardado DELETE → WAL | Drenaje/cierre WAL |
|---|---:|---:|---:|---:|
| Python, 256 L0 bajos | 1.401,76 → 714,81 | 1.284,62 → 475,71 | 8,03 → 3,10 | 83,30 |
| Python, 64 raíces con hijos compartidos | 362,38 → 198,61 | 318,64 → 119,93 | 7,67 → 2,77 | 21,21 |
| Python, 96 raíces densas | 603,55 → 331,54 | 518,05 → 201,15 | 9,15 → 3,46 | 31,97 |
| GMP, 256 L0 bajos | 1.293,26 → 676,03 | 1.222,64 → 478,24 | 7,79 → 2,90 | 82,67 |
| GMP, 64 raíces con hijos compartidos | 320,68 → 168,60 | 300,06 → 115,66 | 7,47 → 2,88 | 21,60 |
| GMP, 96 raíces densas | 560,20 → 283,20 | 530,48 → 203,75 | 7,86 → 2,91 | 31,66 |

| Motor y lote | Selección con cocción DELETE → WAL | Selección con recuperación DELETE → WAL | Barrido caliente DELETE → WAL |
|---|---:|---:|---:|
| Python, 256 L0 bajos | 49,91 → 75,30 | 51,62 → 63,19 | 1,168 → 1,137 |
| Python, 64 compartidas | 13,02 → 18,37 | 19,04 → 24,89 | 0,839 → 0,866 |
| Python, 96 densas | 20,12 → 32,00 | 21,73 → 26,90 | 2,130 → 2,137 |
| GMP, 256 L0 bajos | 30,90 → 62,51 | 36,11 → 53,55 | 0,176 → 0,205 |
| GMP, 64 compartidas | 7,81 → 13,52 | 11,37 → 17,55 | 0,077 → 0,077 |
| GMP, 96 densas | 12,17 → 24,79 | 14,28 → 19,88 | 0,173 → 0,160 |

La selección acumula el coste de abrir y activar el journal en la primera
selección de cada ventana, repartido por resultado cocinado o recuperado.
El barrido caliente se hizo después del cierre, repitiendo 16 veces las
consultas de estado en RAM. Las diferencias de ese barrido incluyen ruido
del cronómetro. Las variantes escribieron los mismos bytes lógicos dentro de
cada motor y cohorte. Hubo cero guardados completos.

La memoria residente del motor GMP coincidió entre journals. El máximo
muestreado de memoria de SQLite incluidas páginas, esquema y sentencias
aumentó entre 1.624 y 1.720 B, hasta 194–261 kB. La contabilidad de
selecciones Python quedó dentro del 0,1 % entre modos. El RSS incremental
muestreado tras ventanas en Python varió entre 0 y 0,85 MB e incluye el
asignador del proceso. Se mide en el mismo proceso y no equivale a una cuenta
de memoria SQLite.

## Contratos comprobados

- 55 pruebas de persistencia pasaron con la DLL corregida, incluidas las
  nuevas pruebas de modo explícito, rollback, reintento y cierre con lector
  que conserva una transacción anterior. La SQLite del sistema pasó 11
  pruebas dirigidas, con dos omisiones que requieren SQLite corregida.
- En seis bases escritas por motor, el otro motor reabrió y comprobó 832
  estados y fechas contra un intérprete literal, con `quick_check`, la
  cuenta exacta de raíces y el regreso a DELETE tras el drenaje normal.
- Dos procesos terminaron abruptamente después de un commit y durante otra
  transacción pendiente, uno por motor. Se recuperó el commit y se descartó
  la transacción interrumpida. Otro banco alternó escritores Python y GMP
  sobre la misma base WAL activa y verificó integridad, reapertura y STOP.
- Un lector que conserva un snapshot puede impedir el drenaje o el cambio
  de journal. La ventana libera la conexión sin esperar a ese lector. El
  WAL pendiente sigue formando parte de la base hasta el drenaje.

## Uso y reproducción

`d0_sqlite.SqliteWindow(path, wal_full=True)` activa el modo en Python
cuando se pasa a `load`, `save` o `checkpoint` mediante `connection`.
GMP usa `SqliteWindow::Mode::wal_full`. Ambas opciones requieren clientes
corregidos. `--db` y `--batch` conservan el journal del archivo. [Contrato
de persistencia](../Documents/SQLITE_FORMAT.md) · [Corrección de WAL de SQLite](https://sqlite.org/wal.html#the_wal_reset_bug)

La DLL, scripts de preparación, drivers, datos y registros se conservaron
bajo `build/next-optimizations/wal-full/build/wal-full` en el checkout
principal. El banco se ejecuta desde el worktree con
`python -B build/wal-full/bench.py 5`. `ab.json` contiene cada ronda.
`crash-and-exchange.py` y `contract.cpp` comprueban caída, concurrencia y
reapertura.
