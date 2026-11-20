"""Exact bundle validation reuse within one disposable execution slot."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from compiler.backends import PythonEvaluator
from pid import instruction_budget
from pid_service import execution


_MOVE = "program $move(x,y) {0=[r] (x||r) (y||r)}\n"


class BundleParseCacheTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parents[1] / "build"
        build.mkdir(exist_ok=True)
        scratch = TemporaryDirectory(dir=build, prefix="bundle-parse-")
        self.addCleanup(scratch.cleanup)
        self.work = scratch.name
        self.evaluator = PythonEvaluator(max_bits=8, isolated=False)
        self.addCleanup(self.evaluator.close)
        self.cache = execution._BundleParseCache()

    def run_bundle(self, bundle):
        return execution.run_bundle(bundle, self.evaluator, work_dir=self.work, _parse_cache=self.cache)

    @staticmethod
    def bundle(source="7\n", **files):
        return {"entry": "main.xd", "files": {"main.xd": source, **files}, "optimize": True}

    def test_identical_imports_reuse_validation_and_reset_global_scopes(self):
        bundle = {"entry": "project/main.xd", "optimize": True, "files": {
            "project/main.xd": '\ufeff7\nimport "lib/ops.xd"\n$x=3\n$move($x,4)\n',
            "project/lib/ops.xd": "$x=9\n" + _MOVE + "$x\n",
        }}
        with patch.object(execution, "_validate", wraps=execution._validate) as validate:
            for _ in range(2):
                self.assertEqual(self.run_bundle(bundle), {"stdout": "7\n9\n7\n", "stderr": "", "returncode": 0})
            self.assertEqual(validate.call_count, 1)

    def test_identity_includes_all_file_text_entry_and_optimization(self):
        first = self.bundle("7\n", **{"other.xd": "9\n"})
        changed_source = deepcopy(first)
        changed_source["files"]["main.xd"] = "8\n"
        changed_unused = deepcopy(changed_source)
        changed_unused["files"]["other.xd"] = "10\n"
        changed_entry = {**changed_unused, "entry": "other.xd"}
        changed_optimize = {**changed_entry, "optimize": False}
        with patch.object(execution, "_validate", wraps=execution._validate) as validate:
            for bundle, expected in ((first, "7"), (changed_source, "8"), (changed_unused, "8"),
                                     (changed_entry, "10"), (changed_optimize, "10"), (first, "7")):
                self.assertEqual(self.run_bundle(bundle)["stdout"], expected + "\n")
            self.assertEqual(validate.call_count, 6)

    def test_equivalent_file_order_keeps_the_same_exact_identity(self):
        bundle = self.bundle("7\n", **{"other.xd": "9\n"})
        reordered = {**bundle, "files": dict(reversed(tuple(bundle["files"].items())))}
        with patch.object(execution, "_validate", wraps=execution._validate) as validate:
            self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
            self.assertEqual(self.run_bundle(reordered)["stdout"], "7\n")
            self.assertEqual(validate.call_count, 1)

    def test_changed_imported_source_is_revalidated(self):
        bundle = self.bundle('import "lib/value.xd"\n', **{"lib/value.xd": "7\n"})
        self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
        bundle["files"]["lib/value.xd"] = "9\n"
        self.assertEqual(self.run_bundle(bundle)["stdout"], "9\n")
        bundle["files"]["lib/value.xd"] = "bad syntax\n"
        failed = self.run_bundle(bundle)
        self.assertEqual((failed["stdout"], failed["reason"]), ("", "script"))
        self.assertIn(str(Path("lib") / "value.xd") + ":1:1", failed["stderr"])

    def test_failed_imports_never_publish_a_cached_validation(self):
        for files in ({}, {"missing.xd": 'import "main.xd"\n'}):
            bundle = self.bundle('7\nimport "missing.xd"\n', **files)
            with patch.object(execution, "_validate", wraps=execution._validate) as validate:
                first, second = self.run_bundle(bundle), self.run_bundle(bundle)
                self.assertEqual(first, second)
                self.assertEqual((first["stdout"], first["reason"]), ("", "script"))
                self.assertEqual(validate.call_count, 2)
                self.assertIsNone(self.cache.key)

    def test_runtime_failure_preserves_prefix_and_reanchors_source_paths(self):
        bundle = {"entry": "project/main.xd", "optimize": False, "files": {
            "project/main.xd": '7\nimport "lib/runtime.xd"\n9\n',
            "project/lib/runtime.xd": "20\n256\n21\n",
        }}
        names = []
        execute = execution._execute

        def capture(expressions, *args):
            names.append(tuple(expression.start.source_name for expression in expressions))
            return execute(expressions, *args)

        with (patch.object(execution, "_execute", side_effect=capture),
              patch.object(execution, "_validate", wraps=execution._validate) as validate):
            first, second = self.run_bundle(bundle), self.run_bundle(bundle)
        self.assertEqual(first, second)
        self.assertEqual((first["stdout"], first["reason"]), ("7\n20\n", "script"))
        self.assertIn("runtime.xd:2:1", first["stderr"])
        self.assertEqual(validate.call_count, 1)
        self.assertNotEqual(names[0], names[1])
        self.assertTrue(all(Path(name).is_absolute() for run in names for name in run))

    def test_active_codec_budget_still_validates_and_rejects_the_cached_bundle(self):
        bundle = self.bundle()
        self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
        with instruction_budget(0):
            failed = self.run_bundle(bundle)
        self.assertEqual(failed["reason"], "script")
        self.assertIn("instruction limit exceeded", failed["stderr"])
        self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")

    def test_changed_preparation_budget_revalidates_the_cached_bundle(self):
        bundle = self.bundle("1\n2\n3\n")
        self.assertEqual(self.run_bundle(bundle)["stdout"], "1\n2\n3\n")
        self.evaluator.max_instructions = 2
        with patch("compiler.script.DEFAULT_MAX_INSTRUCTIONS", 2):
            failed = self.run_bundle(bundle)
        self.assertEqual((failed["stdout"], failed["reason"]), ("", "script"))
        self.assertIn("main.xd:3:1", failed["stderr"])
        self.assertIn("expanded script statement limit", failed["stderr"])
        self.assertIsNone(self.cache.key)

    def test_retained_graph_budget_includes_source_and_does_not_cache_oversize(self):
        bundle = self.bundle()
        with (patch.object(execution, "_BUNDLE_PARSE_BYTES", 1),
              patch.object(execution, "_validate", wraps=execution._validate) as validate):
            self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
            self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
            self.assertEqual(validate.call_count, 2)
            self.assertIsNone(self.cache.key)
            self.assertIsNone(self.cache.expressions)
        self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
        self.assertIsNotNone(self.cache.key)
        large_source = self.bundle("#" + "padding" * 100 + "\n7\n")
        with patch.object(execution, "_BUNDLE_PARSE_BYTES", 600):
            self.assertEqual(self.run_bundle(large_source)["stdout"], "7\n")
            self.assertIsNone(self.cache.key)

    def test_staging_is_attempted_again_for_a_cached_bundle(self):
        bundle = self.bundle()
        self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")
        with patch.object(Path, "write_bytes", side_effect=OSError("staging unavailable")):
            failed = self.run_bundle(bundle)
        self.assertEqual(failed["reason"], "script")
        self.assertIn("staging unavailable", failed["stderr"])

    def test_allocation_failure_during_parse_does_not_publish_an_entry(self):
        bundle = self.bundle()
        with patch.object(execution, "_validate", side_effect=MemoryError()):
            self.assertEqual(self.run_bundle(bundle)["reason"], "oom")
            self.assertIsNone(self.cache.key)
        self.assertEqual(self.run_bundle(bundle)["stdout"], "7\n")


if __name__ == "__main__":
    unittest.main()
