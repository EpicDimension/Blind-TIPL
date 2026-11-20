# T14 Tiempo de validación

20 de noviembre de 2026 · La prueba partió de `d4bfa4e` con los cambios de T10. En el historial integrado, T10 es `09b52a7` y T14 es `e4f961b`.

El prototipo comparó los mismos 1.758 métodos en Windows con SQLite 3.54.1 y una hebra de OpenBLAS. Cuatro procesos tardaron 92,1 s y uno tardó 282,2 s, una mejora de 3,06 veces en esa pareja. Coincidieron los 1.758 identificadores, las 23 omisiones y sus motivos. La medición se hizo en esta máquina durante la sesión de mantenimiento. [Cronometraje](EVIDENCIA_TANDAS_08_10_12_14.md#t14-prototype) · [Comparación de métodos](EVIDENCIA_TANDAS_08_10_12_14.md#t14-matching-methods)

El runner definitivo acepta --jobs 4, o -Jobs 4 desde check.ps1. Cada proceso recibe módulos completos. Los autoensayos nativos y la comprobación de SQLite se ejecutan una vez. El runner reúne las omisiones y los resultados MCP antes de decidir el código de salida. Con cuatro procesos pasaron 1.735 métodos y los diez autoensayos nativos, con las mismas 23 omisiones. La fase Python duró 80,9 s en esa ejecución. El modo predeterminado conserva un solo proceso. [Validación del runner](EVIDENCIA_TANDAS_08_10_12_14.md#t14-runner-4)

Los reinicios del harness de jerarquía se mantienen. Las pruebas mezclan arranques en frío, flags y límites de proceso distintos, y la medición de la suite da prioridad al reparto de módulos. La comparación y la implementación ocuparon unos nueve minutos de reloj, en parte solapados con T10.

## Comprobación desde el repositorio

En Windows, con los requisitos del perfil SQLite corregido instalados, se puede comparar la fase `Unittest (wall time)` con el mismo número de procesos nativos y una hebra OpenBLAS. Para comparar los métodos y sus omisiones se utiliza la lista que imprime cada ejecución. La cifra de 1.758 corresponde a la suite de aquella tanda. [Runner Python](../check_suite.py) · [Entrada PowerShell](../check.ps1)

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
pwsh -NoProfile -File check.ps1 -SqliteProfile corrected -NativeJobs 2 -Jobs 4 -Timings
pwsh -NoProfile -File check.ps1 -SqliteProfile corrected -NativeJobs 2 -Jobs 1 -Timings
```
