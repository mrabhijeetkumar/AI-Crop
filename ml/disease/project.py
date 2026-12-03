"""Run the disease tools from the original website folder after consolidation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import webbrowser

ROOT = Path(__file__).resolve().parents[2]
FIELD_CHECKPOINT = "models/field-adapt-20261128T220519.068803Z/best.pt"
FIELD_SHA256 = "0fc49b0d4d6520d5cb5ec935cfcefd6c4026395340a80a06091dadf32d0f10a0"
BASELINE_CHECKPOINT = "models/mobilenetv3-20261128T212404.876403Z/best.pt"
BASELINE_SHA256 = "7cd16dfc402f2a1a8e1196390c99fb4f9b46008a3a862340648be4c0f515127e"


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes the data directory: {relative}")
    return path


def default_config():
    # These are the user's selected runs, not a search for the newest directory.
    return {"version": 1, "checkpoint": FIELD_CHECKPOINT,
            "checkpoint_sha256": FIELD_SHA256, "baseline": BASELINE_CHECKPOINT,
            "baseline_sha256": BASELINE_SHA256}


def load_config(data):
    path = data / "project.json"
    config = json.loads(path.read_text()) if path.exists() else default_config()
    if config.get("version") != 1:
        raise ValueError("Unsupported disease project configuration")
    return config


def check_data(data, config):
    """Verify portable manifests and both selected checkpoints without inference."""
    report = json.loads((data / "reports/preparation.json").read_text())
    for name, expected in report["manifest_sha256"].items():
        if digest(inside(data, "manifests/" + name)) != expected:
            raise ValueError(f"Original manifest changed: {name}")
    plan = json.loads((data / "adaptation/v1/plan.json").read_text())
    if plan["original_manifest_sha256"] != report["manifest_sha256"]:
        raise ValueError("Adaptation plan belongs to different original manifests")
    for name, expected in plan["files_sha256"].items():
        if digest(inside(data, "adaptation/v1/" + name)) != expected:
            raise ValueError(f"Adaptation manifest changed: {name}")
    for key in ("checkpoint", "baseline"):
        if digest(inside(data, config[key])) != config[key + "_sha256"]:
            raise ValueError(f"Selected {key} hash differs from project configuration")
    return report, plan


def check_runtime(data, config):
    import torch
    from train import MEAN, STD, device_for, new_model

    report, plan = check_data(data, config)
    classes = json.loads((data / "manifests/classes.json").read_text())
    saved = torch.load(inside(data, config["checkpoint"]), map_location="cpu", weights_only=True)
    if (saved.get("architecture") != "mobilenet_v3_small" or saved["classes"] != classes
            or saved.get("input_size") != 224 or saved.get("mean") != MEAN
            or saved.get("std") != STD or saved["manifest_sha256"] != report["manifest_sha256"]
            or saved.get("adaptation_plan_sha256") != digest(data / "adaptation/v1/plan.json")
            or saved.get("source_checkpoint_sha256") != config["baseline_sha256"]):
        raise ValueError("Checkpoint architecture, preprocessing or data provenance does not match")
    torch.set_num_threads(2)
    device = device_for("auto")
    model = new_model(len(classes), pretrained=False).to(device).eval()
    model.load_state_dict(saved["state_dict"], strict=True)
    with torch.inference_mode():
        output = model(torch.zeros(1, 3, 224, 224, device=device))
    if output.shape != (1, len(classes)) or not torch.isfinite(output).all():
        raise ValueError("Checkpoint forward pass failed")
    result = {"status": "passed", "kind": "runtime_check_only", "data_directory": str(data),
              "checkpoint": str(inside(data, config["checkpoint"])), "classes": len(classes),
              "device": str(device), "torch": torch.__version__, "adaptation_counts": plan["counts"],
              "manifest_and_checkpoint_hashes": "verified", "training_performed": False,
              "test_sets_evaluated": False, "accuracy": None,
              "website_checkpoint_integration": False}
    print(json.dumps(result, indent=2), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "review", "audit", "train", "finetune", "benchmark", "evaluate"])
    parser.add_argument("--data-dir", type=Path, default=ROOT / "AI-Crop-Data")
    parser.add_argument("--epochs", type=int, help="Default: 24 for benchmark, 12 otherwise")
    parser.add_argument("--batch-size", type=int, help="Default: 8 for benchmark, 16 otherwise")
    # There is deliberately no automatic test evaluation in setup or the VS Code tasks.
    parser.add_argument("--splits", nargs="+", choices=["test", "external_test", "val"])
    args = parser.parse_args()
    if args.epochs is None:
        args.epochs = 24 if args.action == "benchmark" else 12
    if args.batch_size is None:
        args.batch_size = 8 if args.action == "benchmark" else 16
    if args.epochs < 1 or args.batch_size < 1:
        parser.error("Epochs and batch size must be positive")
    data = args.data_dir.expanduser().resolve()
    config = load_config(data)
    if args.action == "check":
        check_runtime(data, config)
        return
    if args.action == "review":
        review = data / "reviews/dataset-review-2026-11-30/AI-Crop-Dataset-Review.html"
        if not review.exists():
            review = inside(data, config["checkpoint"]).parent / "validation-audit/review.html"
        if not review.is_file():
            raise ValueError("Review page missing. Run the audit action to generate it.")
        print(f"Opening {review}", flush=True)
        webbrowser.open(review.as_uri())
        return
    check_data(data, config)
    common = ["--data-dir", str(data), "--batch-size", str(args.batch_size)]
    if args.action == "audit":
        command = ["audit_validation.py", *common, "--checkpoint", str(inside(data, config["checkpoint"])), "--open"]
    elif args.action == "benchmark":
        command = ["benchmark.py", *common, "--epochs", str(args.epochs)]
    elif args.action == "train":
        command = ["train.py", *common, "--epochs", str(args.epochs)]
    elif args.action == "finetune":
        command = ["finetune.py", *common, "--epochs", str(args.epochs),
                   "--init-checkpoint", str(inside(data, config["baseline"]))]
    else:
        if not args.splits:
            parser.error("Evaluate requires explicit --splits; do not repeatedly tune on final tests")
        command = ["train.py", *common, "--evaluate", str(inside(data, config["checkpoint"])), "--splits", *args.splits]
    executable = [sys.executable, "-u", str(ROOT / "ml/disease" / command[0]), *command[1:]]
    if sys.platform == "darwin":
        executable = ["caffeinate", "-i", *executable]
    environment = {**os.environ, "TORCH_HOME": str(data / "cache/torch")}
    subprocess.run(executable, check=True, cwd=ROOT, env=environment)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Disease project: {error}") from error
