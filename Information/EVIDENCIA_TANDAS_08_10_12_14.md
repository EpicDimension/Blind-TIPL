# Registros de las tandas T08, T10, T12 y T14

Los cuatro informes citan 24 ejecuciones del 20 de noviembre de 2026 en el worktree de la sesión `mantenimiento-consolas`. Cada entrada conserva los argumentos de la orden, el resultado, el código de salida y la huella SHA-256 del archivo de salida completo, calculada sobre sus bytes originales. La base Git y la huella del diff rastreado identifican el estado registrado por el capturador antes de integrar las tandas. Un diff vacío indica que los archivos rastreados coincidían con la base.

En una copia local de aquella sesión, cada nombre corresponde a `mantenimiento-consolas/build/evidence/<nombre>.log` y su registro a `<nombre>.json`. Los comandos que usan sondas o binarios bajo `build/evidence` o `build/t10-linux` describen aquella ejecución. Para comprobar el comportamiento en un clon nuevo, cada informe incluye un comando que usa fuentes del repositorio.

## t08-python-base

La selección dejó escapar KeyboardInterrupt, la evaluación emitió la fila 0 7 y su métrica tras detectar la interrupción, y Ctrl+C dejó intacto el borrador. La sonda devolvía 0 al observar la conducta de la base.

Base Git `4ce4d738502904ecf81e4c50d7be6b247f24ab98`. Diff rastreado `13b1243913090e8d4314a97f7af30d9c5c1ca57dfbac7b3a34eecc81be99e133`. Salida `0`. SHA-256 del log `a90d35ef95145e818e97fea0ec1d5710e34eb6ac4cdf0888b44d46c95453beca`.

```text
python -B build/evidence/t08_console_probe.py
```

## t08-deuda-base

Un método, dos fallos de subprueba. Al interrumpir INSERT faltó la fila esperada (7,). Tras COMMIT falló la comprobación de la marca de guardado.

Base Git `4b5296f71645e2e77cf1152b6d0b5316fa9b76d7`. Diff rastreado `9a8676325c4881715e3080bac76815ef3ce363907023df9ab769dba9d7d6a110`. Salida `1`. SHA-256 del log `427662bc6936f814267d9d927ab2f317476b59e3efc55cd243884e06c0384630`.

```text
python -B -m unittest -v UTests.test_repl.PythonReplTests.test_ctrl_c_keeps_the_accepted_recovery_rows_with_their_disk_debt
```

## t08-deuda-final

Cinco métodos aprobados. La regresión de deuda de recuperación ejercitó las dos fases de la transacción.

Base Git `4b5296f71645e2e77cf1152b6d0b5316fa9b76d7`. Diff rastreado `fcecbc5fc7621ed6ea2e25e01b14275c26ef46279981e905c9f40c7196691fb5`. Salida `0`. SHA-256 del log `64e7a501a72a4feca98a1b8fbfe67b12d6816e31c826a0078e6bc893c2b1bec8`.

```text
python -B -m unittest -v UTests.test_repl.PythonReplTests.test_ctrl_c_keeps_the_accepted_recovery_rows_with_their_disk_debt UTests.test_repl.PythonReplTests.test_ctrl_c_at_selection_and_evaluation_returns_to_the_right_prompt UTests.test_repl.PythonReplTests.test_ctrl_c_character_cancels_the_terminal_draft UTests.test_repl.PythonReplTests.test_worker_watch_observes_an_interrupt_received_during_setup UTests.test_repl.PythonReplTests.test_interrupted_sweep_keeps_its_confirmed_row_and_one_metric
```

## t08-win-terminal-final

La sonda compilada con MSVC devolvió plain=-1, ext=-1, ext_alt=-1, after_ctrl_c=b y eof_has_value=0.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `919315d72752d7b6d97326677ee19e808d97520375b10cdff312656a46fe0bb3`. Salida `0`. SHA-256 del log `e1c85a8231729bf2822c3e899d55b6846e2cdf94b653f11ae2deac94802c1f12`.

```text
pwsh -NoProfile -File build/evidence/t08-win-terminal.ps1 -Output t08-win-terminal-final.exe
```

## t08-worker-regressions-final

26 métodos contabilizados en Windows, 22 aprobados y cuatro omitidos.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `919315d72752d7b6d97326677ee19e808d97520375b10cdff312656a46fe0bb3`. Salida `0`. SHA-256 del log `0e8edd01173111fda3dd87263495ae957694d400b0f7ca863b7031140bb6b4b1`.

```text
python -B -m unittest -v UTests.test_worker_memory_policy UTests.test_python_worker_deadline UTests.test_worker_lifecycle
```

## t08-linux-workers-final

En Alpine pasaron los 11 métodos de política de memoria y plazos IPC. El control adicional rechazó el límite inválido antes de iniciar al hijo. El invitado devolvió 0.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `65e3216ec2811c90c72cf56e33d507484d6048242152f584836d55624b613091`. Salida `0`. SHA-256 del log `c27ad06e3a580aa8e6ff51b2b69fbfcc9e0abbe5086477b4e85c2813d7d04446`.

```text
python -B build/t10-linux/t01-t02-run.py t08workers
```

## t08-web-ux-base-real

Chromium 158.0.8127.36 con el Wasm real. Al salir del PID desconectado se observaron init, select y leave. NotAllowedError impidió inicializar OPFS. La reapertura ordinaria funcionó.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado `d4efc0a8b12f47d1a25f2e9d5bda1f85aec707dc475ad368f4e3079553f5dd7b`. Salida `0`. SHA-256 del log `d7b18ef31bd8f4f78f3d93860e7aaaafaa8306a8b808985ff935f91c3dd37eab`.

```text
node build/evidence/t08-web-ux.cjs build/evidence/t08-console-base.html --baseline
```

## t08-web-ux-candidate-real

Chromium 158.0.8127.36 con el Wasm real. Al salir del PID desconectado hubo cero órdenes al worker. Tras NotAllowedError se evaluó en RAM y la reapertura ordinaria en SQLite pasó.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `65e3216ec2811c90c72cf56e33d507484d6048242152f584836d55624b613091`. Salida `0`. SHA-256 del log `2c4c3b0523c2250e6a3e832742f0cc6712235285a5599da740d6f583bb2c3194`.

```text
node build/evidence/t08-web-ux.cjs build/evidence/t08-console-candidate.html
```

## t08-web-smoke-native-verified

Pasaron los nueve casos de Chromium con el Wasm recompilado. La corrida adicional con la interfaz corregida sobre el Wasm base (`t08-web-smoke-js-sobre-base.log`) produjo los mismos 305 bytes y la misma huella, con salida 0. Incluyen reapertura y borrado de OPFS, desconexión, permisos, cuota, recuperación con journal pendiente y errores de E/S.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `c574a270357f4a64f59050058e043da49bf0da540acdbe6ef74ae97fed9508ea`. Salida `0`. SHA-256 del log `2b225e8167610868b95101bae8de12878a6e7215bc25338207db7a4c2af32757`.

```text
node UTests/test_console_web_smoke.cjs build/evidence/t08-native-verified/console.html
```

## t10-make-base

En la base, el objeto siguió intacto al modificar CFLAGS y la compilación sin SQLite heredó D0_DEFINES. El invitado devolvió 0 al comprobar la presencia de los dos defectos.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado vacío. Salida `0`. SHA-256 del log `7e4a318852af59faaef8e14b56be7332e1241137353ca644faa3721931aec63f`.

```text
python -B build/t10-linux/t01-t02-run.py baseline
```

## t10-make-final

El objeto cambió al modificar CFLAGS y la variante sin SQLite dejó de heredar D0_DEFINES. El invitado comprobó el enlace, las dependencias y el directorio por perfil, y devolvió 0.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado `7ab3f5502431130835a1b3051b76375530e0b5771e26668175dddbcf7c83fa29`. Salida `0`. SHA-256 del log `c1f9ea914ab545cc0ec79d20bc3446e00633423620a5b6628c28b8fd445d93a5`.

```text
python -B build/t10-linux/t01-t02-run.py final
```

## t10-census-smoke

Resultado PASS para 64 PID. La primera fase procesó 64 y el clasificador completó cuatro casos.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado `7ab3f5502431130835a1b3051b76375530e0b5771e26668175dddbcf7c83fa29`. Salida `0`. SHA-256 del log `27207191955a0d85b85f769e7abe9f5a1d9609b507e437f585248fed6961246e`.

```text
python -B run_census_l0_u64.py --output build/evidence/t10-census-run --count 64
```

## t10-small-power-fix

MSVC compiló y enlazó el ejecutable de medición de pequeñas potencias. Este registro corresponde al build corregido.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado `7ab3f5502431130835a1b3051b76375530e0b5771e26668175dddbcf7c83fa29`. Salida `0`. SHA-256 del log `007a82dee9ac9afaeae6276db3b4d1d6c5475ef85e5c3fb9206858765758b8e2`.

```text
pwsh -NoProfile -File build_small_power_benchmark.ps1
```

## t10-discovery-base

El método pasó, pero quedaron cargados 181 módulos con nombre test_ en el proceso. Se ejecutó el descubrimiento real.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado vacío. Salida `0`. SHA-256 del log `04200a32bf8ca977389108309255c1e115eb57653417960b51a10326c76a07df`.

Se ejecutó `python -B -c` con el siguiente argumento.

```python
import sys, unittest
from unittest.mock import patch
import check_suite
import test_native_test_paths
original=check_suite.unittest.defaultTestLoader.loadTestsFromNames
def observed(names,*args,**kw):
    names=tuple(names)
    print('modules handed to the real loader',len(names))
    return original(names,*args,**kw)
with patch.object(check_suite.unittest.defaultTestLoader,'loadTestsFromNames',side_effect=observed):
    r=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromName(
        'test_native_test_paths.NativePathTests.test_suite_creates_local_build_when_using_external_drivers'))
    print('test_passed=',r.wasSuccessful(),'modules_now_loaded=',sum(x.startswith('test_') for x in sys.modules))
```

## t10-docs-dirigidas

229 pruebas aprobadas.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado `b790f021d4accd7450238105bd5687224415515ace7483534bb10a2ec9420bbb`. Salida `0`. SHA-256 del log `45a0758a8e64852579b4d981fe51942a26b073b7abe7568bad91431ec2f59bde`.

```text
python -B -m unittest -q UTests.test_native_test_paths UTests.test_c UTests.test_compiler UTests.test_finite_d0 UTests.test_finite_d0_sqlite UTests.test_nonrenewable UTests.test_nonrenewable_sqlite UTests.test_l0_components UTests.test_d0_guarded UTests.test_d0_guarded_sqlite
```

## t10-t14-base

1.758 métodos contabilizados, 1.735 aprobados y 23 omitidos. Pasaron diez autoensayos nativos en Windows con SQLite corregida.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado vacío. Salida `0`. SHA-256 del log `919ea5104eaf6a7b71f474f84874a97e1f4335851276a9f253fd1834578484cf`.

```text
pwsh -NoProfile -File check.ps1 -SqliteProfile corrected -NativeJobs 2 -Timings
```

## t12-regression-base

Un método, dos fallos de subprueba al reabrir con carga completa y selectiva. Se recuperaron cuatro operadores cuando el valor esperado era cero.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `3b673188c7c3c0a9efa78c3421edd408777724feb94a08d0fd9293d3b402dd21`. Salida `1`. SHA-256 del log `1d755a2b19ebe5d4af67d3c55dfef0cdb0858d1654571e75983431bb8251d82d`.

```text
python -B -m unittest UTests.test_resource_cpp_routes.NativeResourceRoutes.test_wide_short_resource_edges_stay_sparse_and_reopen_across_engines
```

## t12-restore-paired-runtime

Dos ejecutables, 41 repeticiones por ruta, mismas bases de entrada y STOP en los pasos 4 y 259. En la base GMP de 133 variables los bytes retenidos pasaron de 1.517.748 a 350.356. Las ocho parejas de medianas están en el informe T12.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `3b673188c7c3c0a9efa78c3421edd408777724feb94a08d0fd9293d3b402dd21`. Salida `0`. SHA-256 del log `577c4fe73670e614d690819bd2de317d2d5f9f2de6573cf46030912d723d5917`.

```text
python -B build/evidence/t12_restore.py --engine build/evidence/t12-t07-bin/d0.exe --against build/evidence/t12-candidate-bin/d0.exe --repetitions 41
```

## t12-directed

67 pruebas de recursos aprobadas.

Base Git `39fb52209f370c7ec677983ffee16c8ec3dbbedb`. Diff rastreado `c574a270357f4a64f59050058e043da49bf0da540acdbe6ef74ae97fed9508ea`. Salida `0`. SHA-256 del log `301aa5908c09cedbb253b93ed45e015079baf2d037097f0f3bfc0b554f6b534e`.

```text
python -B -m unittest discover -s UTests -p 'test_resource*.py'
```

## t12-sqlite-reductions

56 pruebas de SQLite y reducciones aprobadas.

Base Git `4b5296f71645e2e77cf1152b6d0b5316fa9b76d7`. Diff rastreado `30d659db040842e2c12ce83bb6fcb70e0b82aa791e96ac40df32636fd15c2371`. Salida `0`. SHA-256 del log `7f3fc1da349da743d0a62192aa46f077e816ba3769dd13f5b63af2a54fcc177f`.

```text
python -B -m unittest UTests.test_d0_sqlite UTests.test_reductions
```

## t12-checkpoint-profile-t07

21 muestras por combinación de modo de journal y carga con synchronous=FULL. En la fase evaluate, las medianas de COMMIT fueron 6,4771 y 6,5600 ms en DELETE, y 1,8454 y 1,9417 ms en WAL para las cargas incremental y de recursos, respectivamente.

Base Git `4b5296f71645e2e77cf1152b6d0b5316fa9b76d7`. Diff rastreado `9a8676325c4881715e3080bac76815ef3ce363907023df9ab769dba9d7d6a110`. Salida `0`. SHA-256 del log `5bd365da330818e9535ba72bc6c3918a4b293f87d6aa2089265bdcfa36d370c4`.

```text
python -B build/evidence/t12_checkpoint_profile.py --driver build/evidence/t12-profile-bin/checkpoint.exe --repetitions 21
```

## t14-prototype

Cuatro procesos, 92,1156 s. Un proceso, 282,2360 s. Cada ejecución contabilizó 1.758 métodos. El entorno registró OPENBLAS_NUM_THREADS=1.

Base Git `d4bfa4e8ecbd6166bb43b9ed6cc75e098ef7122a`. Diff rastreado `b790f021d4accd7450238105bd5687224415515ace7483534bb10a2ec9420bbb`. Salida `0`. SHA-256 del log `7a4471c667dd82fc216e19379bd80012a6553494f2469c26beb8cf28d1e445b3`.

```text
python -B build/evidence/t14_prototype.py 4 1
```

## t14-matching-methods

Coincidieron los 1.758 identificadores de los dos prototipos y del runner definitivo. Los dos prototipos omitieron los mismos 23 métodos por los mismos motivos.

Base Git `4ce4d738502904ecf81e4c50d7be6b247f24ab98`. Diff rastreado `f8f086838517ffd5147e74d01d666bdaf7e04c9db4956b04b9abce8bc23b4def`. Salida `0`. SHA-256 del log `b0f1ab6e371a6f98cefef28a6025d3a1ec6c2755eee816425a1f58642552d6ce`.

Se ejecutó `python -B -c` con el siguiente argumento.

```python
from collections import Counter
from pathlib import Path
import re,json
e=Path('build/evidence')
rows=[json.loads(x) for x in (e/'t14-prototype.log').read_text().splitlines() if x.strip()]
assert [x['jobs'] for x in rows]==[4,1]
assert all(x['passed'] and x['count']==1758 for x in rows)
assert rows[0]['skips']==rows[1]['skips']
def method_ids(paths):
    pattern=re.compile(r'^(test_\S+ \(.*?\)) \.\.\.',re.M)
    return Counter(name for path in paths for name in pattern.findall(path.read_text(encoding='utf-8',errors='replace')))
serial=method_ids([e/'t14-prototype/2-1-0.log'])
parallel=method_ids(list((e/'t14-prototype').glob('1-4-*.log')))
actual=method_ids([e/'t14-runner-4.log'])
assert serial==parallel==actual
assert sum(serial.values())==1758,sum(serial.values())
text=(e/'t14-runner-4.log').read_text(encoding='utf-8',errors='replace')
assert 'Python tests across 4 shards: 1758, skipped=23' in text
print('All 1758 method names matched; 23 prototype skips with identical reasons; full runner exit 0.')
print(f"{rows[1]['seconds']:.3f} s sequential, {rows[0]['seconds']:.3f} s four processes.")
```

## t14-runner-4

Cuatro procesos contabilizaron 1.758 métodos, 1.735 aprobados y 23 omitidos. El tiempo de la fase unittest fue 80,944312 s y pasaron los diez autoensayos nativos.

Base Git `4ce4d738502904ecf81e4c50d7be6b247f24ab98`. Diff rastreado `13b1243913090e8d4314a97f7af30d9c5c1ca57dfbac7b3a34eecc81be99e133`. Salida `0`. SHA-256 del log `638e245d3d0d5d406e41889ed24d4f2b8f2ac2614ef0a5b95918e5281d75d6a2`.

```text
pwsh -NoProfile -File check.ps1 -SqliteProfile corrected -NativeJobs 2 -Jobs 4 -Timings
```
