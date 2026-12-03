"""Compare an EfficientNet-B0 challenger with the selected model on fixed validation data.

Training never predicts on final-test images, changes labels, or replaces the
selected project checkpoint. A 90% development score is not a product approval.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from importlib.metadata import version
import math
import os
from pathlib import Path
import random
import time

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader, WeightedRandomSampler
from torchvision import models

from adapt_data import original_data, read_csv, validate_plan
from audit_validation import check_images
from finetune import sampling_weights
from prepare import assert_separation, sha256, write_json
from project import check_data, inside, load_config
from train import Images, MEAN, STD, device_for, evaluate, new_model

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE = "efficientnet_b0"


def challenger(classes, pretrained=True):
    weights = models.EfficientNet_B0_Weights.IMAGENET1K_V1 if pretrained else None
    model = models.efficientnet_b0(weights=weights)
    model.classifier[-1] = nn.Linear(model.classifier[-1].in_features, classes)
    return model


def train_mode(model, warmup):
    model.train()
    model.features.requires_grad_(not warmup)
    if warmup:
        model.features.eval()
    else:
        # Small batches and oversampled field images must not move the BN averages.
        # Dropout/stochastic depth stay active during full-backbone fine-tuning.
        for module in model.modules():
            if isinstance(module, nn.modules.batchnorm._BatchNorm):
                module.eval()


def candidate_is_better(field, internal, best_f1, best_accuracy, reference_internal, max_drop):
    return (field["macro_f1_observed_classes"] > best_f1 + 0.002
            and field["accuracy"] >= best_accuracy
            and internal["macro_f1_all_model_classes"] >= reference_internal - max_drop)


def validate_checkpoint(saved, classes, report, plan_hash, architecture):
    if (saved.get("architecture") != architecture or saved["classes"] != classes
            or saved.get("input_size") != 224 or saved.get("mean") != MEAN or saved.get("std") != STD
            or saved["manifest_sha256"] != report["manifest_sha256"]
            or saved.get("adaptation_plan_sha256") != plan_hash):
        raise ValueError("Checkpoint architecture, preprocessing or manifest provenance differs")
    if architecture == ARCHITECTURE and saved.get("resize_interpolation") != "bilinear":
        raise ValueError("Unsupported EfficientNet checkpoint resize interpolation")


def coverage_report(classes, field_train, field_val):
    train_counts = Counter(row["label"] for row in field_train)
    val_counts = Counter(row["label"] for row in field_val)
    return {"field_train": {label: train_counts[label] for label in classes},
            "field_val": {label: val_counts[label] for label in classes},
            "missing_field_validation_labels": [label for label in classes if not val_counts[label]],
            "expert_label_review_complete": False,
            "independent_product_test_passed": False}


def main(args):
    root = args.data_dir.expanduser().resolve()
    report, rows = original_data(root)
    plan = validate_plan(root)
    if not plan["ready"]:
        raise ValueError("Adaptation plan has insufficient independent groups")
    plan_hash = sha256(root / "adaptation/v1/plan.json")
    classes = json.loads((root / "manifests/classes.json").read_text())
    field_train = read_csv(root / "adaptation/v1/field_train.csv")
    field_val = read_csv(root / "adaptation/v1/field_val.csv")
    assert_separation(rows["train"] + rows["val"] + rows["test"] + rows["external_test"] + field_train + field_val)
    torch.set_num_threads(args.threads)
    device = device_for(args.device)
    os.environ["TORCH_HOME"] = str(root / "cache/torch")

    if args.evaluate:
        if not args.splits:
            raise ValueError("Evaluation requires explicit --splits; use validation for development")
        saved = torch.load(args.evaluate, map_location="cpu", weights_only=True)
        validate_checkpoint(saved, classes, report, plan_hash, ARCHITECTURE)
        model = challenger(len(classes), pretrained=False).to(device)
        model.load_state_dict(saved["state_dict"])
        for split in args.splits:
            data = Images(root, "external_dev" if split == "field_val" else split, classes)
            manifest = root / f"manifests/{split}.csv"
            if split == "field_val":
                data.rows = field_val
                manifest = root / "adaptation/v1/field_val.csv"
            check_images(root, data.rows)
            result = evaluate(model, DataLoader(data, batch_size=args.batch_size, num_workers=args.workers), device, classes)
            result.update(split=split, checkpoint_sha256=sha256(args.evaluate), manifest_sha256=sha256(manifest))
            write_json(args.evaluate.parent / f"evaluation-{split}.json", result)
            print(json.dumps({"split": split, "samples": result["samples"], "accuracy": result["accuracy"],
                              "macro_f1_observed_classes": result["macro_f1_observed_classes"]}), flush=True)
        return

    if args.splits:
        raise ValueError("--splits is only for explicit checkpoint evaluation")
    config = load_config(root)
    check_data(root, config)
    reference_path = inside(root, config["checkpoint"])
    saved = torch.load(reference_path, map_location="cpu", weights_only=True)
    validate_checkpoint(saved, classes, report, plan_hash, "mobilenet_v3_small")
    if saved.get("source_checkpoint_sha256") != config["baseline_sha256"]:
        raise ValueError("Reference model does not match the configured baseline")
    # Byte-check only the images this experiment consumes; final-test pixels stay unused.
    print("Verifying training and validation image hashes...", flush=True)
    check_images(root, rows["train"] + field_train + rows["val"] + field_val)
    torch.manual_seed(args.seed)
    random.seed(args.seed)
    np.random.seed(args.seed)
    training = Images(root, "train", classes, training=True)
    training.rows = rows["train"] + field_train
    validation = Images(root, "external_dev", classes)
    validation.rows = field_val
    internal = Images(root, "val", classes)
    field_loader = DataLoader(validation, batch_size=args.batch_size, num_workers=args.workers)
    internal_loader = DataLoader(internal, batch_size=args.batch_size, num_workers=args.workers)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    output = root / "models" / ("efficientnet-b0-benchmark-" + stamp)
    output.mkdir(parents=True, exist_ok=False)
    coverage = coverage_report(classes, field_train, field_val)
    write_json(output / "field-coverage.json", coverage)
    print(f"Device: {device}; comparing EfficientNet-B0 against the selected MobileNetV3 checkpoint.\n"
          f"Original train={len(rows['train'])}, field train={len(field_train)}, field validation={len(field_val)}.\n"
          f"Field validation does not cover {len(coverage['missing_field_validation_labels'])} of {len(classes)} labels.", flush=True)
    reference = new_model(len(classes), pretrained=False).to(device)
    reference.load_state_dict(saved["state_dict"])
    reference_field = evaluate(reference, field_loader, device, classes)
    reference_internal = evaluate(reference, internal_loader, device, classes)
    write_json(output / "reference-field-validation.json", reference_field)
    write_json(output / "reference-internal-validation.json", reference_internal)
    print(json.dumps({"reference_field_accuracy": reference_field["accuracy"],
                      "reference_field_macro_f1": reference_field["macro_f1_observed_classes"],
                      "reference_internal_macro_f1": reference_internal["macro_f1_all_model_classes"]}), flush=True)
    del reference, saved
    if device.type == "mps":
        torch.mps.empty_cache()
    model = challenger(len(classes)).to(device)
    optimizer = torch.optim.AdamW([
        {"params": model.features.parameters(), "lr": args.backbone_lr},
        {"params": model.classifier.parameters(), "lr": args.head_lr}
    ], weight_decay=0.0001)
    sampler = WeightedRandomSampler(sampling_weights(training.rows), args.steps_per_epoch * args.batch_size,
                                   replacement=True, generator=torch.Generator().manual_seed(args.seed))
    loader = DataLoader(training, batch_size=args.batch_size, sampler=sampler, num_workers=args.workers)
    criterion = nn.CrossEntropyLoss()
    best_f1, best_accuracy = reference_field["macro_f1_observed_classes"], reference_field["accuracy"]
    stale, selected_epoch, selected_field, selected_internal = 0, None, None, None
    progress_f1 = -1.0
    history = []
    provenance = {"reference_checkpoint_sha256": sha256(reference_path), "adaptation_plan_sha256": plan_hash,
                  "manifest_sha256": report["manifest_sha256"],
                  "code_sha256": {name: sha256(Path(__file__).parent / name)
                                  for name in ("benchmark.py", "train.py", "adapt_data.py", "finetune.py")},
                  "runtime": {"device": str(device), "torch": torch.__version__, "torchvision": version("torchvision")},
                  "settings": {key: value for key, value in vars(args).items() if not isinstance(value, Path)},
                  "preprocessing": "EXIF RGB; resize 256 bilinear; center crop 224; ImageNet normalization",
                  "field_validation_coverage": coverage,
                  "limitations": "Unreviewed v1 labels; development-only selection; confidence uncalibrated. No new field data added."}
    write_json(output / "run.json", {**provenance, "status": "running", "production_ready": False})
    for epoch in range(1, args.epochs + 1):
        start, total_loss = time.monotonic(), 0.0
        warmup = epoch <= args.warmup_epochs
        phase_epoch = max(0, epoch - args.warmup_epochs - 1)
        factor = 0.5 * (1 + math.cos(math.pi * phase_epoch / max(1, args.epochs - args.warmup_epochs)))
        optimizer.param_groups[0]["lr"] = 0.0 if warmup else args.backbone_lr * factor
        optimizer.param_groups[1]["lr"] = args.warmup_lr if warmup else args.head_lr * factor
        train_mode(model, warmup)
        for step, (images, labels) in enumerate(loader, 1):
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(model(images.to(device)), labels.to(device))
            if not torch.isfinite(loss):
                raise ValueError("Non-finite training loss")
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
            optimizer.step()
            total_loss += float(loss.detach().cpu())
            if step % 32 == 0 or step == args.steps_per_epoch:
                print(f"epoch {epoch}/{args.epochs}, step {step}/{args.steps_per_epoch}, loss {total_loss / step:.4f}", flush=True)
        field = evaluate(model, field_loader, device, classes)
        internal_metrics = evaluate(model, internal_loader, device, classes)
        accepted = candidate_is_better(field, internal_metrics, best_f1, best_accuracy,
                                      reference_internal["macro_f1_all_model_classes"], args.max_internal_drop)
        summary = {"epoch": epoch, "phase": "head_warmup" if warmup else "full_backbone_finetune",
                   "train_loss": total_loss / args.steps_per_epoch, "field_val_accuracy": field["accuracy"],
                   "field_val_macro_f1": field["macro_f1_observed_classes"],
                   "internal_val_macro_f1": internal_metrics["macro_f1_all_model_classes"],
                   "accepted": accepted, "seconds": time.monotonic() - start}
        history.append(summary)
        write_json(output / "history.json", history)
        print(json.dumps(summary), flush=True)
        # Allow a new randomly initialized head time to catch up with the reference.
        # Stop on a plateau of its own field F1, not merely on failing the export guard.
        if field["macro_f1_observed_classes"] > progress_f1 + 0.002:
            progress_f1, stale = field["macro_f1_observed_classes"], 0
        elif not warmup:
            stale += 1
        if accepted:
            best_f1, best_accuracy = field["macro_f1_observed_classes"], field["accuracy"]
            selected_epoch, selected_field, selected_internal = epoch, field, internal_metrics
            checkpoint = {"architecture": ARCHITECTURE, "classes": classes,
                          "state_dict": {key: value.detach().cpu().clone() for key, value in model.state_dict().items()},
                          "input_size": 224, "mean": MEAN, "std": STD, "resize_interpolation": "bilinear",
                          "epoch": epoch, "seed": args.seed, "training_mode": "efficientnet_field_benchmark",
                          "pretrained_weights": "IMAGENET1K_V1", "manifest_sha256": report["manifest_sha256"],
                          "adaptation_plan_sha256": plan_hash, "reference_checkpoint_sha256": sha256(reference_path)}
            temporary = output / "best.pt.tmp"
            torch.save(checkpoint, temporary)
            temporary.replace(output / "best.pt")
            write_json(output / "field-validation.json", field)
            write_json(output / "internal-validation.json", internal_metrics)
            del checkpoint
        if not warmup and stale >= args.patience:
            break
    run = {**provenance, "status": "candidate_selected" if selected_epoch else "no_improving_candidate",
           "selected_epoch": selected_epoch, "reference_field_accuracy": reference_field["accuracy"],
           "reference_field_macro_f1": reference_field["macro_f1_observed_classes"],
           "selected_field_accuracy": selected_field["accuracy"] if selected_field else None,
           "selected_field_macro_f1": selected_field["macro_f1_observed_classes"] if selected_field else None,
           "best_observed_field_macro_f1": progress_f1,
           "selected_internal_macro_f1": selected_internal["macro_f1_all_model_classes"] if selected_internal else None,
           "development_accuracy_target": 0.90,
           "development_accuracy_target_met": bool(selected_field and selected_field["accuracy"] >= 0.90),
           "final_tests_evaluated": False, "production_ready": False, "project_checkpoint_changed": False}
    write_json(output / "run.json", run)
    print(json.dumps({key: run[key] for key in ("status", "selected_epoch", "selected_field_accuracy",
                     "development_accuracy_target_met", "production_ready")}), flush=True)
    print(f"Reports: {output}\nThe existing project model is unchanged. No production accuracy is established.", flush=True)
    return output


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "AI-Crop-Data")
    parser.add_argument("--epochs", type=int, default=24)
    parser.add_argument("--warmup-epochs", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--steps-per-epoch", type=int, default=256)
    parser.add_argument("--patience", type=int, default=8)
    parser.add_argument("--backbone-lr", type=float, default=0.00002)
    parser.add_argument("--head-lr", type=float, default=0.0002)
    parser.add_argument("--warmup-lr", type=float, default=0.001)
    parser.add_argument("--max-internal-drop", type=float, default=0.03)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    parser.add_argument("--evaluate", type=Path)
    parser.add_argument("--splits", nargs="+", choices=["field_val", "val", "test", "external_test"])
    args = parser.parse_args()
    if min(args.epochs, args.batch_size, args.steps_per_epoch, args.patience, args.threads) < 1 or args.workers < 0:
        parser.error("Invalid iteration or worker counts")
    if not 0 <= args.warmup_epochs < args.epochs:
        parser.error("Warmup epochs must be nonnegative and less than total epochs")
    if min(args.backbone_lr, args.head_lr, args.warmup_lr) <= 0 or not 0 <= args.max_internal_drop < 1:
        parser.error("Invalid learning rates or internal-validation guard")
    return args


if __name__ == "__main__":
    main(arguments())
