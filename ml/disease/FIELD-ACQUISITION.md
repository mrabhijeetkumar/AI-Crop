# Next field-data step after the EfficientNet benchmark

The user supplied the following report from
`efficientnet-b0-benchmark-20261202T211342.453943Z/field-validation.json`.
These are development-validation results, not a new independent product test.

| Crop | Field training images | Validation images | Correct | Accuracy |
| --- | ---: | ---: | ---: | ---: |
| Maize | 136 | 34 | 31 | 91.18% |
| Potato | 151 | 37 | 13 | 35.14% |
| Tomato | 418 | 103 | 67 | 65.05% |
| Total | 705 | 174 | 111 | 63.79% |

On the same 174 images, the previous field-adapted MobileNet had 90 correct
(51.72%). The candidate gains 21 correct predictions / 12.07 percentage points;
observed-class macro-F1 rises from 0.5151 to 0.6304. Its uncalibrated ECE rises
from 0.1770 to 0.2491, so confidence calibration has not improved with accuracy.

Potato and tomato account for 60 of the 63 errors. Maize's result covers only
two disease labels and 34 photos; it does not establish 90% accuracy for all maize
conditions. Seven labels have no field training or validation examples: maize
northern leaf blight and healthy, potato healthy, tomato spider mites, target
spot, yellow leaf curl virus and healthy. They still have PlantVillage examples;
zero field support is not a measured zero recall for those classes.

The next step is targeted field data and label/group review. More epochs alone
have not demonstrated the requested 90% field accuracy. No EfficientNet final
test result or website integration is claimed here.

## Potato source and attribution

[Irish Potato Imagery Dataset for Early Detection of Crop Diseases, version 01](https://zenodo.org/records/8286529)
by Hudson Laizer, Neema Mduma, Dina Machuve, Tumaini Lyimo, Claire Babirye,
Jenifa Swai and Adam Siwingwa (2023), DOI **10.5281/zenodo.8286529**.
The official record declares [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Retain attribution, the source/license links and records of later modifications.

The publisher describes smartphone photos from smallholder farms in Tanzania,
collected November 2022 to April 2023. This source is relevant to field training,
but it is not an independent evaluation of an Indian-market product. Published
counts are image files, not verified independent plants, farms or capture sessions.

| Archive / direct download | Publisher image count | Exact bytes | Publisher MD5 |
| --- | ---: | ---: | --- |
| [earlyblt.zip](https://zenodo.org/api/records/8286529/files/earlyblt.zip/content) | 17,772 | 2,002,133,904 | `b548e41ecf600700d75ec51ac5bdd293` |
| [lateblt.zip](https://zenodo.org/api/records/8286529/files/lateblt.zip/content) | 20,499 | 2,439,344,884 | `59f0e1dbe4a223bc7921e1766edd4f23` |
| [healthy.zip](https://zenodo.org/api/records/8286529/files/healthy.zip/content) | 20,438 | 2,725,288,552 | `06d7c7f1c0ef778bb8dd0dd4786ef57f` |

Total: **58,709 published images**, **7,166,767,340 bytes** of ZIPs. The source API,
license declaration, sizes and MD5s were checked against `field-sources.json` on
2026-12-03. The tool also calculates local SHA-256s; those are not publisher
SHA-256 declarations. The full archives were not downloaded in the connected
workspace. The user reports all three downloads complete on their Mac; local
verification is the next step.

## Use the files already downloaded on the Mac

After importing the updated ML code with `consolidate.py`, run from the original
website folder:

```bash
cd "$HOME/Downloads/AI Crop Profit"
caffeinate -i .venv-disease/bin/python -u ml/disease/acquire_field.py --verify-existing
```

This command reads the existing files in
`AI-Crop-Data/candidate-sources/irish-potato-8286529/`, matching the folder in the
earlier manual curl commands. It makes **no network requests**. It does not unzip,
decode, delete or move the archives, change model selection, or train a model.

Expected success status: `archives_verified_inventory_created`. Check that
`publisher_counts_match` is true. A mismatch is an investigation item, not a
reason to alter the source counts. Keep the original archives for inspection.
The command stops on missing/wrong-sized files, checksum failures, ambiguous
duplicate ZIP member names, unsafe archive paths or archive symlinks. A failed
check never accepts a corrupt archive or silently downloads a replacement.

Outputs, beside the ZIPs:

- `acquisition.json`: sizes, MD5/SHA-256, actual image-entry counts and what has
  **not** been validated yet. `training_ready` remains false.
- `inventory.csv`: original archive/member paths, proposed class mapping and
  unassigned splits. It is a fresh machine inventory, not a place to save manual
  review decisions; verification reruns regenerate it.
- `source-catalog.json`, `source-attribution.txt`: pinned source provenance and
  attribution for later curation.

To share the small report:

```bash
cat "AI-Crop-Data/candidate-sources/irish-potato-8286529/acquisition.json"
```

## Optional acquisition for a machine without the archives

```bash
.venv-disease/bin/python ml/disease/acquire_field.py
caffeinate -i .venv-disease/bin/python -u ml/disease/acquire_field.py --download
```

The first command is a read-only preview. `--download` checks live source identity
and license metadata, then reuses already complete verified archives and resumes
`.zip.part` files with HTTP Range requests. Allow missing archive bytes plus at
least 1 GiB headroom; future extraction needs additional space. A partial `.zip`
left by the earlier curl command is not treated as a complete archive; finish it
with that original command before using `--verify-existing`.

Do not run curl and this downloader concurrently on the same source folder.
On a checksum mismatch the file is retained for inspection. Do not relabel a
checksum failure as a successful download.

## Work before the next training run

1. Decode and inspect photos, source labels and available collection metadata.
   Determine whether photos repeat the same leaf, plant or capture session;
   the archive inventory alone cannot establish this.
2. Screen exact pixels and perceptual similarities within this source and against
   the existing datasets/reserved evaluation images. Review conflicting labels
   and image rights/provenance with consistent criteria, not based on whether
   the current model got an image right.
3. Create a versioned reviewed manifest. Split by available farm/plant/session
   groups before augmentation; if those identifiers are absent, do not claim
   farm independence from a random image split. Keep a genuinely independent,
   expert-reviewed target-market test reserved before further tuning.
4. Add the reviewed training data with source/class balancing, preserving the
   earlier model and v1 reports. Evaluate development gains and class regressions.

Potato photos address only three classes. Tomato and the other missing field
labels need their own source/label review. Dataset size alone does not establish
90% accuracy, and existing training commands do not automatically consume these
candidate ZIPs.

## Software checks

All 69 disease-workflow Python tests pass in the connected Linux environment,
including acquisition and organizer tests with synthetic archives/HTTP responses. The live
source metadata matches the pinned catalog. These checks do not validate the
actual Mac archives, image labels or a new model's accuracy.
