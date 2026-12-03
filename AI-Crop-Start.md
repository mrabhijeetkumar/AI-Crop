# AI Crop: website aur ML work ek folder mein

Target folder: `~/Downloads/AI Crop Profit`.

Consolidation ke baad isi folder ko VS Code mein open karo. Dataset dobara
download, model retraining, ya final-test evaluation automatically nahi hota.

| Yahan dekho | Kya hai |
| --- | --- |
| `src/`, `backend/`, `server.ts` | Existing website; local edits preserved |
| `ml/disease/` | Verified dataset preparation, training, adaptation, audit and tests |
| `ml/disease/review/` | Review findings, original review queue and source provenance |
| `AI-Crop-Data/` | Actual datasets, source ZIPs, manifests, caches, all trained models and reports |
| `AI-Crop-Data/reviews/dataset-review-2026-11-30/` | Working review CSV and optional full annotated HTML |
| `AI-Crop-Data/project.json` | Explicit selected field/baseline checkpoint paths and hashes |
| `.venv-disease/` | Fresh isolated Python environment at this location |
| `AI-Crop-ML.code-workspace` | VS Code workspace with website and ML tasks |

## Roz ka use

```bash
cd "$HOME/Downloads/AI Crop Profit"
bash AI-Crop-Start.command
```

Menu mein `1` website, `2` model setup check, `3` review, `4` validation audit,
`5` naya EfficientNet-B0 comparison train karta hai (up to 24 epochs).
`6` project build, datasets, models aur running local API ka health report banata hai.
Website ke liye original `.env`, MongoDB aur API settings apply hote hain.
Agar website dependencies missing hain, pehle `npm ci` chalao. Browser mein wahi
URL kholo jo `npm run dev` print kare; existing HTTPS/cert settings retain hote hain.

VS Code: `AI-Crop-ML.code-workspace` open karo → **Terminal → Run Task**.
Website aur ML check separate terminals mein run kar sakte ho. Selected workspace
interpreter disease tools ka hai; existing Python backend ka environment alag hai.

Manual ML commands (project root se):

```bash
.venv-disease/bin/python ml/disease/project.py check
.venv-disease/bin/python ml/disease/project.py review
```

Naye potato ZIPs download ho chuke hain to updated code se offline verification:

```bash
caffeinate -i .venv-disease/bin/python -u ml/disease/acquire_field.py --verify-existing
```

Yeh `AI-Crop-Data/candidate-sources/irish-potato-8286529/` mein existing files
check karke `acquisition.json` banata hai. Details:
[field-data verification](ml/disease/FIELD-ACQUISITION.md).

`check` hashes, model structure aur ek zero-input forward pass verify karta hai;
yeh nayi accuracy measurement nahi hai. `review` saved HTML kholta hai. Audit ko
dobara banana ho tab `project.py audit`; usmein sirf development-validation images
use hote hain. Setup ke liye existing model ko retrain karna zaroori nahi hai.

## Pehli baar consolidation

Downloads mein bache project ZIPs/setup/review folders ko arrange aur check karna
ho to [WORKSPACE-HEALTH.md](ml/disease/WORKSPACE-HEALTH.md) ka organizer command
chalao. Unknown `data.zip` ko checksum identify hone se pehle potato data nahi
mana jayega; unrelated application installers Downloads mein hi rahenge.

Updated setup checkout se:

```bash
.venv-disease/bin/python ml/disease/consolidate.py \
  --project-dir "$HOME/Downloads/AI Crop Profit" --apply
```

`--apply` hataoge to read-only preview milega. Data default source setup checkout
ke sibling `../AI-Crop-Data` hai. Installer exact original baseline aur selected
field checkpoint hashes check karta hai. Original data ko same volume par atomic
move karta hai aur old path par symlink rakhta hai. Old training commands chal sakte
hain; data ki second copy nahi banti. Old code checkout/venv delete nahi hote.
Different volumes ya do independent data folders milne par installer rukta hai.

ML code additions ke alawa existing website source, `package.json`, lock files,
`.env`, database, certificates aur `.venv` replace nahi hote. `.gitignore` mein local
data/env exclusions append hote hain. Local ML file edits conflict karenge to
overwrite hone ke bajay installer paths dikhakar rukega. Reruns sirf previously
imported, unchanged ML files update karte hain; review decisions overwrite nahi hote.
Koi local branch switch, commit, push ya main merge nahi hota.

Full annotated gallery ke liye supplied `AI-Crop-Dataset-Review.zip` ko Downloads
mein rakho; installer checksum verify karke import karega. Agar naam/location alag
hai to `--review-zip "/absolute/path/AI-Crop-Dataset-Review.zip"` add karo. Gallery ZIP
ke bina bhi review queue/provenance aur existing checkpoint ka validation audit
available hain. Later ZIP download karke same command rerun kar sakte ho.

Successful run ka report: `AI-Crop-Data/reports/consolidation.json`.
Environment installation fail ho to dataset move nahi hota; issue resolve karke
same command rerun karo. Moving files ke dauran training/audit processes band rakho.

## Actual integration aur accuracy ki status

Is change se folder aur ML workflow consolidate hota hai. Existing website ka
`/api/ml/diagnose-leaf` abhi symptom rules/sample values use karta hai; is request
mein us API/UI ko trained model se replace nahi kiya gaya. Website par dikhne wala
96.4% confidence, synthetic Grad-CAM ya treatment output is model ka result nahi hai.

User ke selected model ka reported internal test: 92.91% on 4,841 images; external
test: 52.94% on 85 images. Same field validation: 51.72% on 174 images. Yeh
experimental 17-class tomato/potato/maize model hai, production diagnosis nahi.
Review proposals abhi approved labels nahi hain. Consolidation unko apply nahi karta.

Agla product task actual inference API/UI, uncertainty handling aur reviewed field
data hai. Folder consolidation ko website model integration ya accuracy improvement
mat samjho.

## Verification

For the 90%+ field-accuracy objective and the new comparison command, read
[ml/disease/PRODUCT-QUALITY.md](ml/disease/PRODUCT-QUALITY.md). Training a larger
model does not guarantee that target; existing selected weights remain unchanged.

Connected Linux workspace: 69 automated checks passed, including an actual
MobileNet checkpoint load/forward pass after relocation into a path with spaces,
reruns, changed-file refusal, checksum failures, symlink rollback and a check that
environment-only setup does not invoke dataset preparation or training. The
relocation test uses synthetic weights; the user's actual trained weights and
Mac MPS runtime are verified by the installer on the Mac before the data move.
The EfficientNet additions include real synthetic two-stage updates/reloading,
selection guards and checks that final-test images are not consumed by training.
User ke EfficientNet report mein same 174-image validation accuracy 63.79% hui
(previous MobileNet 51.72%); independent product readiness establish nahi hui. The
existing website build/runtime was not changed or revalidated by this step.
Acquisition checks cover archive integrity, interrupted downloads and offline
verification without modifying existing models or splits.
