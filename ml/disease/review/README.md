# Dataset review snapshot — 2026-11-30

This is the review of the user's supplied validation-audit bundle and pinned
PlantDoc source images. It is a review queue, not a corrected dataset.

- 96 entries visually reviewed: 61 validation entries and 35 quarantined entries.
- The CSV contains all 174 validation entries plus the 35 supplied quarantine
  entries, including correct predictions. Unreviewed entries are marked accordingly.
- 33 entries in 16 conflicting-label same-photo groups were already quarantined.
- 14 validation entries deserve priority review: 10 filename-only concerns,
  one source-caption conflict, two multiple-disease comparisons and one illustration.
- Filename-only concerns are not confirmed label errors. Six priority entries
  currently count as correct; removing only errors would bias the evaluation.
- The 705 adaptation-training images have not received this visual review.

`AI-Crop-Curation-Review.csv` preserves blank `approved_label`, `reviewer`,
`decision` and `decision_evidence` fields. Original labels/splits and model weights
are unchanged. The installer creates a working copy under local `AI-Crop-Data/reviews/`.
Record expert/source decisions there, using the same criteria across train and
validation. Do not treat the former 917-image external development set as an
independent test after field adaptation.

`review-provenance.json` records the input ZIP hash, exact pinned source-photo blob
hashes and scope. Its `thumb` paths refer to review-generation assets; the supplied
HTML gallery embeds its images and can be opened offline.

Full annotated gallery: `AI-Crop-Dataset-Review.zip` supplied in the chat, SHA-256
`bb71a01716b8db403aa0d41a50356a257827e8b059079d1d6cc32b5ea84b3f8a`.
It remains a local report, rather than committing image-heavy dataset derivatives.

The user's saved checkpoints/reports remain the source of measured results:

| Split | Samples | Baseline accuracy | Field candidate accuracy |
| --- | ---: | ---: | ---: |
| Internal test | 4,841 | 91.78% | 92.91% |
| External test | 85 | 29.41% | 52.94% |
| Same field validation | 174 | 24.71% | 51.72% |

Center-crop validation beats the unselected letterbox comparison (51.72% vs
43.10%). Correct-crop oracle masking reaches 56.90%; it uses crop identity from
the dataset label and is not image-only accuracy. Scores remain uncalibrated.
These measurements were supplied by the user from Mac; they were not reproduced
from the actual trained checkpoint in the connected workspace.
