"""Challenger regression tests use synthetic data/weights, never quality claims."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmark
from prepare import inspect_image, sha256, write_csv, write_json
from train import Images, MEAN, STD, new_model


class BenchmarkUnitTests(unittest.TestCase):
    def test_selection_requires_f1_gain_accuracy_and_internal_guard(self):
        reference = (0.515, 0.517, 0.909, 0.03)
        self.assertTrue(benchmark.candidate_is_better(
            {"macro_f1_observed_classes": 0.60, "accuracy": 0.60}, {"macro_f1_all_model_classes": 0.90}, *reference))
        for f1, accuracy, internal in ((0.516, 0.60, 0.90), (0.60, 0.50, 0.90), (0.90, 0.90, 0.87)):
            self.assertFalse(benchmark.candidate_is_better(
                {"macro_f1_observed_classes": f1, "accuracy": accuracy}, {"macro_f1_all_model_classes": internal}, *reference))

    def test_warmup_then_unfreeze_preserves_batchnorm_stats(self):
        model = benchmark.challenger(2, pretrained=False)
        benchmark.train_mode(model, warmup=True)
        self.assertFalse(any(p.requires_grad for p in model.features.parameters()))
        self.assertTrue(all(p.requires_grad for p in model.classifier.parameters()))
        benchmark.train_mode(model, warmup=False)
        self.assertTrue(all(p.requires_grad for p in model.features.parameters()))
        for module in model.modules():
            if isinstance(module, torch.nn.modules.batchnorm._BatchNorm):
                self.assertFalse(module.training)
        self.assertTrue(model.classifier[0].training)  # dropout remains active

    def test_missing_classes_never_look_like_product_approval(self):
        result = benchmark.coverage_report(["A", "B"], [{"label": "A"}], [{"label": "A"}])
        self.assertEqual(result["missing_field_validation_labels"], ["B"])
        self.assertEqual(result["field_train"]["B"], 0)
        self.assertFalse(result["independent_product_test_passed"])

    def test_checkpoint_must_match_data_and_preprocessing(self):
        saved = {"architecture": "efficientnet_b0", "classes": ["A"], "input_size": 224,
                 "mean": MEAN, "std": STD, "manifest_sha256": {"a": "b"}, "adaptation_plan_sha256": "plan",
                 "resize_interpolation": "bilinear"}
        report = {"manifest_sha256": {"a": "b"}}
        benchmark.validate_checkpoint(saved, ["A"], report, "plan", "efficientnet_b0")
        for update in ({"architecture": "mobilenet_v3_small"}, {"classes": ["B"]}, {"mean": [0, 0, 0]},
                       {"adaptation_plan_sha256": "different"}, {"manifest_sha256": {}}, {"resize_interpolation": "bicubic"}):
            with self.assertRaises(ValueError):
                benchmark.validate_checkpoint({**saved, **update}, ["A"], report, "plan", "efficientnet_b0")


class BenchmarkIntegrationTests(unittest.TestCase):
    def fixture(self, root):
        classes = ["Potato___Early_blight", "Tomato___Early_blight"]
        rng = np.random.default_rng(48)
        splits = {}
        for split in ("train", "val", "test", "external_dev", "external_test"):
            rows = []
            for index in range(8 if split == "external_dev" else 4):
                label = classes[index % 2]
                source = "plantdoc" if split.startswith("external") else "plantvillage"
                path = root / f"images/{source}/{split}-{index}.png"
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(path)
                row = inspect_image(path, root)
                row.update(label=label, original_label=label, split=split, source=source,
                           original_split=split, leaf_group_ids="", group=f"{split}-{index}")
                rows.append(row)
            write_csv(root / f"manifests/{split}.csv", rows)
            splits[split] = rows
        write_json(root / "manifests/classes.json", classes)
        fingerprints = {p.name: sha256(p) for p in (root / "manifests").iterdir()}
        write_json(root / "reports/preparation.json", {"manifest_sha256": fingerprints})
        field_train = [{**row, "split": "field_train"} for row in splits["external_dev"][:4]]
        field_val = [{**row, "split": "field_val"} for row in splits["external_dev"][4:]]
        for name, rows in (("field_train.csv", field_train), ("field_val.csv", field_val), ("quarantined.csv", [])):
            write_csv(root / "adaptation/v1" / name, rows)
        plan = {"ready": True, "original_manifest_sha256": fingerprints,
                "files_sha256": {p.name: sha256(p) for p in (root / "adaptation/v1").glob("*.csv")}}
        write_json(root / "adaptation/v1/plan.json", plan)
        model = new_model(len(classes), pretrained=False)
        (root / "models").mkdir()
        baseline = root / "models/baseline.pt"
        torch.save({"state_dict": model.state_dict()}, baseline)
        reference = root / "models/reference.pt"
        torch.save({"state_dict": model.state_dict(), "classes": classes,
                    "architecture": "mobilenet_v3_small", "input_size": 224, "mean": MEAN, "std": STD,
                    "manifest_sha256": fingerprints, "adaptation_plan_sha256": sha256(root / "adaptation/v1/plan.json"),
                    "source_checkpoint_sha256": sha256(baseline)}, reference)
        write_json(root / "project.json", {"version": 1, "checkpoint": "models/reference.pt", "baseline": "models/baseline.pt",
                                         "checkpoint_sha256": sha256(reference), "baseline_sha256": sha256(baseline)})
        return classes

    def test_two_stage_training_and_reload_preserve_reference_and_exclude_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            classes = self.fixture(root)
            args = argparse.Namespace(data_dir=root, epochs=2, warmup_epochs=1, batch_size=2,
                steps_per_epoch=2, patience=2, backbone_lr=0.00002, head_lr=0.0002, warmup_lr=0.001,
                max_internal_drop=0.03, workers=0, threads=2, seed=42, device="cpu", evaluate=None, splits=None)
            preserved = {p: sha256(p) for p in root.rglob("*") if p.is_file()}
            observed, initial = set(), {}
            original_factory, getitem = benchmark.challenger, Images.__getitem__

            def offline_model(count, pretrained=True):
                model = original_factory(count, pretrained=False)
                initial["backbone"] = model.features[0][0].weight.detach().clone()
                return model

            def tracked(dataset, index):
                observed.add(dataset.rows[index]["split"])
                return getitem(dataset, index)

            # Exercise serialization with real updates; selection criteria have their own unit test.
            with patch("benchmark.challenger", side_effect=offline_model), patch.object(Images, "__getitem__", tracked), \
                    patch("benchmark.candidate_is_better", return_value=True), contextlib.redirect_stdout(io.StringIO()):
                output = benchmark.main(args)
            self.assertEqual(observed, {"train", "field_train", "field_val", "val"})
            for path, fingerprint in preserved.items():
                self.assertEqual(sha256(path), fingerprint)
            saved = torch.load(output / "best.pt", weights_only=True, map_location="cpu")
            self.assertFalse(torch.equal(saved["state_dict"]["features.0.0.weight"], initial["backbone"]))
            reloaded = original_factory(len(classes), pretrained=False)
            reloaded.load_state_dict(saved["state_dict"], strict=True)
            history = json.loads((output / "history.json").read_text())
            self.assertEqual([row["phase"] for row in history], ["head_warmup", "full_backbone_finetune"])
            report = json.loads((output / "run.json").read_text())
            self.assertFalse(report["final_tests_evaluated"])
            self.assertFalse(report["production_ready"])
            self.assertFalse(report["project_checkpoint_changed"])
            args.evaluate, args.splits = output / "best.pt", ["field_val"]
            with contextlib.redirect_stdout(io.StringIO()):
                benchmark.main(args)
            self.assertEqual(json.loads((output / "evaluation-field_val.json").read_text())["samples"], 4)

    def test_no_improvement_exports_no_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            args = argparse.Namespace(data_dir=root, epochs=1, warmup_epochs=0, batch_size=2,
                steps_per_epoch=1, patience=1, backbone_lr=0.00002, head_lr=0.0002, warmup_lr=0.001,
                max_internal_drop=0.03, workers=0, threads=2, seed=42, device="cpu", evaluate=None, splits=None)
            original = benchmark.challenger
            with patch("benchmark.challenger", side_effect=lambda count: original(count, pretrained=False)), \
                    patch("benchmark.candidate_is_better", return_value=False), contextlib.redirect_stdout(io.StringIO()):
                output = benchmark.main(args)
            self.assertFalse((output / "best.pt").exists())
            report = json.loads((output / "run.json").read_text())
            self.assertEqual(report["status"], "no_improving_candidate")
            self.assertIsNone(report["selected_field_accuracy"])
            self.assertFalse(report["development_accuracy_target_met"])

    def test_workspace_health_loads_candidates_without_training_or_test_predictions(self):
        import workspace_health
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            classes = self.fixture(root)
            plan_path = root / "adaptation/v1/plan.json"
            plan = json.loads(plan_path.read_text())
            plan["counts"] = {"field_train": 4, "field_val": 4, "quarantined": 0}
            write_json(plan_path, plan)
            reference = root / "models/reference.pt"
            saved = torch.load(reference, weights_only=True, map_location="cpu")
            saved["adaptation_plan_sha256"] = sha256(plan_path)
            torch.save(saved, reference)
            config = json.loads((root / "project.json").read_text())
            config["checkpoint_sha256"] = sha256(reference)
            write_json(root / "project.json", config)
            candidate = root / "models/efficientnet-b0-benchmark-fixture/best.pt"
            candidate.parent.mkdir()
            torch.save({**saved, "architecture": "efficientnet_b0", "resize_interpolation": "bilinear",
                        "state_dict": benchmark.challenger(len(classes), pretrained=False).state_dict()}, candidate)
            preserved = {path: sha256(path) for path in root.rglob("*") if path.is_file()}
            with patch.object(Images, "__getitem__", side_effect=AssertionError("No dataset inference allowed")), \
                    patch("torch.hub.download_url_to_file", side_effect=AssertionError("No pretrained download allowed")):
                result = workspace_health.ml_check(root)
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["efficientnet_candidates"][0]["sha256"], sha256(candidate))
            self.assertFalse(result["accuracy_measured"])
            self.assertFalse(result["test_inference_performed"])
            self.assertFalse(result["training_performed"])
            for path, fingerprint in preserved.items():
                self.assertEqual(sha256(path), fingerprint)


if __name__ == "__main__":
    unittest.main()
