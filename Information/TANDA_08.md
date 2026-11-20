# T08 Interrupciones y consolas

20 de noviembre de 2026 · En el worktree de la sesión, T03 y T06 eran `a7e992f` y `1e0c4e1`. En el historial integrado corresponden a `4c4bcfe` y `69df21a`. T08 quedó en `e6d611e` y `3985064`.

- En la consola Python gestionada, Ctrl+C durante la selección vuelve al prompt raíz y durante la evaluación vuelve al PID activo. El borrador del teclado se descarta. El barrido conserva las filas confirmadas y emite una sola métrica aunque el tiempo informado sea cero. El vigilante despierta la lectura de la respuesta si el hijo sigue bloqueado. En POSIX también protege la adopción de una respuesta completa en el supervisor. Se reprodujo una marca de guardado sin imagen de recuperación al interrumpir un INSERT y al volver de COMMIT. Pasaron las cinco regresiones dirigidas, incluidas ambas fases de la transacción. [Reproducción](EVIDENCIA_TANDAS_08_10_12_14.md#t08-python-base) · [Reproducción del fallo de recuperación](EVIDENCIA_TANDAS_08_10_12_14.md#t08-deuda-base) · [Regresiones](EVIDENCIA_TANDAS_08_10_12_14.md#t08-deuda-final)
- La consola nativa de Windows traduce EOF también al leer una tecla extendida. El IPC conserva la interrupción original si vence a la vez el plazo. La configuración inválida del límite de memoria se rechaza antes de iniciar el hijo en POSIX y se conserva el código de error de Windows al configurar sus límites. En Windows se contabilizaron 26 comprobaciones dirigidas, de las que pasaron 22 y se omitieron cuatro. Pasaron también la sonda MSVC de teclas y las 11 comprobaciones de política de memoria y plazos IPC en Alpine. [Teclado Windows](EVIDENCIA_TANDAS_08_10_12_14.md#t08-win-terminal-final) · [IPC y política en Windows](EVIDENCIA_TANDAS_08_10_12_14.md#t08-worker-regressions-final) · [Política en Alpine](EVIDENCIA_TANDAS_08_10_12_14.md#t08-linux-workers-final)
- La consola Wasm vuelve al prompt raíz si el usuario sale de un PID cuyo worker se desconectó. Al abrir OPFS, los errores de permisos activan el modo RAM, los errores de E/S conservan el diagnóstico y un fallo durante la apertura libera los recursos ya adquiridos. En Chromium 158 pasaron los nueve casos con la interfaz corregida sobre el Wasm base y sobre el compilado con las dependencias integradas. Las dos ejecuciones produjeron las mismas nueve líneas de salida. También se comprobó la reapertura en un contexto con OPFS disponible. [Reproducción en Chromium](EVIDENCIA_TANDAS_08_10_12_14.md#t08-web-ux-base-real) · [Corrección y persistencia](EVIDENCIA_TANDAS_08_10_12_14.md#t08-web-ux-candidate-real) · [Suite web](EVIDENCIA_TANDAS_08_10_12_14.md#t08-web-smoke-native-verified)

El diagnóstico y la validación se solaparon con T10, T14 y T12. El trabajo posterior a la incorporación de T03 y T06 ocupó unos catorce minutos de reloj. La preparación inicial de Wasm duró unos ocho minutos en paralelo con el resto del trabajo.

## Comprobación desde el repositorio

Esta selección de pruebas ejercita las dos fases de guardado interrumpido y la recuperación del prompt. Se ejecuta desde la raíz con las dependencias Python del proyecto. [Casos de consola](../UTests/test_repl.py)

```text
python -B -m unittest -v UTests.test_repl.PythonReplTests.test_ctrl_c_keeps_the_accepted_recovery_rows_with_their_disk_debt UTests.test_repl.PythonReplTests.test_ctrl_c_at_selection_and_evaluation_returns_to_the_right_prompt
```

Para repetir los nueve escenarios del navegador, compilar la consola y ejecutar el test con Playwright y Chromium instalados. El trabajo Web de CI contiene la preparación del entorno. [Prueba de Chromium](../UTests/test_console_web_smoke.cjs) · [Configuración Web](../.github/workflows/validate.yml)

```text
python -B build_console.py
node UTests/test_console_web_smoke.cjs build/console.html
```
