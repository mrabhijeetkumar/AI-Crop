"""Development-only visual audit of fixed weights, preprocessing and known crop.

The known-crop comparison uses the CORRECT crop from the dataset label. It is an
oracle/conditional experiment, not autonomous image-only disease accuracy.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
from pathlib import Path
import webbrowser

import numpy as np
from PIL import Image, ImageOps
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
import torch
from torch.utils.data import DataLoader
from torchvision import transforms

from adapt_data import read_csv, validate_plan
from prepare import sha256, write_json
from train import Images, MEAN, STD, device_for, new_model

PREFIXES = {"Corn_(maize)___": "maize", "Potato___": "potato", "Tomato___": "tomato"}
MODE_NAMES = {
    "center_crop_image_only": "Center crop · image only (current)",
    "center_crop_known_crop_oracle": "Center crop · correct crop supplied (oracle)",
    "letterbox_image_only": "Letterbox · image only (experiment)",
    "letterbox_known_crop_oracle": "Letterbox · correct crop supplied (oracle)",
}


def crop_of(label):
    for prefix, crop in PREFIXES.items():
        if label.startswith(prefix):
            return crop
    raise ValueError(f"Unsupported crop label: {label}")


class Letterbox:
    def __init__(self, size=224):
        self.size = size

    def __call__(self, image):
        contained = ImageOps.contain(image.convert("RGB"), (self.size, self.size), Image.Resampling.BILINEAR)
        canvas = Image.new("RGB", (self.size, self.size), tuple(round(value * 255) for value in MEAN))
        canvas.paste(contained, ((self.size - contained.width) // 2, (self.size - contained.height) // 2))
        return canvas


def known_crop_logits(logits, classes, crops):
    """Restrict to supplied crop; never use the disease label to rank diseases."""
    if logits.ndim != 2 or logits.shape != (len(crops), len(classes)):
        raise ValueError("Crop list/logit shape mismatch")
    class_crops = [crop_of(label) for label in classes]
    if any(crop not in class_crops for crop in crops):
        raise ValueError("A supplied crop is unsupported")
    allowed = torch.tensor([[crop == candidate for candidate in class_crops] for crop in crops], device=logits.device)
    return logits.masked_fill(~allowed, float("-inf"))


def metrics(logits, targets, classes):
    probabilities = logits.softmax(dim=1).cpu().numpy()
    actual = targets.cpu().numpy()
    predicted = probabilities.argmax(axis=1)
    confidence = probabilities.max(axis=1)
    correct = actual == predicted
    bins = np.minimum((confidence * 10).astype(int), 9)
    ece = sum(float(mask.mean() * abs(correct[mask].mean() - confidence[mask].mean()))
              for index in range(10) if (mask := bins == index).any())
    labels = list(range(len(classes)))
    observed = sorted(set(actual.tolist()))
    return {
        "samples": len(actual), "accuracy": float(accuracy_score(actual, predicted)),
        "macro_f1_observed_classes": float(f1_score(actual, predicted, labels=observed, average="macro", zero_division=0)),
        "macro_f1_all_model_classes": float(f1_score(actual, predicted, labels=labels, average="macro", zero_division=0)),
        "observed_classes": [classes[index] for index in observed],
        "ece_10_bins_uncalibrated": ece,
        "wrong_crop_predictions": sum(crop_of(classes[a]) != crop_of(classes[p]) for a, p in zip(actual, predicted)),
        "classification_report": classification_report(actual, predicted, labels=labels, target_names=classes, output_dict=True, zero_division=0),
        "confusion_matrix_labels": classes,
        "confusion_matrix": confusion_matrix(actual, predicted, labels=labels).tolist()
    }


@torch.inference_mode()
def predict(model, loader, device):
    model.eval()
    logits, targets = [], []
    for images, labels in loader:
        logits.append(model(images.to(device)).cpu())
        targets.append(labels)
    if not logits:
        raise ValueError("Field validation is empty")
    return torch.cat(logits), torch.cat(targets)


def compact(report):
    return {key: report[key] for key in ("samples", "accuracy", "macro_f1_observed_classes", "ece_10_bins_uncalibrated", "wrong_crop_predictions") if key in report}


def check_images(root, rows):
    for row in rows:
        path = (root / row["path"]).resolve()
        if not path.is_relative_to(root) or sha256(path) != row["sha256"]:
            raise ValueError(f"Image missing, changed or outside data directory: {row['path']}")


def cached_baseline(output, checkpoint, current_report):
    """Use only a cached report associated with this adaptation run and subset.

    Older reports do not contain individual image IDs. Check run provenance and
    class supports; this is not a fresh evaluation of the baseline weights.
    """
    baseline_path, run_path = output / "baseline-field-validation.json", output / "run.json"
    if not baseline_path.exists() or not run_path.exists():
        return None
    cached, run_info = json.loads(baseline_path.read_text()), json.loads(run_path.read_text())
    for key in ("source_checkpoint_sha256", "adaptation_plan_sha256"):
        if not checkpoint.get(key) or run_info.get(key) != checkpoint[key]:
            return None
    classes = current_report["confusion_matrix_labels"]
    same_support = all(cached.get("classification_report", {}).get(label, {}).get("support") == current_report["classification_report"][label]["support"] for label in classes)
    if cached.get("samples") != current_report["samples"] or cached.get("confusion_matrix_labels") != classes or not same_support:
        return None
    return compact(cached)


def create_review(root, output, rows, details, quarantined, summary, max_examples):
    destination = output / "thumbs"
    destination.mkdir(parents=True, exist_ok=True)
    original_view = transforms.Compose([transforms.Resize(256), transforms.CenterCrop(224)])
    records = []
    errors = [item for item in details if item["mode"] == "center_crop_image_only" and not item["correct"]]
    errors.sort(key=lambda item: (not item["wrong_crop"], item["label"], item["path"]))
    by_path = {row["path"]: row for row in rows}
    comparisons = {}
    for item in details:
        comparisons.setdefault(item["path"], []).append(item)
    for item in errors[:max_examples]:
        records.append((by_path[item["path"]], "error", item))
    for row in quarantined:
        # Keep possible final-test neighbors out of the human-facing gallery too.
        if row["reason"] != "similar_to_reserved_validation_or_test_image":
            records.append((row, "quarantine", None))
    cards = []
    for row, kind, item in records:
        path = (root / row["path"]).resolve()
        token = hashlib.sha256(row["path"].encode()).hexdigest()[:24]
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            ImageOps.contain(image, (360, 280)).save(destination / f"{token}-full.jpg", quality=85)
            original_view(image).save(destination / f"{token}-crop.jpg", quality=90)
            Letterbox()(image).save(destination / f"{token}-pad.jpg", quality=90)
        esc = html.escape
        caption = (f"Prediction: {esc(item['prediction'])}<br>Uncalibrated score: {item['score']:.3f}<br>"
                   f"Top 3: {esc(item['top3'])}") if item else f"Review flag: {esc(row['reason'])}<br>Group: {esc(row.get('group', ''))}"
        alternatives = ""
        if item:
            alternatives = "<details><summary>Compare predictions for this image</summary><ul>" + "".join(
                f"<li>{esc(MODE_NAMES[other['mode']])}: {esc(other['prediction'])} (score {other['score']:.3f})</li>"
                for other in comparisons[row["path"]]) + "</ul></details>"
        cards.append(f'''<article class="card" data-crop="{crop_of(row['label'])}" data-kind="{kind}">
<div class="tag">{kind}</div><h3>{esc(row['label'])}</h3>
<div class="images"><figure><img loading="lazy" src="thumbs/{token}-full.jpg" alt="Full source image"><figcaption>Full image</figcaption></figure>
<figure><img loading="lazy" src="thumbs/{token}-crop.jpg" alt="Current center crop"><figcaption>Current model crop</figcaption></figure>
<figure><img loading="lazy" src="thumbs/{token}-pad.jpg" alt="Full image with padding"><figcaption>Letterbox comparison</figcaption></figure></div>
<p>{caption}</p>{alternatives}<details><summary>Source path and label</summary><p>Dataset label: {esc(row['label'])}</p><code>{esc(row['path'])}</code></details></article>''')
    table = "".join(f"<tr><td>{html.escape(MODE_NAMES[mode])}</td><td>{value['accuracy']:.2%}</td><td>{value['macro_f1_observed_classes']:.4f}</td><td>{value['wrong_crop_predictions']}</td></tr>"
                    for mode, value in summary["variants"].items())
    template = (Path(__file__).parent / "review_template.html").read_text()
    rendered = template.replace("__TABLE_ROWS__", table).replace("__CARDS__", "\n".join(cards))
    rendered = rendered.replace("__SAMPLES__", str(len(rows))).replace("__SHOWN_ERRORS__", str(min(len(errors), max_examples)))
    (output / "review.html").write_text(rendered)


def run(args):
    root = args.data_dir.expanduser().resolve()
    checkpoint_path = args.checkpoint.expanduser().resolve()
    plan = validate_plan(root)
    rows = read_csv(root / "adaptation/v1/field_val.csv")
    quarantined = read_csv(root / "adaptation/v1/quarantined.csv")
    visible_quarantine = [row for row in quarantined if row["reason"] != "similar_to_reserved_validation_or_test_image"]
    check_images(root, rows + visible_quarantine)
    classes = json.loads((root / "manifests/classes.json").read_text())
    checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    if checkpoint.get("architecture") != "mobilenet_v3_small" or checkpoint["classes"] != classes:
        raise ValueError("Checkpoint architecture/classes mismatch")
    if checkpoint.get("training_mode") != "partial_field_finetuning":
        raise ValueError("Use the selected field-adaptation checkpoint")
    if checkpoint.get("input_size") != 224 or checkpoint.get("mean") != MEAN or checkpoint.get("std") != STD:
        raise ValueError("Checkpoint preprocessing differs from this audit's supported default")
    if checkpoint.get("adaptation_plan_sha256") != sha256(root / "adaptation/v1/plan.json"):
        raise ValueError("Checkpoint was selected using a different field-validation plan")
    if checkpoint["manifest_sha256"] != plan["original_manifest_sha256"]:
        raise ValueError("Original manifest fingerprints do not match checkpoint")
    torch.set_num_threads(args.threads)
    device = device_for(args.device)
    model = new_model(len(classes), pretrained=False).to(device)
    model.load_state_dict(checkpoint["state_dict"])
    model.eval()
    output = checkpoint_path.parent / "validation-audit"
    output.mkdir(parents=True, exist_ok=True)
    reports, details = {}, []
    crops = [crop_of(row["label"]) for row in rows]
    print(f"Auditing {len(rows)} development-validation images on {device}; no fitting or final-test inference.", flush=True)
    for mode in ("center_crop", "letterbox"):
        data = Images(root, "external_dev", classes)
        data.rows = rows
        if mode == "letterbox":
            data.transform = transforms.Compose([Letterbox(), transforms.ToTensor(), transforms.Normalize(MEAN, STD)])
        logits, targets = predict(model, DataLoader(data, batch_size=args.batch_size, num_workers=0), device)
        for variant, values in ((f"{mode}_image_only", logits), (f"{mode}_known_crop_oracle", known_crop_logits(logits, classes, crops))):
            reports[variant] = metrics(values, targets, classes)
            probabilities = values.softmax(dim=1)
            for index, row in enumerate(rows):
                scores, indices = probabilities[index].topk(min(3, len(classes)))
                predicted = int(probabilities[index].argmax())
                prediction = classes[predicted]
                details.append({"path": row["path"], "label": row["label"], "mode": variant,
                    "prediction": prediction, "score": float(probabilities[index, predicted]), "correct": prediction == row["label"],
                    "wrong_crop": crop_of(prediction) != crops[index],
                    "top3": "; ".join(f"{classes[int(i)]}: {float(s):.3f}" for s, i in zip(scores, indices) if float(s) > 0)})
        print(f"Completed {mode}", flush=True)
    baseline = cached_baseline(checkpoint_path.parent, checkpoint, reports["center_crop_image_only"])
    summary = {
        "samples": len(rows), "checkpoint_sha256": sha256(checkpoint_path),
        "field_validation_manifest_sha256": sha256(root / "adaptation/v1/field_val.csv"),
        "cached_same_subset_baseline": baseline,
        "baseline_provenance": "Cached report from the adaptation run, checked against run source/plan hashes and per-class supports; baseline weights were not re-evaluated.",
        "variants": {mode: compact(report) for mode, report in reports.items()},
        "known_crop_assumption": "Correct crop is derived from the dataset label. Oracle/conditional analysis only; not image-only accuracy or proof that users select the right crop.",
        "confidence": "All scores are uncalibrated, including scores renormalized within a crop.",
        "final_test_inference": False, "training_performed": False,
        "preprocessing": "Center crop is the checkpoint's trained/evaluated default. Letterbox is an unselected development comparison, not a deployed change."
    }
    write_json(output / "summary.json", summary)
    write_json(output / "metrics.json", reports)
    with (output / "predictions.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(details[0]))
        writer.writeheader()
        writer.writerows(details)
    create_review(root, output, rows, details, visible_quarantine, summary, args.max_examples)
    print(json.dumps(summary, indent=2), flush=True)
    print(f"Review page: {output / 'review.html'}", flush=True)
    print(f"Share summary: {output / 'summary.json'}", flush=True)
    if args.open:
        webbrowser.open((output / "review.html").as_uri())
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--max-examples", type=int, default=48)
    parser.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    parser.add_argument("--open", action="store_true", help="Open the generated local review page in your browser")
    args = parser.parse_args()
    if min(args.batch_size, args.threads, args.max_examples) < 1:
        parser.error("Batch size, thread count and example limit must be positive")
    run(args)
