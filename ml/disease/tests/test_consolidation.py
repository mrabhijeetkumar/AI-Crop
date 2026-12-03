"""Data movement, local edit protection and a real checkpoint relocation check."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import consolidate
from project import check_data, digest

REPOSITORY = Path(__file__).resolve().parents[3]


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


class ConsolidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="AI Crop consolidation ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source, self.target, self.data = (self.root / name for name in ("setup", "AI Crop Profit", "AI-Crop-Data"))
        self.source.mkdir()
        self.target.mkdir()
        for root in (self.source, self.target):
            subprocess.run(["git", "init", "-q", str(root)], check=True)
        shutil.copytree(REPOSITORY / "ml/disease", self.source / "ml/disease",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for name in consolidate.ROOT_FILES:
            shutil.copy2(REPOSITORY / name, self.source / name)
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "fixture"], check=True)
        (self.target / "src").mkdir()
        (self.target / "src/App.jsx").write_text("locally edited website")
        (self.target / ".env").write_text("PRIVATE_LOCAL_SETTING=retained")
        (self.target / ".gitignore").write_text(".env\n")
        write_json(self.target / "package.json", {"scripts": {"dev": "node server.js"}})
        write_json(self.data / "manifests/classes.json", ["Potato___Early_blight", "Tomato___Early_blight"])
        for split in ("train", "val", "test", "external_dev", "external_test"):
            (self.data / f"manifests/{split}.csv").write_text("path,label,source\n")
        self.fingerprints = {p.name: digest(p) for p in (self.data / "manifests").iterdir()}
        write_json(self.data / "reports/preparation.json", {"manifest_sha256": self.fingerprints})
        write_json(self.data / "adaptation/v1/plan.json", {"original_manifest_sha256": self.fingerprints,
                   "files_sha256": {}, "counts": {"field_train": 0, "field_val": 0, "quarantined": 0}})
        (self.data / "models").mkdir()
        (self.data / "models/baseline.pt").write_bytes(b"baseline fixture")
        (self.data / "models/field.pt").write_bytes(b"field fixture")
        self.config = {"version": 1, "checkpoint": "models/field.pt", "baseline": "models/baseline.pt",
                       "checkpoint_sha256": digest(self.data / "models/field.pt"),
                       "baseline_sha256": digest(self.data / "models/baseline.pt")}
        write_json(self.data / "project.json", self.config)

    def install(self, apply=False, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            consolidate.install(self.source, self.target, self.data, apply=apply, environment_setup=False, **kwargs)

    def test_preview_is_read_only_and_local_conflict_stops_before_data_move(self):
        self.install()
        self.assertFalse((self.target / "ml").exists())
        self.assertFalse((self.target / "AI-Crop-Data").exists())
        edited = self.target / "ml/disease/train.py"
        edited.parent.mkdir(parents=True)
        edited.write_text("my training edits")
        with self.assertRaisesRegex(ValueError, "Local files differ"):
            self.install(apply=True)
        self.assertEqual(edited.read_text(), "my training edits")
        self.assertFalse(self.data.is_symlink())
        self.assertFalse((self.target / "AI-Crop-Start.command").exists())

    def test_move_keeps_old_paths_and_rerun_preserves_review_decisions_and_app(self):
        original = {p: (self.target / p).read_bytes() for p in ("src/App.jsx", ".env", "package.json")}
        with patch("consolidate.verify_runtime") as runtime:
            self.install(apply=True)
            self.assertEqual(len(runtime.call_args_list), 1)  # check only; no training/evaluation
            self.assertEqual(runtime.call_args.args, (self.target, self.data))
        moved = self.target / "AI-Crop-Data"
        self.assertTrue(self.data.is_symlink())
        self.assertEqual(self.data.resolve(), moved)
        self.assertEqual(digest(moved / "models/field.pt"), self.config["checkpoint_sha256"])
        review = moved / "reviews/dataset-review-2026-11-30/AI-Crop-Curation-Review.csv"
        review.write_text("user decisions must remain")
        with patch("consolidate.verify_runtime"):
            self.install(apply=True)
        self.assertEqual(review.read_text(), "user decisions must remain")
        for path, content in original.items():
            self.assertEqual((self.target / path).read_bytes(), content)
        self.assertEqual((self.target / ".gitignore").read_text().count(consolidate.IGNORE_BLOCK), 1)
        self.assertEqual(json.loads((moved / "project.json").read_text()), self.config)
        result = subprocess.check_output(["git", "-C", str(self.target), "check-ignore", "AI-Crop-Data/models/field.pt"], text=True)
        self.assertIn("AI-Crop-Data", result)

    def test_failed_runtime_check_does_not_move_data(self):
        with patch("consolidate.verify_runtime", side_effect=subprocess.CalledProcessError(1, "check")):
            with self.assertRaises(subprocess.CalledProcessError):
                self.install(apply=True)
        self.assertFalse(self.data.is_symlink())
        self.assertFalse((self.target / "AI-Crop-Data").exists())

    def test_two_datasets_and_symlinked_destination_are_refused(self):
        destination = self.target / "AI-Crop-Data"
        destination.mkdir()
        with self.assertRaisesRegex(ValueError, "Two data directories"):
            self.install(apply=True)
        destination.rmdir()
        (self.target / "ml").symlink_to(self.source / "ml", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.install(apply=True)

    def test_link_failure_rolls_back_data_move(self):
        with patch.object(Path, "symlink_to", side_effect=OSError("link failed")):
            with self.assertRaises(OSError):
                consolidate.move_data(self.data, self.target / "AI-Crop-Data")
        self.assertTrue(self.data.is_dir())
        self.assertFalse((self.target / "AI-Crop-Data").exists())

    def test_corrupted_checkpoint_or_manifest_is_rejected(self):
        (self.data / "models/field.pt").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "hash differs"):
            self.install(apply=True)
        self.assertFalse((self.target / "ml").exists())
        (self.data / "manifests/val.csv").write_text("changed")
        with self.assertRaisesRegex(ValueError, "Original manifest changed"):
            check_data(self.data, self.config)

    def test_unknown_review_archive_does_not_modify_target(self):
        archive = self.root / "unexpected.zip"
        archive.write_bytes(b"untrusted archive")
        with self.assertRaisesRegex(ValueError, "checksum differs"):
            self.install(apply=True, review_archive=archive)
        self.assertFalse((self.target / "ml").exists())
        self.assertFalse(self.data.is_symlink())

    def test_environment_only_setup_never_runs_data_or_training_scripts(self):
        fake_bin = self.root / "fake bin"
        fake_bin.mkdir()
        uv = fake_bin / "uv"
        uv.write_text('#!/bin/sh\nprintf "uv %s\\n" "$*" >> "$TEST_CALL_LOG"\n')
        uv.chmod(0o755)
        python = self.source / ".venv-disease/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\nprintf "python %s\\n" "$*" >> "$TEST_CALL_LOG"\n')
        python.chmod(0o755)
        log = self.root / "calls.txt"
        environment = {**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"], "TEST_CALL_LOG": str(log)}
        output = subprocess.check_output(["bash", str(self.source / "ml/disease/setup.sh"), "--environment-only"],
                                         env=environment, text=True)
        self.assertIn("No dataset download, preparation or training", output)
        calls = log.read_text()
        self.assertNotIn("prepare.py", calls)
        self.assertNotIn("train.py", calls)
        self.assertNotIn("--no-cache", calls)
        self.assertEqual(calls.count("uv pip install"), 2)

    def test_only_unchanged_previously_imported_code_can_be_updated(self):
        with patch("consolidate.verify_runtime"):
            self.install(apply=True)
        name = "ml/disease/README.md"
        (self.source / name).write_text("new upstream documentation")
        with patch("consolidate.verify_runtime"):
            self.install(apply=True)
        self.assertEqual((self.target / name).read_text(), "new upstream documentation")
        (self.target / name).write_text("user modifications")
        (self.source / name).write_text("another upstream revision")
        with self.assertRaisesRegex(ValueError, "Local files differ"):
            self.install(apply=True)
        self.assertEqual((self.target / name).read_text(), "user modifications")

    def test_actual_model_load_in_relocated_project_with_spaces(self):
        import torch
        from train import MEAN, STD, new_model
        classes = json.loads((self.data / "manifests/classes.json").read_text())
        model = new_model(len(classes), pretrained=False)
        saved = {"state_dict": model.state_dict(), "classes": classes,
                 "architecture": "mobilenet_v3_small", "input_size": 224, "mean": MEAN, "std": STD,
                 "manifest_sha256": self.fingerprints,
                 "adaptation_plan_sha256": digest(self.data / "adaptation/v1/plan.json"),
                 "source_checkpoint_sha256": self.config["baseline_sha256"]}
        torch.save(saved, self.data / "models/field.pt")
        self.config["checkpoint_sha256"] = digest(self.data / "models/field.pt")
        write_json(self.data / "project.json", self.config)
        # A real new virtualenv; packages are exposed only for this offline fixture.
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.target / ".venv-disease")], check=True)
        packages = next((Path(sys.prefix) / "lib").glob("python*/site-packages"))
        with patch.dict(os.environ, {"PYTHONPATH": str(packages)}):
            self.install(apply=True)
            output = subprocess.check_output([str(self.target / ".venv-disease/bin/python"),
                str(self.target / "ml/disease/project.py"), "check"], cwd=self.target, text=True)
        status = json.loads(output)
        self.assertEqual(status["status"], "passed")
        self.assertEqual(status["classes"], 2)
        self.assertIn("AI Crop Profit", status["checkpoint"])
        self.assertFalse(status["training_performed"])
        self.assertFalse(status["test_sets_evaluated"])
        self.assertIsNone(status["accuracy"])


if __name__ == "__main__":
    unittest.main()
