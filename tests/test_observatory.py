"""End-to-end tests for Blind-A4 TIPL Observatory across PyO3 and ctypes backends."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from blind_a4.observatory import create_server, load_frontier_data


class ObservatoryServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.state = create_server(port=0, host="127.0.0.1")
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.state.close()
        cls.thread.join(timeout=3)

    def _get(self, path: str) -> tuple[int, str, bytes]:
        try:
            with urlopen(self.base + path, timeout=15) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except HTTPError as err:
            return err.code, err.headers.get("Content-Type", ""), err.read()

    def _post_json(self, path: str, body: dict) -> tuple[int, dict]:
        req = Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_loopback_enforcement(self) -> None:
        with self.assertRaises(ValueError):
            create_server(port=0, host="0.0.0.0")
        with self.assertRaises(ValueError):
            create_server(port=0, host="192.168.1.5")

    def test_html_serving_and_safety(self) -> None:
        status, ctype, raw = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        html = raw.decode("utf-8")
        self.assertIn("Blind-A4 TIPL Observatory", html)
        self.assertNotIn("innerHTML", html)
        self.assertNotIn("outerHTML", html)
        self.assertNotIn("cdn.", html.lower())
        self.assertLess(len(html.splitlines()), 900)

    def test_health_and_not_found(self) -> None:
        status, _, raw = self._get("/api/health")
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertIn(data["backend"], ("pyo3", "ctypes"))
        st404, _, _ = self._get("/api/does-not-exist")
        self.assertEqual(st404, 404)

    def test_microscope_l0_d0_full_and_errors(self) -> None:
        # L0 Farkas 50/50 cone specimen (PID 8)
        st, d = self._post_json(
            "/api/microscope",
            {"pid": 8, "mode": "l0", "steps": 1000, "initial": [10, 4, 0], "stop_variable": 0},
        )
        self.assertEqual(st, 200)
        self.assertTrue(d["ok"])
        self.assertEqual(d["cone_densities"]["never_stop_density"], {"num": "1", "den": "2"})
        self.assertEqual(d["evaluation"]["first_zero"]["kind"], "never")
        self.assertGreaterEqual(len(d["graph"]["nodes"]), 3)
        self.assertGreaterEqual(len(d["graph"]["edges"]), 1)

        # D0 Fibonacci machine (PID 299189)
        st2, d2 = self._post_json(
            "/api/microscope",
            {"pid": 299189, "mode": "d0", "steps": 10, "initial": [1, 1, 0], "stop_variable": 1},
        )
        self.assertEqual(st2, 200)
        self.assertEqual(d2["evaluation"]["values"][1]["text"], "89")

        # Full hierarchical CALL machine (PID 4293983619) + graceful BudgetError
        st3, d3 = self._post_json("/api/microscope", {"pid": 4293983619, "mode": "full", "steps": 10})
        self.assertEqual(st3, 200)
        self.assertGreaterEqual(d3["depth"], 1)
        st4, d4 = self._post_json("/api/microscope", {"pid": 4293983619, "mode": "full", "steps": 10**9})
        self.assertEqual(st4, 200)
        self.assertTrue(d4["evaluation"]["budget_exceeded"])

        # L0 Polynomial(2) atom (PID 18969): normalized GrowthLaw string (never raw dict!)
        st_p, d_p = self._post_json("/api/microscope", {"pid": 18969, "mode": "l0", "steps": 5})
        self.assertEqual(st_p, 200)
        self.assertEqual(d_p["dominant_growth"], "Polynomial(2)")
        self.assertEqual(d_p["growth_laws"], ["Polynomial(2)"])
        self.assertEqual(d_p["graph"]["sccs"][0]["growth_law"], "Polynomial(2)")

        # Bad input returns 400
        st_bad, d_bad = self._post_json("/api/microscope", {"pid": 0, "mode": "l0"})
        self.assertEqual(st_bad, 400)
        self.assertFalse(d_bad["ok"])

    def test_prove_never_lean4_and_negative_control(self) -> None:
        st, d = self._post_json(
            "/api/prove",
            {"pid": 8, "mode": "l0", "initial": [10, 4, 0], "stop_variable": 0, "lean4": True},
        )
        self.assertEqual(st, 200)
        self.assertTrue(d["proven"])
        self.assertIn("namespace BlindA4Cert", d["lean4"])
        self.assertIn("FarkasDual", d["certificate"]["axiom"])

        st_neg, d_neg = self._post_json(
            "/api/prove",
            {"pid": 8, "mode": "l0", "initial": [2, 10, 0], "stop_variable": 0, "lean4": True},
        )
        self.assertEqual(st_neg, 200)
        self.assertFalse(d_neg["proven"])

        # Hierarchical machine gracefully reports proven=False
        st_h, d_h = self._post_json(
            "/api/prove",
            {"pid": 4293983619, "mode": "full", "initial": [1] * 11, "stop_variable": 0, "lean4": True},
        )
        self.assertEqual(st_h, 200)
        self.assertFalse(d_h["proven"])

    def test_lab_synthesize_and_active_probe(self) -> None:
        st, d = self._post_json("/api/lab/synthesize", {"sequence": [1, 1, 2, 3, 5, 8, 13], "predict_count": 4})
        self.assertEqual(st, 200)
        self.assertTrue(d["synthesized"])
        self.assertEqual(d["predicted_next"], ["21", "34", "55", "89"])
        self.assertEqual(d["program"]["pid"], "299189")

        st2, d2 = self._post_json("/api/lab/synthesize", {"sequence": [0, 1, 4, 9, 16, 25], "predict_count": 2})
        self.assertEqual(st2, 200)
        self.assertTrue(d2["synthesized"])
        self.assertEqual(d2["predicted_next"], ["36", "49"])

        st3, d3 = self._post_json(
            "/api/lab/probe",
            {"observations": [{"input": [2, 1], "output": [0, 3]}], "steps": 1, "atlas_count": 200},
        )
        self.assertEqual(st3, 200)
        self.assertTrue(d3["ok"])
        self.assertIn(d3["engine"], ("ActiveScientist", "SequenceAtlas"))
        self.assertGreaterEqual(len(d3["hypotheses"]), 1)
        if d3["matching_clusters"] >= 2:
            self.assertIsNotNone(d3["distinguishing_query"])
            self.assertGreaterEqual(len(d3["distinguishing_query"]["predictions"]), 2)

    def test_simd_sweep_and_frontier_endpoint(self) -> None:
        st, d = self._post_json("/api/simd-sweep", {"start": 1, "count": 5000, "collect_frontier": True})
        self.assertEqual(st, 200)
        self.assertEqual(d["summary"]["count"], 5000)
        self.assertIn("4693", d["summary"]["frontier_pids"])
        self.assertGreater(len(d["summary"]["class_counts"]), 0)

        st_f, _, raw_f = self._get("/api/frontier")
        self.assertEqual(st_f, 200)
        self.assertTrue(json.loads(raw_f.decode("utf-8"))["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "frontier.json"
            fp.write_text(json.dumps({"atoms": [{"pid": 7, "width": 2}]}), encoding="utf-8")
            loaded = load_frontier_data(fp)
            self.assertTrue(loaded["available"])
            self.assertEqual(loaded["data"]["atoms"][0]["pid"], 7)


if __name__ == "__main__":
    unittest.main()
