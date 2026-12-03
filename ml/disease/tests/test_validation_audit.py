"""Synthetic fixtures verify audit behavior, not agricultural model quality."""
import argparse
import contextlib
import csv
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
from torch.utils.data import DataLoader, TensorDataset
from torchvision import transforms

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_validation import (Letterbox, cached_baseline, check_images, create_review,
                              known_crop_logits, metrics, run)
from prepare import inspect_image, sha256, write_csv, write_json
from train import Images, MEAN, STD, evaluate, new_model

CLASSES = ["Potato___Early_blight", "Potato___Late_blight",
           "Tomato___Early_blight", "Tomato___Late_blight"]


class AuditUnitTests(unittest.TestCase):
    def test_crop_mask_does_not_force_the_correct_disease(self):
        logits = torch.tensor([[2., 1., 9., 8.], [2., 1., 9., 8.]])
        masked = known_crop_logits(logits, CLASSES, ["potato", "tomato"])
        self.assertEqual(masked.argmax(1).tolist(), [0, 2])
        # Both can still be wrong when the actual disease is late blight.
        result = metrics(masked, torch.tensor([1, 3]), CLASSES)
        self.assertEqual(result["accuracy"], 0.)
        self.assertEqual(result["wrong_crop_predictions"], 0)
        self.assertTrue(torch.isneginf(masked[0, 2:]).all())
        torch.testing.assert_close(masked[0, :2], logits[0, :2])
        for crops in (["rice", "tomato"], ["potato"]):
            with self.assertRaises(ValueError):
                known_crop_logits(logits, CLASSES, crops)

    def test_letterbox_keeps_edges_while_center_crop_excludes_them(self):
        source = Image.new("RGB", (600, 200), "green")
        source.paste("red", (0, 0, 100, 200))
        source.paste("blue", (500, 0, 600, 200))
        padded = Letterbox()(source)
        cropped = transforms.Compose([transforms.Resize(256), transforms.CenterCrop(224)])(source)
        self.assertEqual(padded.size, (224, 224))
        self.assertEqual(padded.getpixel((5, 112)), (255, 0, 0))
        self.assertEqual(padded.getpixel((218, 112)), (0, 0, 255))
        self.assertEqual(padded.getpixel((112, 0)), tuple(round(v * 255) for v in MEAN))
        self.assertEqual(cropped.getpixel((5, 112)), (0, 128, 0))
        self.assertEqual(cropped.getpixel((218, 112)), (0, 128, 0))

    def test_metrics_match_existing_evaluator_with_absent_classes(self):
        logits = torch.tensor([[3., 0., 1., 0.], [3., 0., 1., 0.], [0., 0., 2., 1.]])
        targets = torch.tensor([0, 2, 2])
        result = metrics(logits, targets, CLASSES)
        original = evaluate(torch.nn.Identity(), DataLoader(TensorDataset(logits, targets)), torch.device("cpu"), CLASSES)
        for key in original:
            if isinstance(original[key], float):
                self.assertAlmostEqual(result[key], original[key], places=7)
            else:
                self.assertEqual(result[key], original[key])
        self.assertEqual(result["wrong_crop_predictions"], 1)

    def test_baseline_cache_requires_matching_run_and_subset(self):
        report = metrics(torch.eye(4), torch.arange(4), CLASSES)
        checkpoint = {"source_checkpoint_sha256": "source", "adaptation_plan_sha256": "plan"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json(root / "baseline-field-validation.json", report)
            self.assertIsNone(cached_baseline(root, checkpoint, report))
            write_json(root / "run.json", checkpoint)
            self.assertEqual(cached_baseline(root, checkpoint, report)["accuracy"], 1.)
            write_json(root / "run.json", {**checkpoint, "source_checkpoint_sha256": "different"})
            self.assertIsNone(cached_baseline(root, checkpoint, report))
            write_json(root / "run.json", checkpoint)
            report["classification_report"][CLASSES[0]]["support"] = 2.
            self.assertIsNone(cached_baseline(root, checkpoint, report))

    def test_gallery_escapes_metadata_and_withholds_reserved_neighbors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source<script>alert(1)</script>.png"
            path.parent.mkdir(parents=True)
            Image.new("RGB", (100, 50), "green").save(path)
            row = {"path": path.relative_to(root).as_posix(), "label": "Potato___<script>alert(1)</script>", "reason": "", "group": ""}
            details = [{**row, "mode": "center_crop_image_only", "prediction": "Tomato___<b>bad</b>",
                        "correct": False, "wrong_crop": True, "score": 0.8, "top3": "<script>bad</script>"}]
            protected = {**row, "path": "reserved-neighbor.png", "reason": "similar_to_reserved_validation_or_test_image"}
            output = root / "audit"
            create_review(root, output, [row], details, [protected], {"variants": {}}, 10)
            page = (output / "review.html").read_text()
            self.assertNotIn("<script>alert(1)</script>", page)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
            self.assertNotIn("reserved-neighbor.png", page)
            self.assertIn('data-crop="potato" data-kind="error"', page)
            self.assertNotIn("__CARDS__", page)
            self.assertEqual(len(list((output / "thumbs").glob("*.jpg"))), 3)

    def test_image_check_rejects_changed_and_outside_files(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "data"
            root.mkdir()
            outside = parent / "outside.png"
            Image.new("RGB", (10, 10)).save(outside)
            with self.assertRaises(ValueError):
                check_images(root, [{"path": "../outside.png", "sha256": sha256(outside)}])
            inside = root / "inside.png"
            Image.new("RGB", (10, 10)).save(inside)
            with self.assertRaises(ValueError):
                check_images(root, [{"path": "inside.png", "sha256": "wrong"}])


class AuditIntegrationTests(unittest.TestCase):
    def test_fixed_checkpoint_audit_uses_only_field_validation_and_keeps_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rng = np.random.default_rng(37)
            splits = {}
            for split in ("train", "val", "test", "external_dev", "external_test"):
                rows = []
                for index, label in enumerate(CLASSES):
                    path = root / f"images/{split}-{index}.png"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    Image.fromarray(rng.integers(0, 256, (64, 128, 3), dtype=np.uint8)).save(path)
                    row = inspect_image(path, root)
                    row.update(label=label, original_label=label, source="synthetic", original_split=split,
                               split=split, leaf_group_ids="", group=f"{split}-{index}")
                    rows.append(row)
                write_csv(root / f"manifests/{split}.csv", rows)
                splits[split] = rows
            write_json(root / "manifests/classes.json", CLASSES)
            fingerprints = {p.name: sha256(p) for p in (root / "manifests").glob("*")}
            write_json(root / "reports/preparation.json", {"manifest_sha256": fingerprints})
            field_rows = [{**row, "split": "field_val"} for row in splits["external_dev"]]
            # Handcrafted manifest fixture; grouping itself is covered in test_adaptation.py.
            plan_dir = root / "adaptation/v1"
            for name, rows in (("field_val.csv", field_rows), ("field_train.csv", []), ("quarantined.csv", [])):
                write_csv(plan_dir / name, rows)
            write_json(plan_dir / "plan.json", {"original_manifest_sha256": fingerprints,
                "files_sha256": {p.name: sha256(p) for p in plan_dir.glob("*.csv")}})
            torch.manual_seed(42)
            torch.set_num_threads(2)
            model = new_model(4, pretrained=False)
            with torch.no_grad():
                model.classifier[-1].weight.zero_()
                model.classifier[-1].bias.copy_(torch.tensor([3., 2., 1., 0.]))
            checkpoint = root / "models/candidate/best.pt"
            checkpoint.parent.mkdir(parents=True)
            metadata = {"architecture": "mobilenet_v3_small", "classes": CLASSES,
                "training_mode": "partial_field_finetuning", "manifest_sha256": fingerprints,
                "source_checkpoint_sha256": "synthetic-source", "adaptation_plan_sha256": sha256(plan_dir / "plan.json"),
                "input_size": 224, "mean": MEAN, "std": STD}
            torch.save({**metadata, "state_dict": model.state_dict()}, checkpoint)
            cached = metrics(torch.tensor([[3., 2., 1., 0.]] * 4), torch.arange(4), CLASSES)
            write_json(checkpoint.parent / "baseline-field-validation.json", cached)
            write_json(checkpoint.parent / "run.json", metadata)
            protected_files = [checkpoint, *list((root / "manifests").glob("*")), *list(plan_dir.glob("*"))]
            before = {p: sha256(p) for p in protected_files}
            observed = set()
            getitem, image_open = Images.__getitem__, Image.open
            allowed = {(root / row["path"]).resolve() for row in field_rows}

            def tracking_getitem(dataset, index):
                observed.add(dataset.rows[index]["split"])
                return getitem(dataset, index)

            def guarded_open(path, *args, **kwargs):
                self.assertIn(Path(path).resolve(), allowed, "Non-development image was opened")
                return image_open(path, *args, **kwargs)

            args = argparse.Namespace(data_dir=root, checkpoint=checkpoint, threads=2, device="cpu",
                                      batch_size=2, max_examples=10, open=False)
            with patch.object(Images, "__getitem__", tracking_getitem), patch("PIL.Image.open", guarded_open), contextlib.redirect_stdout(io.StringIO()):
                output = run(args)
            self.assertEqual(observed, {"field_val"})
            self.assertEqual(before, {p: sha256(p) for p in protected_files})
            summary = json.loads((output / "summary.json").read_text())
            self.assertFalse(summary["final_test_inference"])
            self.assertFalse(summary["training_performed"])
            self.assertIn("Oracle/conditional", summary["known_crop_assumption"])
            self.assertIsNotNone(summary["cached_same_subset_baseline"])
            self.assertEqual(len(summary["variants"]), 4)
            for mode, result in summary["variants"].items():
                self.assertEqual(result["samples"], 4)
                self.assertEqual(result["accuracy"], 0.5 if "oracle" in mode else 0.25)
                self.assertEqual(result["wrong_crop_predictions"], 0 if "oracle" in mode else 2)
            with (output / "predictions.csv").open() as handle:
                self.assertEqual(len(list(csv.DictReader(handle))), 16)
            page = (output / "review.html").read_text()
            self.assertIn("correct crop supplied (oracle)", page)
            self.assertIn("not image-only accuracy", page)
            self.assertEqual(len(list((output / "thumbs").glob("*.jpg"))), 9)


if __name__ == "__main__":
    unittest.main()
