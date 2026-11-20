# T10 Construcción y pruebas reproducibles

20 de noviembre de 2026 · Base de mantenimiento `d4bfa4e`. Integración de T10 en `09b52a7`.

- En la base, cambiar CFLAGS dejaba intacto el objeto de Make. También se incorporaba D0_DEFINES desde el entorno al compilar la variante sin SQLite. Las firmas de compilación y enlace invalidan únicamente los objetos o ejecutables afectados. BUILD_DIR permite elegir un directorio por perfil. El sondeo GCC en Alpine comprobó la compilación con -j2, el enlace, la ejecución sin cambios y la recompilación selectiva. No hubo omisiones. [Base](EVIDENCIA_TANDAS_08_10_12_14.md#t10-make-base) · [Validación](EVIDENCIA_TANDAS_08_10_12_14.md#t10-make-final)
- El censo Windows buscaba objetos de un layout anterior. El enumerador y el clasificador enlazan con los objetos del build actual y pasaron un caso de 64 PID. El enlace con WinSQLite sigue atendiendo al catálogo del censo. El benchmark de potencias reprodujo C1128 y pasó tras aplicar /bigobj a su unidad de compilación. [Censo](EVIDENCIA_TANDAS_08_10_12_14.md#t10-census-smoke) · [Potencias](EVIDENCIA_TANDAS_08_10_12_14.md#t10-small-power-fix)
- El mock del descubrimiento interceptaba una API antigua. Al terminar la prueba de base había 181 módulos con prefijo `test_` cargados. La prueba actual verifica los nombres de dos archivos de prueba sintéticos. Se actualizaron comandos y perfiles de la documentación. Pasaron 229 pruebas dirigidas sin omisiones. La suite de partida en Windows con SQLite corregida contabilizó 1.758 métodos, de los que aprobaron 1.735 y se omitieron 23. Pasaron también los diez autoensayos nativos. [Mock previo](EVIDENCIA_TANDAS_08_10_12_14.md#t10-discovery-base) · [Comandos](EVIDENCIA_TANDAS_08_10_12_14.md#t10-docs-dirigidas) · [Suite base](EVIDENCIA_TANDAS_08_10_12_14.md#t10-t14-base)

La tanda ocupó unos 13 minutos de reloj en esta ventana, con sondeos ejecutados en paralelo. Se mantuvo fuera el empaquetado de ruedas previsto para v8.

## Comprobación desde el repositorio

Con GNU Make, un compilador C y GMP, estas órdenes construyen el ejecutable en un perfil separado, cambian los flags y repiten el build. La segunda orden debe recompilar los objetos C y volver a enlazar. La tercera conserva los objetos y el ejecutable. [Reglas de Make](../Makefile)

```sh
make -j2 BUILD_DIR=build/t10-check build/t10-check/pid
make -j2 BUILD_DIR=build/t10-check 'CFLAGS=-std=c99 -O0 -g' build/t10-check/pid
make -j2 BUILD_DIR=build/t10-check 'CFLAGS=-std=c99 -O0 -g' build/t10-check/pid
```

El caso que comprueba el descubrimiento se puede repetir con Python. [Prueba del runner](../UTests/test_native_test_paths.py)

```text
python -B -m unittest -v UTests.test_native_test_paths.NativePathTests.test_suite_creates_local_build_when_using_external_drivers
```
