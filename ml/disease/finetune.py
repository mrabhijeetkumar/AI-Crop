"""Experimental field adaptation with a frozen baseline and validation guard.

Only original PlantVillage training images and the new field_train subset fit
weights. No final-test evaluation is performed by this program.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import time

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader, WeightedRandomSampler

from adapt_data import original_data, read_csv, validate_plan
from prepare import assert_separation, sha256, write_json
from train import Images, device_for, evaluate, new_model


def sampling_weights(rows):
    counts = Counter((row["source"], row["label"]) for row in rows)
    labels = defaultdict(set)
    for source, label in counts:
        labels[source].add(label)
    # Equal expected mass per source and per class within each source.
    return [1.0 / (len(labels) * len(labels[row["source"]]) * counts[row["source"], row["label"]]) for row in rows]


def configure_trainable_layers(model, blocks=3):
    if not 1 <= blocks <= len(model.features):
        raise ValueError("Invalid count of trainable feature blocks")
    model.requires_grad_(False)
    model.classifier.requires_grad_(True)
    for layer in list(model.features.children())[-blocks:]:
        layer.requires_grad_(True)
    return [p for p in model.features.parameters() if p.requires_grad]


def candidate_is_better(field_f1, internal_f1, best_field_f1, baseline_internal_f1, max_drop=0.03, min_gain=0.002):
    return field_f1 > best_field_f1 + min_gain and internal_f1 >= baseline_internal_f1 - max_drop


def main(args):
    root = args.data_dir.expanduser().resolve()
    original_report, rows = original_data(root)
    plan = validate_plan(root)
    if not plan["ready"]:
        raise ValueError("Adaptation plan lacks sufficient independent validation groups")
    field_train = read_csv(root / "adaptation/v1/field_train.csv")
    field_val = read_csv(root / "adaptation/v1/field_val.csv")
    assert_separation(rows["train"] + rows["val"] + rows["test"] + rows["external_test"] + field_train + field_val)
    classes = json.loads((root / "manifests/classes.json").read_text())
    checkpoint = torch.load(args.init_checkpoint, map_location="cpu", weights_only=True)
    if checkpoint.get("architecture") != "mobilenet_v3_small" or checkpoint["classes"] != classes:
        raise ValueError("Baseline architecture/classes do not match")
    if checkpoint["manifest_sha256"] != original_report["manifest_sha256"]:
        raise ValueError("Baseline checkpoint uses different original data")
    if checkpoint.get("training_mode") != "frozen_backbone":
        raise ValueError("Start from the original frozen-backbone baseline, not another adaptation run")
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.set_num_threads(args.threads)
    device = device_for(args.device)
    model = new_model(len(classes), pretrained=False).to(device)
    model.load_state_dict(checkpoint["state_dict"])
    train_data = Images(root, "train", classes, training=True)
    train_data.rows = rows["train"] + field_train
    field_data = Images(root, "external_dev", classes)
    field_data.rows = field_val
    internal_data = Images(root, "val", classes)
    field_loader = DataLoader(field_data, batch_size=args.batch_size, num_workers=args.workers)
    internal_loader = DataLoader(internal_data, batch_size=args.batch_size, num_workers=args.workers)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    output = root / "models" / ("field-adapt-" + stamp)
    output.mkdir(parents=True, exist_ok=False)
    print(f"Device: {device}; original train={len(rows['train'])}, field train={len(field_train)}, field validation={len(field_val)}", flush=True)
    print("Evaluating the unchanged baseline on both validation subsets...", flush=True)
    baseline_field = evaluate(model, field_loader, device, classes)
    baseline_internal = evaluate(model, internal_loader, device, classes)
    write_json(output / "baseline-field-validation.json", baseline_field)
    write_json(output / "baseline-internal-validation.json", baseline_internal)
    best_field = baseline_field["macro_f1_observed_classes"]
    original_internal = baseline_internal["macro_f1_all_model_classes"]
    print(json.dumps({"baseline_field_accuracy": baseline_field["accuracy"], "baseline_field_macro_f1": best_field,
                      "baseline_internal_macro_f1": original_internal, "allowed_internal_macro_f1_drop": args.max_internal_drop}), flush=True)
    backbone = configure_trainable_layers(model, args.unfreeze_blocks)
    optimizer = torch.optim.AdamW([
        {"params": backbone, "lr": args.backbone_lr},
        {"params": model.classifier.parameters(), "lr": args.head_lr}
    ], weight_decay=0.01)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs)
    # The sampler already balances classes: do not apply inverse class weights twice.
    criterion = nn.CrossEntropyLoss()
    sampler = WeightedRandomSampler(sampling_weights(train_data.rows), args.steps_per_epoch * args.batch_size,
                                   replacement=True, generator=torch.Generator().manual_seed(args.seed))
    loader = DataLoader(train_data, batch_size=args.batch_size, sampler=sampler, num_workers=args.workers)
    history, stale, selected_epoch = [], 0, None
    for epoch in range(1, args.epochs + 1):
        start, total_loss = time.monotonic(), 0.0
        model.train()
        # eval freezes running BN statistics; selected feature weights still get gradients.
        model.features.eval()
        for step, (images, labels) in enumerate(loader, 1):
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(model(images.to(device)), labels.to(device))
            if not torch.isfinite(loss):
                raise ValueError("Non-finite fine-tuning loss")
            loss.backward()
            nn.utils.clip_grad_norm_([p for p in model.parameters() if p.requires_grad], max_norm=1.0)
            optimizer.step()
            total_loss += float(loss.detach().cpu())
            if step % 32 == 0 or step == args.steps_per_epoch:
                print(f"epoch {epoch}/{args.epochs}, step {step}/{args.steps_per_epoch}, loss {total_loss / step:.4f}", flush=True)
        field_metrics = evaluate(model, field_loader, device, classes)
        internal_metrics = evaluate(model, internal_loader, device, classes)
        field_f1 = field_metrics["macro_f1_observed_classes"]
        internal_f1 = internal_metrics["macro_f1_all_model_classes"]
        accept = candidate_is_better(field_f1, internal_f1, best_field, original_internal, args.max_internal_drop)
        summary = {"epoch": epoch, "train_loss": total_loss / args.steps_per_epoch,
                   "field_val_accuracy": field_metrics["accuracy"], "field_val_macro_f1": field_f1,
                   "internal_val_accuracy": internal_metrics["accuracy"], "internal_val_macro_f1": internal_f1,
                   "accepted": accept, "seconds": time.monotonic() - start}
        history.append(summary)
        write_json(output / "history.json", history)
        print(json.dumps(summary), flush=True)
        if accept:
            best_field, selected_epoch, stale = field_f1, epoch, 0
            candidate = {key: value for key, value in checkpoint.items() if key != "state_dict"}
            candidate.update(state_dict={k: v.detach().cpu().clone() for k, v in model.state_dict().items()},
                             training_mode="partial_field_finetuning", epoch=epoch, seed=args.seed,
                             source_checkpoint_sha256=sha256(args.init_checkpoint),
                             adaptation_plan_sha256=sha256(root / "adaptation/v1/plan.json"),
                             field_val_macro_f1=field_f1, internal_val_macro_f1=internal_f1)
            temporary = output / "best.pt.tmp"
            torch.save(candidate, temporary)
            temporary.replace(output / "best.pt")
            write_json(output / "field-validation.json", field_metrics)
            write_json(output / "internal-validation.json", internal_metrics)
        else:
            stale += 1
        scheduler.step()
        if stale >= args.patience:
            break
    run = {
        "status": "candidate_selected" if selected_epoch is not None else "no_improving_candidate",
        "selected_epoch": selected_epoch, "source_checkpoint_sha256": sha256(args.init_checkpoint),
        "adaptation_plan_sha256": sha256(root / "adaptation/v1/plan.json"),
        "baseline_field_macro_f1": baseline_field["macro_f1_observed_classes"],
        "selected_field_macro_f1": best_field, "baseline_internal_macro_f1": original_internal,
        "settings": {k: v for k, v in vars(args).items() if not isinstance(v, Path)},
        "field_validation_labels": plan["field_validation_labels"], "final_tests_evaluated": False,
        "limitations": "Experimental candidate; development split and labels are not expert/farm-verified. Confidence is not calibrated. Not connected to website."
    }
    write_json(output / "run.json", run)
    print(f"Status: {run['status']}; reports: {output}", flush=True)
    if selected_epoch is not None:
        print(f"Candidate checkpoint: {output / 'best.pt'}; final tests have not been evaluated.", flush=True)
    else:
        print("No new best.pt was exported. The original baseline remains unchanged.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--init-checkpoint", type=Path, required=True)
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--steps-per-epoch", type=int, default=128)
    parser.add_argument("--patience", type=int, default=4)
    parser.add_argument("--unfreeze-blocks", type=int, default=3)
    parser.add_argument("--backbone-lr", type=float, default=0.00002)
    parser.add_argument("--head-lr", type=float, default=0.0002)
    parser.add_argument("--max-internal-drop", type=float, default=0.03)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    args = parser.parse_args()
    if min(args.epochs, args.batch_size, args.steps_per_epoch, args.patience, args.threads) < 1 or args.workers < 0:
        parser.error("Invalid iteration or worker counts")
    if args.backbone_lr <= 0 or args.head_lr <= 0 or not 0 <= args.max_internal_drop < 1:
        parser.error("Invalid learning rates or validation guard")
    main(args)
