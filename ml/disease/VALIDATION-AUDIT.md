# Review the selected field model before another experiment

The user supplied the following results from their Mac MPS run. The connected
workspace has not independently evaluated their trained checkpoint.

| Subset | Images | Baseline accuracy | Selected candidate accuracy | Baseline observed-class macro-F1 | Candidate observed-class macro-F1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Same field validation | 174 | 24.71% (43 correct) | 51.72% (90 correct) | 0.1917 | 0.5151 |
| Internal test | 4,841 | 91.78% | 92.91% | 0.9006 | 0.9154 |
| External test | 85 | 29.41% (25 correct) | 52.94% (45 correct) | 0.2356 | 0.5216 |

The adaptation plan retained 705 field-training and 174 field-validation images,
and quarantined 38. Epoch 8 was selected by validation macro-F1 with the internal
regression guard; the final epoch is not automatically the selected checkpoint.
The 85-image external result still contains 40 errors and cannot establish
product readiness. Further development must use validation data, not repeatedly
select settings against this already inspected test set. A fresh independent
field test will be needed to assess the final product.

## What the 174-image confusion matrix reveals

There are 84 incorrect predictions, including **27 predictions of a different
crop**. Of the 37 potato images, 16 are classified as tomato diseases. Eleven
tomato images are classified as potato diseases. Supplying the crop can remove
impossible crop choices, but does not guarantee the remaining disease is correct.

| Label | Correct / support | F1 |
| --- | ---: | ---: |
| Maize gray leaf spot | 10 / 13 | 0.7407 |
| Maize common rust | 17 / 21 | 0.8500 |
| Potato early blight | 7 / 19 | 0.4375 |
| Potato late blight | 6 / 18 | 0.3243 |
| Tomato bacterial spot | 7 / 19 | 0.3889 |
| Tomato early blight | 2 / 14 | 0.1333 |
| Tomato late blight | 8 / 18 | 0.4211 |
| Tomato leaf mold | 10 / 17 | 0.6061 |
| Tomato Septoria leaf spot | 16 / 26 | 0.6400 |
| Tomato mosaic virus | 7 / 9 | 0.6087 |

Only ten of the seventeen model labels have support here. Entries with zero
support are unevaluated on this subset; their zero-valued F1 entries do not mean
that the model was tested and failed on those diseases. All-model-class macro-F1
is 0.3030; observed-class macro-F1 is 0.5151.

Candidate ECE is 0.1770 and remains uncalibrated. The old ECE of 0.592 was measured
on a different 917-image pool, so that pair alone is not a controlled calibration
comparison. Use the cached baseline from this same adaptation run/subset.

## Run a visual development audit

Use the existing environment, images, immutable adaptation plan and selected
checkpoint. No packages or datasets need downloading, and no training occurs.
From the setup checkout:

```bash
.venv-disease/bin/python -u ml/disease/audit_validation.py \
  --data-dir ../AI-Crop-Data \
  --checkpoint ../AI-Crop-Data/models/field-adapt-20261128T220519.068803Z/best.pt \
  --batch-size 16 --open
```

The command above names this user's selected run; substitute your own candidate
path for another run. MPS/CUDA/CPU selection follows the existing trainer. Use
`--device cpu` if needed. `--open` opens a local HTML report in the default browser;
the printed path also works if automatic browser opening is unavailable.

The audit verifies image/manifest/checkpoint provenance, loads the saved weights
without downloading a pretrained backbone, and runs inference only on
`adaptation/v1/field_val.csv`.

| Mode | Input | Meaning |
| --- | --- | --- |
| Center crop, image only | Existing resize + center crop | Repeats the selected checkpoint's validation preprocessing |
| Center crop, known crop oracle | Same image plus correct crop | Conditional experiment that removes other crops from output choices |
| Letterbox, image only | Whole frame resized with padding | Unselected preprocessing experiment; disease detail may become smaller |
| Letterbox, known crop oracle | Padded frame plus correct crop | Same conditional crop restriction with the alternate image view |

The oracle gets the correct **crop** from the dataset label, not the disease.
It therefore cannot be described as autonomous image-only accuracy. A product
using user-selected crops would need an independent evaluation of that complete
flow, including wrong crop selections and unknown inputs. Masking other crops
renormalizes softmax scores; those scores are also uncalibrated.

The current [torchvision CenterCrop](https://docs.pytorch.org/vision/stable/generated/torchvision.transforms.CenterCrop.html)
retains the center of the resized frame. The comparison uses aspect-preserving
letterboxing with padding in the normalization mean color. Neither framing is
assumed superior; the audit does not change inference preprocessing or select a
replacement checkpoint.

Outputs are saved beside the checkpoint in `validation-audit/`:

- `summary.json`: the four compact comparisons and, when provenance matches,
  cached baseline accuracy/F1/ECE from the same adaptation run. The baseline
  report lacks individual image IDs; run source/plan hashes, counts and class
  supports are checked. This is not a fresh evaluation of baseline weights.
- `metrics.json`: complete class reports and confusion matrices for each mode.
- `predictions.csv`: all validation images, four modes, scores and top-three labels.
- `review.html` and `thumbs/`: local review gallery with crop/status filters,
  full frame, actual center crop and padded frame side by side. Expand a card to
  compare its predictions across modes.

By default the gallery shows up to 48 current-mode errors, prioritizing wrong-crop
predictions. `--max-examples 100` changes that display limit, not evaluated sample
counts. It also includes eligible quarantined images with their review reasons.
Quarantined images are never scored; possible reserved validation/test neighbors
are withheld from the gallery. A similarity flag is not proof of a wrong label.
No label edits are applied automatically. Keep source credits/licenses when
sharing images; this local page does not upload them anywhere.

Rerunning replaces only this generated audit directory's report files and
thumbnails. The source images, dataset manifests and model weights are unchanged.
Share `summary.json` to discuss the next experiment; the large class-report JSON
is not necessary for that step.

## Implementation checks

The tests include a fixed synthetic MobileNet checkpoint audit with four classes,
two diseases per crop. They verify crop restriction without forcing the correct
disease, agreement with existing metrics, preservation of the full frame,
HTML escaping, provenance checks, protected-image exclusion and unchanged
checkpoints/manifests. Synthetic scores are software fixtures, not model-quality
measurements. Real-image audit results must be obtained on the Mac holding the
selected checkpoint and data.
