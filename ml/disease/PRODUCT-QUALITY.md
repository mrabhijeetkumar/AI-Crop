# Improving field accuracy for a public/commercial product

The user's target is at least 90% accuracy on new field images. The current
selected model achieved 92.91% on the internal PlantVillage test and 52.94% on
85 external images. Its 174-image field-development accuracy is 51.72%.
The higher internal score does not satisfy the field requirement.

Update from the user's EfficientNet-B0 run: **63.79% (111/174)** on the same field
development subset, observed-class macro-F1 **0.6304**. Maize: 31/34, potato: 13/37,
tomato: 67/103. Seven labels still lack field train/validation examples. This is
not a new independent product test, and the website still uses its existing route.
The next step is [targeted potato field-data verification](FIELD-ACQUISITION.md),
followed by image/group/label audit. The user has downloaded the three ZIPs;
archive verification, curation and training integration are separate steps.

This is an experimental model, not an approved product model. The 90% requirement
is a goal, not a promised result from a model name, number of epochs, dataset size,
or a softmax confidence threshold.

## Reproducing the EfficientNet-B0 experiment

From the original website folder after updating/consolidating the new code:

```bash
cd "$HOME/Downloads/AI Crop Profit"
.venv-disease/bin/python -u ml/disease/project.py benchmark
```

Alternatively choose **5** in `bash AI-Crop-Start.command`, or the new EfficientNet
VS Code task. The wrapper uses `caffeinate -i` on Mac. On a Mac with limited memory,
stop the website server and close heavy apps before training. If batch 8 runs out
of memory, use `--batch-size 4`; this halves sampled examples per epoch at the same
step count, so record it as a different experiment.

- Start with official torchvision ImageNet EfficientNet-B0 weights. Three epochs
  warm up the new 17-class head; subsequent epochs fine-tune all feature blocks.
- Defaults: up to 24 epochs, batch 8, 256 sampled batches per epoch, early stopping
  after eight field-F1 plateau epochs following warmup. The dataset is reused;
  only pretrained weights may download to `AI-Crop-Data/cache/torch`.
- Balance source/class sampling; preserve center-crop evaluation and the existing
  grouped train/validation split. BatchNorm running statistics remain frozen.
- Re-evaluate the unchanged selected MobileNet on the same field/internal validation
  subsets. Export a candidate only when field macro-F1 improves by more than 0.002,
  field accuracy does not regress from the best accepted score, and internal
  macro-F1 drops by no more than 0.03 from the reference.
- Keep original weights, manifests, review decisions and `project.json` unchanged.
  The experiment does not change the website or select a deployment model.
- No crop-label oracle, confidence filtering, new field images, or final-test
  inference during training. This is an architecture-and-training-recipe
  comparison, not an architecture-only ablation or a fresh independent benchmark.

The output is a new `AI-Crop-Data/models/efficientnet-b0-benchmark-TIMESTAMP/` folder:

| File | Meaning |
| --- | --- |
| `reference-field-validation.json` | Current selected model, same development subset |
| `reference-internal-validation.json` | Current selected model, same internal validation |
| `field-coverage.json` | Per-class field train/validation counts and missing labels |
| `history.json` | Every epoch's real measurements and acceptance decision |
| `best.pt` | New candidate, only if the selection guard passes |
| `field-validation.json`, `internal-validation.json` | Selected candidate's measurements |
| `run.json` | Result, settings, code/data hashes, runtime and limitations |

`development_accuracy_target_met` checks only whether the selected candidate
reaches 90% on this development subset. `production_ready` stays false, even if
that field is true. Existing field validation covers only ten of the seventeen
labels. A candidate that fails to improve exports no `best.pt`; the original
model remains usable. There is no interrupted-run resume in this experiment;
already selected checkpoints/history survive, and another launch starts a new run.

For a saved EfficientNet candidate, use `benchmark.py --evaluate PATH --splits
field_val` (or `val`) for development evaluation. The old `train.py`, `project.py
check` and `audit_validation.py` still target the selected MobileNet. Do not set
an EfficientNet checkpoint in `project.json` until inference/audit integration is
implemented. `test` / `external_test` are explicit evaluation choices, never
automatic model-selection inputs; do not repeatedly use them to tune experiments.

## Data work needed alongside architecture experiments

Only 705 PlantDoc field images currently fit the adaptation model. The existing
review found conflicting labels, comparison panels, illustrations and filename
concerns. A filename concern is not proof of a wrong label. Some flagged images
are currently predicted correctly; removing only model errors would bias results.

1. Apply the same source/expert review criteria to all field training and validation
   images, recording approved decisions in the review ledger. Preserve v1 results;
   build a new version with a reproducible record of all changes.
2. Collect or obtain commercially usable, expert-labelled field images for the
   intended crop/disease scope, including healthy leaves and different disease
   stages, farms, capture sessions, backgrounds and devices. Use
   `field_collection_template.csv` for acquisition metadata.
3. Split by farm/plant/capture session/source-photo group before augmentation.
   Screen exact and perceptual overlap against all reserved evaluation images.
   Images from the same plant or a photo burst must not cross partitions.
4. Plot learning curves as independent training groups grow. There is no fixed
   image count that guarantees 90%. Capture missing classes rather than counting
   augmented copies as new field evidence.
5. Keep a new, expert-reviewed target-market field test reserved before further
   tuning. Assess all declared classes, per-class recall, macro-F1, uncertainty
   intervals, unknown/unsupported images and confident errors. The already viewed
   85-image external test is insufficient to certify a commercial product.

When a system abstains on uncertain inputs, report both accuracy on accepted
predictions and coverage (the fraction accepted), plus all-input performance.
Do not advertise accepted-only accuracy as overall accuracy. An LLM can explain
supported findings; adding fluent text does not establish disease-classification
accuracy or justify unsupported treatment/dosage recommendations.

## Dataset shortlist checked against the public/commercial goal

The declarations below were checked on source pages on 2026-12-03. They do not
establish label quality, independent field provenance, complete class coverage,
or every underlying image's rights.

| Source | Declared terms and status | Next action |
| --- | --- | --- |
| [FieldPlant, source project v11](https://universe.roboflow.com/plant-disease-detection/fieldplant/dataset/11) | CC BY 4.0; 5,156 object-detection images; listing assigns 100% to train, with no reserved validation/test | Candidate field source. Review exact crop/disease semantics and bounding boxes; group photos before any leaf-crop splits. Do not equate broad symptom labels with a specific pathogen. |
| [Multi-Crop Leaf Disease Dataset v1](https://data.mendeley.com/datasets/z6jp232g5j/1) | CC BY 4.0; uploader describes 6,895 images including corn, potato and tomato | Candidate only. Verify whether photos are original field images or overlap PlantVillage/PlantDoc before mixing them. |
| [PlantWild_v2, author page](https://tqwei05.github.io/PlantWild/access_v2) | CC BY-NC-ND 4.0 | Excluded from this commercial training plan by default because of the declared non-commercial restriction. |

None of these new sources has been downloaded, mapped or merged by the benchmark.
The present run tests whether a different model/training recipe helps on the
existing fixed development split. It cannot replace the data work or guarantee
90% on a public product's inputs.

Official model implementation: [torchvision EfficientNet-B0](https://docs.pytorch.org/vision/stable/models/generated/torchvision.models.efficientnet_b0.html).

## Software verification

69 Python tests pass in the connected Linux workspace. The benchmark tests perform
real warmup/full-backbone updates and export/reload using synthetic data and
random initial weights (to avoid a network dependency in tests). They check the
acceptance guard, missing-class reporting, no-improvement behavior, reference
preservation and exclusion of test images from training/evaluation during fitting.
These are software checks, not measurements of EfficientNet's field accuracy.
Full training has now run on the user's Mac; the supplied field report is
summarized above. No EfficientNet final-test result has been supplied.

The 13 acquisition tests cover offline reuse of manual downloads, size/checksum
failure, resumed/ignored HTTP ranges, truncated responses, source/license changes,
unsafe ZIP paths, symlinks, read-only preview and preservation of existing models
and split files. The project-organizer tests cover move previews, checksum-based
identification, rollback, review import and protection of unrelated files. The
health checker tests exercise safe API reporting, no redirects, missing images,
private logs, timeouts and EfficientNet checkpoint loading without prediction.
All acquisition/organizer tests use synthetic archives, not the actual potato
images.
