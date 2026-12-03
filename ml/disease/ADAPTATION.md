# Field adaptation after the baseline evaluation

The user ran the baseline on their Mac. Reported internal-test accuracy was
91.78% (4,841 images), external-test accuracy 29.41% (85 images), and external
development accuracy 25.30% (917 images). These are user-supplied measurements;
the trained checkpoint has not been transferred to the connected workspace.

The 917-image development report gives 232 correct predictions. The model predicts
`Tomato___Late_blight` 492 times, with only 92 correct: 400 false positives. Its
92% recall for this one label therefore does not mean reliable diagnosis.

| Development label | Correct / support | Predicted as tomato late blight |
| --- | ---: | ---: |
| Potato early blight | 16 / 106 | 60 |
| Potato late blight | 12 / 95 | 73 |
| Tomato bacterial spot | 0 / 101 | 60 |
| Tomato leaf mold | 2 / 85 | 63 |
| Tomato mosaic virus | 0 / 44 | 33 |

Observed-class macro-F1 is 0.1876 across 11 represented labels. All-model-class
macro-F1 is 0.1214 because six of the 17 labels have zero support here; those
zero-support entries cannot establish real-world performance for those classes.
ECE is 0.592: confidence is poorly calibrated. It is not an accuracy or an average
confidence value. The two spider-mite examples are insufficient for a reliable
field-class estimate. Baseline checkpoint SHA-256, as supplied by the user:
`7cd16dfc402f2a1a8e1196390c99fb4f9b46008a3a862340648be4c0f515127e`.

Domain shift is a plausible explanation. The frozen backbone, possible label
noise and preprocessing effects also need review; aggregate scores cannot prove
which one caused the failures. Expert inspection of the images/labels is still
needed before making a farmer-facing diagnosis claim.

## Prepare a separate development experiment

From the setup checkout, using the already installed environment and datasets:

```bash
.venv-disease/bin/python ml/disease/adapt_data.py --data-dir ../AI-Crop-Data
```

This reuses the original manifests; it does not download data or overwrite them.
It verifies source image hashes and computes 64-bit DCT perceptual hashes. It
then groups near copies within PlantDoc's 917-image development pool, using a
fixed Hamming-distance threshold of four bits plus original case-alias names.
Mixed-label groups and groups similar to any original training, validation or
test image are quarantined. Test pixels are inspected only for duplicate
exclusion; test predictions/scores are never used to build or select the model.

Remaining groups are split per label into approximately 80% training and 20%
validation with seed 42. Labels with fewer than five independent groups are
quarantined. Actual usable counts are determined by the audit, not hardcoded.

Files are saved under `AI-Crop-Data/adaptation/v1/`:

- `field_train.csv`, `field_val.csv`: the new development subsets.
- `quarantined.csv`: excluded rows and explicit reasons for review.
- `plan.json`: counts, fingerprints, represented labels and limitations.

Perceptual matches are conservative similarity heuristics, not verified common
photo/farm IDs. Some matches may be false positives and some differently cropped
copies may be missed. This audit does not establish complete leakage freedom.
The original 917-image `external_dev` pool must now be treated as development
material, never as an independent test. Review `quarantined.csv` and source labels
before expanding scope or deployment. No automatic relabelling is performed.

## Fine-tune from the saved baseline

```bash
.venv-disease/bin/python -u ml/disease/finetune.py \
  --data-dir ../AI-Crop-Data \
  --init-checkpoint ../AI-Crop-Data/models/BASELINE_RUN/best.pt \
  --epochs 12 --batch-size 16
```

Replace `BASELINE_RUN` with the existing baseline directory. The baseline is never
overwritten. New outputs go into a unique `models/field-adapt-.../` directory.

The experiment starts with the already trained baseline, then unfreezes the last
three MobileNetV3 feature blocks and classifier. Backbone/head learning rates
start at 0.00002/0.0002, with cosine decay, gradient clipping and frozen BatchNorm
running statistics. Sampling gives equal expected weight to the two data sources
and to each class within a source; the loss is not class-weighted a second time.
Each epoch samples 128 batches with replacement, rather than visiting every image
exactly once. Defaults are experimental settings, not claimed optimal settings.

Both the unchanged baseline and each candidate are evaluated on the **same** new
field-validation subset and original PlantVillage validation subset. A candidate
is saved only when field macro-F1 improves by more than 0.002 and original internal
validation macro-F1 stays within 0.03 of baseline. This is an explicit regression
guard, not a production acceptance criterion. Early stopping uses four consecutive
epochs without an eligible improvement.

Watch `field_val_macro_f1`, `internal_val_macro_f1` and `accepted` in the output.
If no candidate passes, the run says `no_improving_candidate` and does not export
a new `best.pt`. Do not represent this as successful accuracy improvement.

Validation JSONs include per-class metrics and confusion matrices; `history.json`
and `run.json` preserve settings and model-selection results. The original 917-
image score cannot be compared directly with a score on a smaller validation
subset; use the baseline measured on that exact subset in the same run.

Final test sets are not evaluated automatically. After fixing the configuration
using development validation, an accepted checkpoint can use the original
`train.py --evaluate PATH --splits test external_test` command. Do not iterate
settings against final-test results. The 85-image external test still covers only
10 disease labels; it cannot certify all 17 model classes or all-India deployment.

Calibration, rejection of unknown/non-leaf images, more independent field/healthy
examples, expert label review and website integration are still pending. An LLM
explanation must not present these experimental model confidences as certainty.

The fine-tuning approach follows the distinction between frozen feature extraction
and trainable pretrained layers in the [official PyTorch transfer-learning
tutorial](https://docs.pytorch.org/tutorials/beginner/transfer_learning_tutorial.html).

## Verification of the implementation

Seventeen tests passed in the connected Linux CPU environment with the pinned
dependencies. They cover baseline preparation, case collisions, duplicate groups,
protected-image exclusion, rare-class handling, deterministic splits, sampling
balance, the validation guard, selected feature updates and frozen BatchNorm
statistics. A synthetic integration fixture exercises a real optimizer update,
candidate checkpoint save/reload and avoidance of test metrics; candidate export
is forced only inside that fixture to test that branch of the software.

Compilation and whitespace checks passed. These are software checks, not evidence
that the new method improves the user's model. Full-data grouping and fine-tuning
must run where the original images and baseline checkpoint are available.

## Follow-up results and image review

The user subsequently completed the Mac run: 705 field-training images, 174
field-validation images and 38 quarantined. The selected epoch-8 candidate raised
accuracy on the same 174 validation images from 24.71% to 51.72%, and observed
macro-F1 from 0.1917 to 0.5151. Reported final external-test accuracy was 52.94%
on 85 images. These are user-supplied results, not a production acceptance claim.
See [VALIDATION-AUDIT.md](VALIDATION-AUDIT.md) for the full comparison, remaining
class/crop errors and the development-only visual audit command.
