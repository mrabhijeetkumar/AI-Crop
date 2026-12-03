from collections import defaultdict
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapt_data import build_plan, split_field_rows, validate_plan
from finetune import candidate_is_better, configure_trainable_layers, sampling_weights
from prepare import sha256, write_csv, write_json
from train import new_model


def field_row(name, label="Tomato___Early_blight"):
    return {"path": f"images/plantdoc/train/{label}/{name}.jpg", "label": label,
            "source": "plantdoc", "sha256": "file-" + name, "pixel_sha256": "pixel-" + name,
            "split": "external_dev", "group": "old-" + name, "leaf_group_ids": ""}


class AdaptationTests(unittest.TestCase):
    def setUp(self):
        self.rows = [field_row(str(i)) for i in range(20)]
        generator = random.Random(11)
        self.hashes = {row["path"]: generator.getrandbits(64) for row in self.rows}
        self.empty = np.array([], dtype=np.uint64)

    def test_near_copies_stay_together_and_protected_neighbors_are_excluded(self):
        self.hashes[self.rows[1]["path"]] = self.hashes[self.rows[0]["path"]] ^ 1
        protected = np.array([self.hashes[self.rows[2]["path"]]], dtype=np.uint64)
        train, val, excluded = split_field_rows(self.rows, self.hashes, protected, self.empty)
        assignment = {r["path"]: r["split"] for r in train + val}
        self.assertEqual(assignment[self.rows[0]["path"]], assignment[self.rows[1]["path"]])
        self.assertNotIn(self.rows[2]["path"], assignment)
        self.assertEqual(excluded[0]["reason"], "similar_to_reserved_validation_or_test_image")
        self.assertEqual(len(train) + len(val) + len(excluded), len(self.rows))

    def test_conflicting_labels_and_original_training_neighbors_are_quarantined(self):
        self.rows[1]["label"] = "Potato___Early_blight"
        self.hashes[self.rows[1]["path"]] = self.hashes[self.rows[0]["path"]] ^ 1
        original_train = np.array([self.hashes[self.rows[2]["path"]]], dtype=np.uint64)
        _, _, excluded = split_field_rows(self.rows, self.hashes, self.empty, original_train)
        reasons = {row["path"]: row["reason"] for row in excluded}
        self.assertEqual(reasons[self.rows[0]["path"]], "similar_images_have_different_labels_review_required")
        self.assertEqual(reasons[self.rows[1]["path"]], "similar_images_have_different_labels_review_required")
        self.assertEqual(reasons[self.rows[2]["path"]], "similar_to_original_training_image")

    def test_rare_classes_excluded_and_split_is_order_independent(self):
        for row in self.rows[-2:]:
            row["label"] = "Tomato___Spider_mites Two-spotted_spider_mite"
        first = split_field_rows(self.rows, self.hashes, self.empty, self.empty)
        second = split_field_rows(list(reversed(self.rows)), self.hashes, self.empty, self.empty)
        assignments = lambda result: {row["path"]: row["split"] for subset in result[:2] for row in subset}
        self.assertEqual(assignments(first), assignments(second))
        self.assertEqual(len(first[2]), 2)
        self.assertTrue(all(row["reason"] == "too_few_independent_groups_for_field_validation" for row in first[2]))

    def test_balancing_preserves_equal_source_and_class_mass(self):
        rows = ([{"source": "village", "label": "a"}] * 100 + [{"source": "village", "label": "b"}] * 10
                + [{"source": "field", "label": "a"}] * 3 + [{"source": "field", "label": "b"}] * 8)
        mass = defaultdict(float)
        for row, weight in zip(rows, sampling_weights(rows)):
            mass[row["source"], row["label"]] += weight
        for total in mass.values():
            self.assertAlmostEqual(total, 0.25)

    def test_validation_guard_requires_field_gain_and_preserves_internal_score(self):
        self.assertTrue(candidate_is_better(0.45, 0.89, 0.20, 0.90))
        self.assertFalse(candidate_is_better(0.80, 0.80, 0.20, 0.90))
        self.assertFalse(candidate_is_better(0.20, 0.95, 0.20, 0.90))

    def test_only_selected_feature_weights_update_and_batchnorm_is_frozen(self):
        torch.manual_seed(42)
        torch.set_num_threads(2)
        model = new_model(2, pretrained=False)
        backbone = configure_trainable_layers(model, 3)
        first = next(model.features[0].parameters()).detach().clone()
        last = next(model.features[-1].parameters()).detach().clone()
        buffers = {name: value.clone() for name, value in model.named_buffers()}
        optimizer = torch.optim.SGD([{"params": backbone}, {"params": model.classifier.parameters()}], lr=0.05)
        model.train()
        model.features.eval()
        loss = torch.nn.functional.cross_entropy(model(torch.randn(4, 3, 224, 224)), torch.tensor([0, 1, 0, 1]))
        loss.backward()
        optimizer.step()
        self.assertTrue(torch.equal(first, next(model.features[0].parameters())))
        self.assertFalse(torch.equal(last, next(model.features[-1].parameters())))
        for name, value in model.named_buffers():
            self.assertTrue(torch.equal(buffers[name], value), name)

    def test_build_plan_preserves_original_manifests_and_detects_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            by_split = {name: [] for name in ("train", "val", "test", "external_dev", "external_test")}
            for split in by_split:
                total = 20 if split == "external_dev" else 2
                for i in range(total):
                    label = "Tomato___Early_blight" if i % 2 else "Potato___Early_blight"
                    row = field_row(f"{split}-{i}", label)
                    row["split"] = split
                    if split not in ("external_dev", "external_test"):
                        row["source"] = "plantvillage"
                    image_path = root / row["path"]
                    image_path.parent.mkdir(parents=True, exist_ok=True)
                    Image.new("RGB", (16, 16), (i * 11 % 255, len(split), 50)).save(image_path, format="PNG")
                    row["sha256"] = sha256(image_path)
                    # Unique fixture pixel IDs test splitting; mocked pHash separates fixture images.
                    by_split[split].append(row)
                write_csv(root / f"manifests/{split}.csv", by_split[split])
            write_json(root / "manifests/classes.json", sorted({r["label"] for r in by_split["train"]}))
            fingerprints = {p.name: sha256(p) for p in (root / "manifests").glob("*")}
            write_json(root / "reports/preparation.json", {"manifest_sha256": fingerprints})
            all_paths = [root / row["path"] for values in by_split.values() for row in values]
            generator = random.Random(17)
            fake_hashes = {p: generator.getrandbits(64) for p in all_paths}
            with patch("adapt_data.perceptual_hash", side_effect=lambda p: fake_hashes[p]):
                plan = build_plan(root, workers=1)
            self.assertTrue(plan["ready"])
            self.assertEqual(fingerprints, {p.name: sha256(p) for p in (root / "manifests").glob("*")})
            self.assertEqual(validate_plan(root), plan)
            with (root / "adaptation/v1/field_train.csv").open("a") as handle:
                handle.write("unexpected edit\n")
            with self.assertRaises(ValueError):
                validate_plan(root)


if __name__ == "__main__":
    unittest.main()
