"""Build a separate PlantDoc development split without changing baseline manifests.

Perceptual hashes are conservative similarity flags, not verified photo/farm IDs.
No final-test predictions or scores are used. Test pixels are read only to exclude
possible duplicate training images. This does not certify field independence.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
from pathlib import Path
import random

import numpy as np
from PIL import Image, ImageOps
from scipy.fft import dctn

from prepare import UnionFind, assert_separation, sha256, write_csv, write_json

SPLITS = ("train", "val", "test", "external_dev", "external_test")


def read_csv(path):
    with path.open() as handle:
        return list(csv.DictReader(handle))


def original_data(root):
    report = json.loads((root / "reports/preparation.json").read_text())
    for name, digest in report["manifest_sha256"].items():
        if sha256(root / "manifests" / name) != digest:
            raise ValueError(f"Original manifest changed: {name}")
    rows = {split: read_csv(root / f"manifests/{split}.csv") for split in SPLITS}
    assert_separation([row for values in rows.values() for row in values])
    return report, rows


def perceptual_hash(path):
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image).convert("L").resize((32, 32), Image.Resampling.LANCZOS)
        values = np.asarray(image, dtype=np.float32)
    coefficients = dctn(values, norm="ortho")[:8, :8].ravel()
    bits = coefficients > np.median(coefficients[1:])
    bits[0] = False  # Exclude brightness/DC from the signature.
    return int.from_bytes(np.packbits(bits).tobytes(), "big")


def distances(value, values):
    return np.bitwise_count(np.bitwise_xor(np.uint64(value), values))


def split_field_rows(field, hashes, protected_hashes, training_hashes, seed=42, radius=4, min_groups=5, names=None):
    """Group near copies; quarantine protected overlap and mixed-label groups."""
    names = names or {}
    union, seen_names = UnionFind(len(field)), {}
    values = np.array([hashes[row["path"]] for row in field], dtype=np.uint64)
    for i, row in enumerate(field):
        # Original names preserve case-alias grouping after the Mac extraction fix.
        relative = row["path"].removeprefix("images/plantdoc/")
        original = names.get(relative, relative).casefold()
        if original in seen_names:
            union.union(i, seen_names[original])
        seen_names[original] = i
        for j in np.flatnonzero(distances(values[i], values[:i]) <= radius):
            union.union(i, int(j))
    groups = defaultdict(list)
    for i, row in enumerate(field):
        groups[union.find(i)].append(dict(row))
    candidates, excluded = defaultdict(list), []
    for group in groups.values():
        group_id = "field:" + hashlib.sha256("\n".join(sorted(row["path"] for row in group)).encode()).hexdigest()[:24]
        reason = ""
        if len({row["label"] for row in group}) > 1:
            reason = "similar_images_have_different_labels_review_required"
        for row in group:
            row["group"] = group_id
            value = hashes[row["path"]]
            if np.any(distances(value, protected_hashes) <= radius):
                reason = "similar_to_reserved_validation_or_test_image"
            if np.any(distances(value, training_hashes) <= radius):
                reason = reason or "similar_to_original_training_image"
        if reason:
            for row in group:
                row["reason"] = reason
                excluded.append(row)
        else:
            candidates[group[0]["label"]].append(group)
    rng, train, val = random.Random(seed), [], []
    for label in sorted(candidates):
        groups = sorted(candidates[label], key=lambda group: group[0]["group"])
        if len(groups) < min_groups:
            for group in groups:
                for row in group:
                    row["reason"] = "too_few_independent_groups_for_field_validation"
                    excluded.append(row)
            continue
        rng.shuffle(groups)
        val_count = max(1, min(len(groups) - 1, round(len(groups) * 0.2)))
        for i, group in enumerate(groups):
            for row in group:
                row["split"] = "field_val" if i < val_count else "field_train"
                (val if i < val_count else train).append(row)
    assert_separation(train + val)
    return train, val, excluded


def build_plan(root, workers=4, seed=42, radius=4):
    report, rows = original_data(root)
    destination = root / "adaptation/v1"
    if (destination / "plan.json").exists():
        plan = validate_plan(root)
        if plan["seed"] != seed or plan["phash_radius"] != radius:
            raise ValueError("An immutable plan already exists with different settings")
        print("Using existing verified adaptation plan", flush=True)
        return plan
    all_rows = [row for values in rows.values() for row in values]
    print(f"Checking file hashes and perceptual similarity for {len(all_rows)} images...", flush=True)

    def inspect(row):
        path = (root / row["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Image path escapes data directory")
        if sha256(path) != row["sha256"]:
            raise ValueError(f"Image changed since preparation: {row['path']}")
        return row["path"], perceptual_hash(path)

    hashes = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (path, value) in enumerate(pool.map(inspect, all_rows), 1):
            hashes[path] = value
            if index % 5000 == 0:
                print(f"Similarity audit {index}/{len(all_rows)}", flush=True)
    protected = [row for split in ("val", "test", "external_test") for row in rows[split]]
    protected_hashes = np.array([hashes[row["path"]] for row in protected], dtype=np.uint64)
    train_hashes = np.array([hashes[row["path"]] for row in rows["train"]], dtype=np.uint64)
    extraction = root / "reports/extraction.json"
    renamed = json.loads(extraction.read_text()).get("plantdoc_renamed_paths", {}) if extraction.exists() else {}
    field_train, field_val, excluded = split_field_rows(
        rows["external_dev"], hashes, protected_hashes, train_hashes, seed, radius,
        names={new: old for old, new in renamed.items()})
    # Field validation can contain neither original training copies nor field-training copies.
    for row in field_val:
        others = np.array([hashes[item["path"]] for item in field_train], dtype=np.uint64)
        if np.any(distances(hashes[row["path"]], others) <= radius):
            raise AssertionError("Perceptual group split leaked across field subsets")
    assert_separation(rows["train"] + rows["val"] + rows["test"] + rows["external_test"] + field_train + field_val)
    files = {"field_train.csv": field_train, "field_val.csv": field_val, "quarantined.csv": excluded}
    for name, values in files.items():
        write_csv(destination / name, values)
    plan = {
        "version": 1, "seed": seed, "phash_radius": radius,
        "original_manifest_sha256": report["manifest_sha256"],
        "files_sha256": {name: sha256(destination / name) for name in files},
        "counts": {"field_train": len(field_train), "field_val": len(field_val), "quarantined": len(excluded)},
        "field_validation_labels": sorted({row["label"] for row in field_val}),
        "per_class": {name: dict(Counter(row["label"] for row in values)) for name, values in files.items()},
        "quarantine_reasons": dict(Counter(row["reason"] for row in excluded)),
        "ready": len({row["label"] for row in field_val}) >= 2 and bool(field_train),
        "limitations": [
            "Perceptual similarity is a heuristic; different crops/angles of the same photo may be missed, and unrelated images may match.",
            "Source/farm IDs and expert label review are not available. This is experimental development data, not field certification.",
            "Classes with insufficient independent groups are excluded from adaptation; original model classes remain unchanged.",
            "No test metrics are used; final-test pixels are used only for duplicate-exclusion checks.",
            "The original external_dev set is now development/training material and must no longer be called an external test."
        ]
    }
    write_json(destination / "plan.json", plan)
    print(json.dumps({"counts": plan["counts"], "quarantine_reasons": plan["quarantine_reasons"], "field_validation_labels": plan["field_validation_labels"], "ready": plan["ready"]}, indent=2), flush=True)
    return plan


def validate_plan(root):
    report, _ = original_data(root)
    destination = root / "adaptation/v1"
    plan = json.loads((destination / "plan.json").read_text())
    if plan["original_manifest_sha256"] != report["manifest_sha256"]:
        raise ValueError("Original data changed since adaptation plan creation")
    for name, digest in plan["files_sha256"].items():
        if sha256(destination / name) != digest:
            raise ValueError(f"Adaptation manifest changed: {name}")
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    plan = build_plan(args.data_dir.expanduser().resolve(), args.workers)
    if not plan["ready"]:
        raise SystemExit("Insufficient groups for fine-tuning; inspect adaptation/v1/quarantined.csv")
