"""Small synthetic integration fixture: software behavior, not model quality."""
import argparse
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapt_data import build_plan
from finetune import main
from prepare import inspect_image, sha256, write_csv, write_json
from train import Images, MEAN, STD, new_model


class FineTuneIntegrationTests(unittest.TestCase):
    def test_real_update_export_reload_preserves_baseline_and_avoids_test_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            classes = ["Potato___Early_blight", "Tomato___Early_blight"]
            rng = np.random.default_rng(42)
            for split in ("train", "val", "test", "external_dev", "external_test"):
                rows = []
                for index in range(20 if split == "external_dev" else 4):
                    label = classes[index % 2]
                    source = "plantdoc" if split.startswith("external") else "plantvillage"
                    path = root / f"images/{source}/{label}/{split}-{index}.png"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(path)
                    row = inspect_image(path, root)
                    row.update(label=label, original_label=label, split=split, source=source,
                               original_split=split, leaf_group_ids="", group=f"{split}-{index}")
                    rows.append(row)
                write_csv(root / f"manifests/{split}.csv", rows)
            write_json(root / "manifests/classes.json", classes)
            fingerprints = {p.name: sha256(p) for p in (root / "manifests").glob("*")}
            write_json(root / "reports/preparation.json", {"manifest_sha256": fingerprints})
            plan = build_plan(root, workers=1)
            self.assertTrue(plan["ready"])
            torch.manual_seed(42)
            model = new_model(len(classes), pretrained=False)
            baseline = root / "baseline.pt"
            torch.save({"state_dict": model.state_dict(), "classes": classes,
                        "architecture": "mobilenet_v3_small", "training_mode": "frozen_backbone",
                        "manifest_sha256": fingerprints, "input_size": 224, "mean": MEAN, "std": STD}, baseline)
            before = sha256(baseline)
            args = argparse.Namespace(data_dir=root, init_checkpoint=baseline, epochs=1, batch_size=4,
                steps_per_epoch=2, patience=4, unfreeze_blocks=3, backbone_lr=0.00002,
                head_lr=0.0002, max_internal_drop=0.03, workers=0, threads=2, seed=42, device="cpu")
            observed = set()
            getitem = Images.__getitem__

            def tracking_getitem(dataset, index):
                observed.add(dataset.rows[index]["split"])
                return getitem(dataset, index)

            # Force the export branch only; the real selection guard has separate tests.
            with patch.object(Images, "__getitem__", tracking_getitem), patch("finetune.candidate_is_better", return_value=True):
                main(args)
            self.assertFalse({"test", "external_test", "external_dev"} & observed)
            self.assertTrue({"val", "field_val"}.issubset(observed))
            self.assertEqual(before, sha256(baseline))
            candidate = next((root / "models").glob("field-adapt-*/best.pt"))
            saved = torch.load(candidate, map_location="cpu", weights_only=True)
            self.assertEqual(saved["training_mode"], "partial_field_finetuning")
            self.assertEqual(saved["manifest_sha256"], fingerprints)
            new_model(len(classes), pretrained=False).load_state_dict(saved["state_dict"])


if __name__ == "__main__":
    unittest.main()
