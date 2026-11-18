"""An expired idle GMP slot reopens its learned SQLite cache."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import json
from pathlib import Path
import unittest

from pid_service.client import Client
from pid_service.protocol import is_terminal
from test_pid_service_acceptance import local_temp, native_engine
from test_pid_service_affinity import _await, bundle, traced_service
from test_pid_service_https import _TOKENS


class ServiceIdleTests(unittest.TestCase):
    def test_idle_slot_restarts_without_recooking_its_sqlite_cache(self):
        binary = native_engine()
        if binary is None:
            self.skipTest("build d0 or set D0_CPP_EXE")
        with local_temp("service-idle-") as scratch:
            folder = Path(scratch)
            options = ("--idle-seconds", "0.25", "--cache-dir", str(folder / "cache"),
                       "--checkpoint-every", "1000")
            with traced_service(folder, binary, slots=1, options=options) as url:
                client = Client(url, _TOKENS["alpha"])

                def run(tag, a):
                    ticket = client.submit(bundle(tag, a, 5))

                    def ready():
                        result = client.result(ticket["id"])
                        return result if is_terminal(result["state"]) else None

                    result = _await(ready, seconds=30)
                    self.assertEqual((result["state"], result["stdout"]), ("succeeded", f"0 {a + 5}\n"))
                    return json.loads((folder / (tag + ".json")).read_text(encoding="utf-8"))

                initial = run("initial", 3)
                self.assertGreater(initial["cooked"]["word_compiles"], 0)
                _await((folder / f'{initial["pid"]}.closed').exists)
                checkpoint, = (folder / "cache").glob("*.sqlite")
                self.assertGreater(checkpoint.stat().st_size, 0)
                reopened = run("reopened", 91)
                self.assertNotEqual(reopened["pid"], initial["pid"])
                self.assertEqual(reopened["cooked"]["word_compiles"], 0)
            self.assertTrue((folder / f'{reopened["pid"]}.closed').exists())


if __name__ == "__main__":
    unittest.main()
