# Organize the Mac project and check what actually works

Run this after updating the setup checkout and importing it with `consolidate.py`.
The original website remains `~/Downloads/AI Crop Profit`.

```bash
cd "$HOME/Downloads/AI Crop Profit"
caffeinate -i .venv-disease/bin/python -u ml/disease/organize.py \
  --apply --check --install-missing --download-missing
```

This is an explicitly requested setup operation. It moves recognized project
downloads, installs website packages if required local tools are missing, builds
the website, and downloads missing pinned potato archives (up to 7.2 GB). Allow
10 GB free for those ZIPs and packages; later image extraction needs more space.
No permission prompt is added. To inspect planned file moves without applying
them or running checks, run `organize.py` without flags.

## Where the files go

| Item | Destination / treatment |
| --- | --- |
| Website source, configuration, certificates, local edits | Stay at their existing project paths |
| Training code and current environment | `ml/disease/`, `.venv-disease/`, supplied by consolidation |
| Existing datasets, manifests, all trained models, reviews | Stay under `AI-Crop-Data/` |
| `AI-Crop-Mac-Setup`, `AI-Crop-Validation-Review`, `AI-Crop-Dataset-Review`, `AI-Crop-Setup-Results` folders/ZIPs at the top of Downloads | `AI-Crop-Data/imports/downloads-TIMESTAMP/`; contents are archived, not executed |
| Recognized dataset ZIPs, including a generic `data.zip` whose checksum matches a pinned source | Canonical dataset download path if absent; otherwise an archival copy under `imports/` |
| Potato ZIPs | `AI-Crop-Data/candidate-sources/irish-potato-8286529/` |
| Unknown `data.zip` / checksum mismatch | Remains in Downloads; SHA-256, size and a small ZIP-member preview appear in the report for identification |
| MongoDB distribution, ChatGPT/Claude installers, other unrelated downloads | Remain outside the project |

System-installed Node, Python and applications are not project files. A MongoDB
server distribution in Downloads is not proof that the website uses that local
server; `/api/db/status` checks the running application's connection. The old
`~/AI-Crop-Workspace/AI-Crop-setup-*` checkout remains an optional update/backup
location. Its virtualenv is not moved: virtualenv launchers have absolute paths.
The consolidated website/ML commands run from the original folder.

Recognized file moves use same-volume renames, preserve contents and never
overwrite an occupied destination. A journal records source/destination hashes.
All planned paths are checked first; a move failure triggers rollback. If rollback
cannot complete because a path changed externally, the journal records that
explicitly. Symlinks/special files and cross-volume moves are not followed or
silently copied/deleted. Unknown sources are not guessed into the training set.

Organization reports:

- `AI-Crop-Data/reports/organization-latest.json`
- `AI-Crop-Data/reports/organization-TIMESTAMP.json` (move/rollback journal)

## What the health report verifies

1. Project layout, the presence of a local environment file, Node/npm and required
   website executables. Environment values are not read or printed.
2. Local dataset Git protection. No commit or push occurs on the Mac.
3. `npm run lint` (the project's TypeScript check), followed by `build:full`
   when present, otherwise `build`. Builds regenerate `dist/`. `npm ci` runs only
   with `--install-missing` when required installed tools are absent.
4. Original/adaptation manifest hashes, selected baseline/field checkpoint hashes,
   the selected model's architecture/provenance and a finite zero-input forward
   pass. Image paths in manifests must exist and stay inside the data directory.
5. Existing EfficientNet benchmark candidates: architecture/class/preprocessing
   and manifest provenance, strict state loading, checksum and zero-input forward
   pass. This never changes the selected project model.
6. Fresh size/checksum and archive inventory checks for potato ZIPs. Missing files
   download only with `--download-missing`. A checksum mismatch is reported, not
   deleted or automatically overwritten. Image decoding/curation is still pending.
7. The already-running local API at HTTPS/HTTP localhost port 8000, followed by
   its read-only MongoDB status endpoint. TLS verification remains enabled; local
   certificate files can provide trust. No redirects or proxy routing are used.
   Only connection status is retained, not connection strings or database contents.

The health check does not start the server or modify the database. Start the
website in another terminal with `npm run dev` if the API check reports that it
cannot verify the service. Custom ports/certificate paths need a separate check;
the supplied probe targets the established localhost:8000 setup.

The report distinguishes passing, missing, failed and unverified checks. A
stopped API, disconnected MongoDB, failed compilation, missing images or missing
datasets cannot produce an all-passed setup result. `production_ready` is always
false: no training, held-out test inference, live external API feature testing,
login/signup/OTP testing or browser UI interaction occurs in this check.

The current supplied disease endpoint still calls symptom rules rather than the
trained checkpoint. A successful build or model load does not change this.
EfficientNet's reported 63.79% field-development accuracy is not a 90% product
result. Integration, field-data review and independent evaluation remain separate.

## Read or rerun the report

```bash
cat "AI-Crop-Data/reports/workspace-health.json"
```

Share this JSON for diagnosis. Command logs stay local, with private file
permissions, under `AI-Crop-Data/reports/health-TIMESTAMP/`. Raw command errors are
not copied into the shareable report; inspect logs locally if a specific check
fails. Long commands print a progress reminder every 15 seconds.

Rerun checks without moving files, installing packages or downloading:

```bash
.venv-disease/bin/python -u ml/disease/workspace_health.py
```

This also appears as launcher option **6** and the **AI Crop: Check project health**
VS Code task. It rebuilds the project and verifies the local archives again;
it does not consume dataset images for inference or retrain anything.
