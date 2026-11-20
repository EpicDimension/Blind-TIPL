# T37 Ejecutor de pruebas

20 de noviembre de 2026 · Base `1287103`

La base permitía leer la entrada del invocador dentro de un proceso de pruebas. Una caída rápida quedaba detrás del proceso más lento y una caída posterior a un informe válido se anunciaba como informe ausente. El runner ahora aísla la entrada, recoge procesos al terminar y distingue informe ausente, inválido y completo con código de salida anómalo. La puerta de arranque espera a que el padre posea el grupo o el Job Object. Al cancelar, se termina el árbol antes de retirar sus archivos. Se conserva el reparto por módulos. [Controles de base](../build/evidence/t37-runner-base.log) · [Regresiones en Windows desde el entorno virtual](../build/evidence/t37-runner-venv.log)

La política de omisiones y los plazos de pruebas nativas reconocen la misma activación, `PID_TEST_SANITIZED=1`. Un valor de cero mantiene las pruebas de límite de memoria de Windows y los plazos ordinarios. No se añadió un plazo global por proceso de pruebas.

La suite integrada de Windows detectó una omisión adicional por el nuevo control Linux de T32. El runner ahora reconoce el método y su motivo exactos únicamente fuera de Linux. La comparación del registro completo pasó de una omisión inesperada a cero. [Control](../build/evidence/t40-windows-skips-control.log) · [Comprobación](../build/evidence/t40-windows-skips-final.log)

Las dos ejecuciones del perfil corregido de Windows cubrieron los mismos 1.816 métodos e idénticos motivos para las 22 omisiones. Aprobaron las cuatro aceptaciones MCP y los diez autoensayos nativos. Con una hebra OpenBLAS, las fases Python tardaron 299,09 s y 94,31 s con uno y cuatro procesos. Son tiempos de esta sesión con otras comprobaciones en paralelo. [Inventario cotejado](../build/evidence/t37-comparison.log)

La sonda OpenBLAS alternó tres rondas, con cuatro procesos por configuración y 24 pruebas del motor por proceso. Sin variable explícita, NumPy abrió la biblioteca con 16 hebras configuradas. Con las variables explícitas se observaron 1 y 2. Las medianas del grupo fueron 1,71 s, 1,61 s y 1,10 s respectivamente. La dispersión entre rondas fue mayor que el posible ahorro y se preservó la configuración del operador. El job GCC de CI declara una hebra como parte de su perfil. [Sonda](../build/evidence/t37-blas.log)
