# Retornos finitos y fases L0

La enumeración continúa siendo `pid-tree-v1`. Estas reducciones pertenecen al
evaluador: el programa original, sus coordenadas y el orden de sus instrucciones
se conservan. La terminación se observa después de una pasada completa, incluido
el caso inicial de valor cero. Una consulta admite un horizonte GMP arbitrario.

Los ejecutores anteriores se seleccionan primero: D0, deltas irreponibles,
reposición finita, una fuente con suministro finito por delta y las reducciones
anteriores. Los certificados adicionales se ensayan sólo cuando esos caminos
no bastan. Un componente rechazado sigue apareciendo explícitamente como
pendiente; no se sustituye por una simulación sin cota.

## Prefijo alcanzable

`coexistence.py/.hpp` propagan ceros y conjuntos imposibles de positividad
simultánea de hasta cuatro variables. El punto fijo abstracto produce un prefijo
estructural H y un mapa de instrucciones que aún pueden actuar. Después de H
pasadas originales se aplica la receta de esa cola, si todos sus componentes
son resolubles. Esta equivalencia está restringida al dominio alcanzado después
del prefijo. Las coordenadas omitidas de la cola conservan su valor.

El almacenamiento usa máscaras pequeñas cuando caben y una representación
exacta de cláusulas al desbordarse. No hay un límite de variables, cláusulas o
pasadas que permita declarar incorrectamente que un componente está resuelto.
El espacio temporal de la prueba se libera al terminar la cocción.

## Parejas con producción anidada

`pair_phases.py` y `pair_phases.hpp/.inc` representan cada pareja por su mínimo
y su diferencia. Se admiten consumidores delta conjuntos y productores
anidados, con excepciones pertenecientes al cierre finito original. Las deltas
restantes deben conservar el certificado de una fuente de suministro finito.
Una variante separada admite consumidores ordinarios del miembro inferior,
sin combinar implícitamente esa ampliación con reservas físicas adicionales.

Cada fase fija el signo de la diferencia. Entre cambios de signo se aplica un
operador positivo D0 con filas adicionales de consumo. La búsqueda localiza la
primera barrera o agotamiento y ejecuta completa esa pasada con las instrucciones
originales. Una producción común a ambos miembros es atómica. Las condiciones
se prueban en su PC original, también cuando el mínimo vale cero pero el miembro
mayor sigue siendo positivo.

Los presupuestos numéricos son propios de la entrada. Para consultar el primer
cero se usa la cota demostrada `PR + PL + rmax + 1`; las diferencias negativas
permanecen exactas. No se guarda un resultado numérico bajo una mera máscara.

## Retornos de respuesta finita

`finite_returns.py` y los encabezados `finite_returns*.hpp` separan cuatro
certificados. Las fuentes de cada delta deben ser bancos privados: ninguna otra
instrucción puede consumirlas.

* **Retornos comparables:** las rutas ordinarias que regresan a los bancos
  tienen respuesta finita. Una orientación de cada pareja hace no negativas
  todas las diferencias entre coeficientes de retorno, incluidos los retardos.
  Se admiten varias deltas y retornos dentro de la misma pasada. El núcleo de
  retorno carece de condiciones; observadores D0 externos pueden tenerlas si
  no regresan al núcleo mediante cantidades ni condiciones.
* **Un solo retardo por retorno:** una delta, ganancias enteras positivas y
  retardos distintos para sus dos fuentes. La respuesta finita del fondo se
  certifica estructuralmente. Se evalúa la recurrencia mediante envolventes
  enteras y lectores desplazados, sin expandir todas las vueltas.
* **Retorno euclidiano:** el certificado comprueba las dos transformaciones de
  las fuentes y un lector polinómico para todo el estado original. Se agrupan
  las rachas de cocientes; los observadores y la terminación se calculan sobre
  las mismas pasadas, sin reducir el resultado a un mero mcd.
* **Condiciones constantes o terminales:** se certifican todas las rutas
  posibles, no sólo la cara en la que todas las condiciones son positivas. Se
  localiza la primera activación de una condición terminal, se reproduce esa
  pasada y se continúa en la cara correspondiente.

Los retardos y acumuladores son coordenadas numéricas auxiliares; no aumentan
el número de bits de las máscaras originales. Los operadores positivos se
internan en la caché común. Las fases sin condiciones comparten el grafo de
soportes; las condicionales conservan sus recorridos y ciclos compartidos.
Las potencias saturadas y las envolventes de una entrada son temporales.
Los retornos escalares largos disponen además de un reloj polinómico positivo
certificado; los casos pequeños conservan su camino matricial. Las pruebas de
ese reloj, las envolventes y el atajo de positividad se explican en
[FINITE_RETURNS.md](FINITE_RETURNS.md).

No se afirma que un programa rechazado tenga actividad infinita. Siguen fuera,
entre otros, retornos incomparables entre edades no admitidos por los otros
certificados, condiciones internas consumidas y bancos compartidos que tampoco
resuelvan los ejecutores previos.

## Calendario opcional y persistencia

`Word.activity()` consulta únicamente trayectorias D0 ya pobladas. Distingue
actividad interna de estabilidad en la frontera de una pasada. Comparte la
huella de producción de cada ciclo y guarda los últimos suministros consultados
cuando requieren recorrer un prefijo. El detector estructural usa dos nodos por
PC; un ciclo de mera espera no demuestra actividad positiva recurrente.

SQLite se usa sólo al guardar o cargar. Los nuevos registros obligatorios usan
`pid-d0-sqlite-v2`; la lectura de instantáneas v1 se conserva. Se comparten los
objetos de matrices, soportes y operadores existentes. Al cargar se comprueban
los certificados y enlaces antes de adoptar el estado completo. El formato se
detalla en `SQLITE_FORMAT.md`.

Las pruebas literales independientes, los contrastes GMP y las mediciones están
en `test_pair_phases*`, `test_finite_returns*`, `test_extensions.py`,
`hot_plan_benchmarks.json` y `feedback_plan_benchmarks.json`. Cocción, primera
consulta y caliente se miden por separado. Los tiempos describen esas cargas y
ese equipo; no constituyen una prueba de optimalidad universal.

El cierre de la implementación, los binarios comprobados, los hashes, las
pruebas completas y los límites de las mediciones están reunidos en
[feedback_plan_validation.json](../Information/feedback_plan_validation.json).
