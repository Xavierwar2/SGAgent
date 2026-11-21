import json
import ast
import os
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from utils.predictions import completed_instance_ids, upsert_prediction


def record(number, patch_text="diff --git a/a b/a\n"):
    return {"org": "org", "repo": "repo", "number": number, "fix_patch": patch_text}


class PredictionResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "predictions.jsonl"

    def write_rows(self, *rows):
        self.output.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_missing_output_has_no_completed_tasks(self):
        self.assertEqual(completed_instance_ids(self.output), set())

    def test_only_nonempty_patches_are_completed_and_ids_match_exactly(self):
        self.write_rows(record(1), record(10, ""), record(100, " \n"))
        self.assertEqual(completed_instance_ids(self.output), {"org__repo-1"})

    def test_append_preserves_existing_results(self):
        self.write_rows(record(1, "original"))
        upsert_prediction(self.output, record(2, "new"))
        rows=[json.loads(line) for line in self.output.read_text().splitlines()]
        self.assertEqual(rows, [record(1, "original"), record(2, "new")])

    def test_rerun_replaces_task_and_deduplicates_numeric_string_id(self):
        self.write_rows(record(1, "older"), record("1", "old"))
        upsert_prediction(self.output, record(1, "replacement"))
        rows=[json.loads(line) for line in self.output.read_text().splitlines()]
        self.assertEqual(rows, [record(1, "replacement")])

    def test_empty_retry_does_not_erase_existing_patch(self):
        self.write_rows(record(1, "keep"), record("1", ""))
        self.assertEqual(completed_instance_ids(self.output), {"org__repo-1"})
        before=self.output.read_bytes()
        upsert_prediction(self.output, record(1, ""))
        self.assertEqual(self.output.read_bytes(), before)

    def test_atomic_write_failure_preserves_original_and_cleans_temp_file(self):
        self.write_rows(record(1))
        before=self.output.read_bytes()
        with patch("utils.predictions.os.replace", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                upsert_prediction(self.output, record(2))
        self.assertEqual(self.output.read_bytes(), before)
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_corrupt_output_fails_without_overwriting(self):
        self.output.write_text(json.dumps(record(1)) + "\n{unfinished")
        before=self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, "line 2"):
            upsert_prediction(self.output, record(2))
        self.assertEqual(self.output.read_bytes(), before)

    def test_valid_last_line_without_newline_can_resume(self):
        self.output.write_text(json.dumps(record(1)))
        upsert_prediction(self.output, record(2))
        self.assertEqual(len(self.output.read_text().splitlines()), 2)

    def run_batch(self, force=False, all_completed=False):
        import run_batch

        self.write_rows(record(1), record(2) if all_completed else record(2, ""))
        rows = [{"org": "org", "repo": "repo", "number": n} for n in (1, 2)]
        cfg = types.SimpleNamespace(DATASET_PATH="tasks.jsonl", TEST_CASES_PATH="",
            OUTPUT_JSONL=str(self.output), RERUN_EXISTING=force, ROUND="test",
            TEST_BED="missing-repos", REPO_PATH="")
        before = self.output.read_bytes()
        with patch.dict(os.environ, {}, clear=True), patch.object(run_batch, "settings", cfg), \
                patch.object(run_batch, "load_instances", return_value=rows), \
                patch.object(run_batch, "resolve_repo_path", return_value=Path(self.temp.name)/"repo") as resolve, \
                patch.object(run_batch.subprocess, "run", return_value=types.SimpleNamespace(returncode=0)) as worker:
            run_batch.main()
        self.assertEqual(self.output.read_bytes(), before)
        return resolve, worker

    def test_batch_only_starts_missing_or_empty_tasks(self):
        resolve, worker = self.run_batch()
        self.assertEqual(resolve.call_count, 1)
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(worker.call_args.kwargs["env"]["INSTANCE_ID"], "org__repo-2")

    def test_all_completed_batch_does_not_initialize_repositories(self):
        resolve, worker = self.run_batch(all_completed=True)
        resolve.assert_not_called()
        worker.assert_not_called()

    def test_force_rerun_starts_completed_tasks(self):
        resolve, worker = self.run_batch(force=True)
        self.assertEqual(worker.call_count, 2)

    def test_single_task_skips_before_workflow_import_or_checkout(self):
        self.write_rows(record(1))
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "main.py").read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        checkout = Mock()
        ns = {"settings": types.SimpleNamespace(RERUN_EXISTING=False),
              "_prediction_output_path": lambda: self.output,
              "completed_instance_ids": completed_instance_ids,
              "INSTANCE_ID": "org__repo-1", "checkout_to_base_commit": checkout}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec"), ns)
        ns["main"]()
        checkout.assert_not_called()

    def test_launcher_accepts_existing_output_and_passes_force_option(self):
        root = Path(__file__).resolve().parents[1]
        dataset = Path(self.temp.name) / "dataset.jsonl"
        dataset.write_text("{}\n")
        self.write_rows(record(1))
        runner = Path(self.temp.name) / "fake-python"
        runner.write_text('#!/bin/sh\nprintf "FORCE=%s\\n" "$RERUN_EXISTING"\n')
        runner.chmod(0o755)
        env = dict(os.environ, BASH_ENV="/dev/null", DATASET_PATH=str(dataset),
                   TEST_BED=self.temp.name, REPO_PATH="", OUTPUT_JSONL=str(self.output))
        before = self.output.read_bytes()
        result = subprocess.run(["/bin/bash", str(root / "run_multi_swe_bench.sh"),
            "--python", str(runner), "--rerun-existing"], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("FORCE=true", result.stdout)
        self.assertEqual(self.output.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
