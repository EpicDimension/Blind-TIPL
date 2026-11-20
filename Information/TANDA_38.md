# T38 CI y evidencias reproducibles

20 de noviembre de 2026 · Base `1287103`

Se comprobaron los 24 enlaces históricos, nueve del informe v6 y quince de T01–T02. Sus destinos ahora tienen resúmenes y huellas rastreadas o una receta reproducible. Se corrigieron tres comandos de importación. Pasaron seis pruebas del censo, 67 de lectores y 61 de recuperación. En la última hubo cuatro omisiones de plataforma. También se comprobó el selector `PYTHON` en Linux. [Reproducción histórica](REPRODUCCION_V6_T01_02.md) · [Manifiesto histórico](evidencia_mantenimiento_v6_t01_t02.json)

El job nuevo de GCC sobre Ubuntu 24.04 verifica Make incremental y ejecuta la suite completa en cuatro procesos. El job de MariaDB exige un servidor InnoDB real y ejecuta la integración sobre TCP local. Ambos guardan manifiesto y salida con el SHA y el número de intento del workflow. El perfil de distribución, las matrices de validación existentes y la prueba web quedan sin cambios. [Workflow](../.github/workflows/validate.yml)

Se comprobó la estructura del workflow y la sintaxis de los pasos nuevos. El workflow queda listo para ejecutarse en GitHub. Las comprobaciones locales de GCC, MariaDB y Chromium se registran según su entorno y el commit ensayado.
