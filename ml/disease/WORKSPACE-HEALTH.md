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
overwrite an occupied destination. A…7086 tokens truncated…esult["test_inference_performed"])
            self.assertFalse(result["training_performed"])
            for path, fingerprint in preserved.items():
                self.assertEqual(sha256(path), fingerprint)


if __name__ == "__main__":
    unittest.main()
