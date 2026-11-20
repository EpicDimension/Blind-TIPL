# T39 MariaDB real

20 de noviembre de 2026 · Base `1287103`

InnoDB 11.4.13 devolvió 1213 durante el INSERT de `submit` en la base de partida. La transacción quedó abortada. Se añadió un único reintento si el cuerpo recibe 1213 y el rollback responde antes de intentar COMMIT. El reintento abre otra conexión y vuelve a comprobar cuota e idempotencia. El segundo fallo, 1205, 2013, un rollback fallido y un resultado incierto de COMMIT se propagan. [Sonda base](../build/evidence/t39/base_deadlock.log)

Pasaron las 11 pruebas del adaptador y nueve integraciones sin omisiones en Alpine con Connector/Python 1.1.15, por socket Unix en 15,394 s y por TCP en 13,086 s. Tras caducar el primer intento, solo el reemplazo pudo publicar. Otra conexión leyó un trabajo, un resultado y un índice con `innodb_flush_log_at_trx_commit=1`. El directorio de datos de la VM residía en RAM. [Socket](../build/evidence/t39/candidate1.json) · [TCP](../build/evidence/t39/candidate_tcp.json)

Tras confirmar la cancelación, el hijo se recogió en 0,68–0,78 s y el mismo puesto pudo recibir otro trabajo en 1,04–1,17 s. El saludo retenido y el heartbeat SQL bloqueado agotaron sus plazos configurados de un segundo en 1,01–1,04 s. Se conservaron los plazos predeterminados. El ensayo pasó un `write_timeout` explícito y dejó pendiente inducir su vencimiento.

Para CI se usa `mariadb:11.4.13-noble`, una base exclusiva del job y Connector/Python 1.1.15. Comando de aceptación `python -B -m unittest -v UTests.test_pid_service_mariadb` con `PID_TEST_MARIADB_JSON` configurado. La prueba del candidato integrado emplea `python -B build/evidence/t39/run_vm.py --tcp --revision SHA t40_mariadb`. La ejecución local de T39 ocupó unos siete minutos desde el primer ensayo.
