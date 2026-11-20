# T36 Compilación incremental

20 de noviembre de 2026 · Base `1287103`

`make check` acepta un directorio absoluto, relativo o con barra final. Un destino vacío se rechaza al leer el Makefile. El objeto de perfil SQLite conserva tanto los `CPPFLAGS` del invocador como `SQLITE_CFLAGS`. Las firmas tienen en cuenta `COMPILER_PATH` en compilación y `LD_RUN_PATH` en enlace. El control de RPATH conservó `$ORIGIN` con las comillas del invocador. La firma de un `PATH` exportado sí perdía el dólar. Ahora se registra el valor que el shell entrega a la herramienta. [Fallos reproducidos](../build/evidence/t36-gcc-control.log)

En Alpine con GNU Make 4.4.1 y GCC 14.2 pasó `python3 -B UTests/validate_make_incremental.py`. Comprueba las firmas, la inclusión de una cabecera SQLite distinta, los destinos y la ausencia de recompilación si nada cambia. Con un destino absoluto pasaron el autoensayo de la API C y las 14 pruebas de `UTests/test_c.py`. [Make y API C](../build/evidence/t36-gcc-final.log)

En Windows, el censo y el clasificador quedan en `build/census-l0-u64/` con su propio bloqueo y la DLL GMP del perfil sin SQLite. La sonda conservó una DLL testigo del build ordinario, comprobó el SHA-256 de la copia del censo y pasó las fases de escaneo y dominios con 128 PID. `-ReuseExisting` rechazó el perfil con DLL distinta. [Control](../build/evidence/t36-census-control.log) · [Validación](../build/evidence/t36-census-final.log)

La prueba adicional de enlace con una SQLite 3.54.1 privada se registra por separado. Los scripts de wheels y el contenedor de empaquetado siguen en la tanda de distribución. [SQLite privada](../build/evidence/t36-gcc-sqlite.log)
