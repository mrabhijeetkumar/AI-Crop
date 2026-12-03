"""Import the ML work into an existing website checkout without replacing its app."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from project import check_data, digest, load_config

ROOT = Path(__file__).resolve().parents[2]
ROOT_FILES = ("AI-Crop-ML.code-workspace", "AI-Crop-Start.command", "AI-Crop-Start.md")
REVIEW_SHA256 = "bb71a01716b8db403aa0d41a50356a257827e8b059079d1d6cc32b5ea84b3f8a"
REVIEW_NAMES = {"AI-Crop-Dataset-Review.html", "AI-Crop-Curation-Review.csv", "review-provenance.json", "README.txt"}
IGNORE_BLOCK = "\n# Local disease workspace (managed by ml/disease/consolidate.py)\n/AI-Crop-Data/\n/.venv-disease/\n/.bootstrap-disease/\n/.ai-crop-import.json\n"


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def ensure_plain_path(root, path):
    """Refuse to write through a symlink, including symlinked parent folders."""
    relative = path.relative_to(root)
    cursor = root
    for component in relative.parts:
        cursor /= component
        if cursor.is_symlink():
            raise ValueError(f"Refusing to replace or write through a symlink: {cursor}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Destination escapes the project: {path}")


def payload_files(source):
    output = subprocess.check_output(["git", "-C", str(source), "ls-files", "-z", "--",
                                      "ml/disease", *ROOT_FILES])
    names = [name.decode() for name in output.split(b"\0") if name]
    if not set(ROOT_FILES).issubset(names) or "ml/disease/consolidate.py" not in names:
        raise ValueError("Incomplete source checkout. Fetch the consolidation commit first.")
    for name in names:
        ensure_plain_path(source, source / name)
        if not (source / name).is_file():
            raise ValueError(f"Source file missing: {name}")
    return names


def plan_files(source, target, names):
    state_path = target / ".ai-crop-import.json"
    ensure_plain_path(target, state_path)
    old = json.loads(state_path.read_text()).get("files", {}) if state_path.exists() else {}
    conflicts, updates = [], []
    for name in names:
        destination = target / name
        ensure_plain_path(target, destination)
        incoming = digest(source / name)
        if not destination.exists():
            updates.append(name)
        elif not destination.is_file():
            conflicts.append(name)
        elif digest(destination) != incoming:
            if old.get(name) == digest(destination):
                updates.append(name)
            else:
                conflicts.append(name)
    if conflicts:
        raise ValueError("Local files differ; nothing has been changed. Keep your edits and resolve these paths first:\n  "
                         + "\n  ".join(conflicts))
    return updates


def plan_data(source, target):
    destination = target / "AI-Crop-Data"
    ensure_plain_path(target, destination)
    actual = source.resolve(strict=True)
    if not actual.is_dir():
        raise ValueError(f"Dataset source is not a directory: {source}")
    if actual == destination:
        return False
    if source.is_symlink():
        raise ValueError("Dataset source points somewhere else; pass the real source directory")
    if destination.exists():
        raise ValueError(f"Two data directories exist. No folders will be merged or overwritten: {destination}")
    if destination.is_relative_to(actual) or actual.is_relative_to(destination):
        raise ValueError("Source and destination data directories cannot contain each other")
    if actual.stat().st_dev != target.stat().st_dev:
        raise ValueError("Data and website are on different volumes. This installer only performs an atomic same-volume move.")
    return True


def move_data(source, destination):
    """Move once, retaining a compatibility link; roll back if link creation fails."""
    source.rename(destination)
    try:
        source.symlink_to(destination, target_is_directory=True)
    except OSError:
        destination.rename(source)
        raise


def review_payload(archive):
    if archive is None:
        return {}
    if digest(archive) != REVIEW_SHA256:
        raise ValueError("Review ZIP checksum differs from the supplied review; no files were changed")
    with zipfile.ZipFile(archive) as bundle:
        if set(bundle.namelist()) != REVIEW_NAMES or len(bundle.infolist()) != len(REVIEW_NAMES):
            raise ValueError("Unexpected review ZIP members")
        if sum(item.file_size for item in bundle.infolist()) > 6_000_000:
            raise ValueError("Review ZIP is unexpectedly large")
        return {name: bundle.read(name) for name in REVIEW_NAMES}


def import_review(data, content, source):
    destination = data / "reviews/dataset-review-2026-11-30"
    # The CSV can later contain the user's decisions. Never overwrite it on reruns.
    if not content:
        content = {name: (source / "ml/disease/review" / name).read_bytes()
                   for name in ("AI-Crop-Curation-Review.csv", "review-provenance.json")}
    for name, value in content.items():
        path = destination / name
        ensure_plain_path(data, path)
        if not path.exists():
            atomic_write(path, value)
    return (destination / "AI-Crop-Dataset-Review.html").is_file()


def verify_runtime(target, data):
    subprocess.run([str(target / ".venv-disease/bin/python"),
                    str(target / "ml/disease/project.py"), "check", "--data-dir", str(data)],
                   check=True, cwd=target)


def install(source, target, data_source, review_archive=None, apply=False, environment_setup=True):
    source, target = source.resolve(), target.expanduser().resolve(strict=True)
    data_source = data_source.expanduser().absolute()
    if target == source:
        raise ValueError("Choose the original website folder, not the separate setup checkout")
    top = Path(subprocess.check_output(["git", "-C", str(target), "rev-parse", "--show-toplevel"], text=True).strip()).resolve()
    if top != target or not (target / "package.json").is_file() or not (target / "src").is_dir():
        raise ValueError("Destination must be the root of the existing AI Crop website repository")
    package = json.loads((target / "package.json").read_text())
    if "dev" not in package.get("scripts", {}):
        raise ValueError("Website has no npm run dev command; check the destination")
    names = payload_files(source)
    updates = plan_files(source, target, names)
    should_move = plan_data(data_source, target)
    actual_data = data_source.resolve()
    config = load_config(actual_data)
    check_data(actual_data, config)
    content = review_payload(review_archive)
    for protected in (".gitignore", ".venv-disease", ".bootstrap-disease"):
        ensure_plain_path(target, target / protected)
    # Check every prospective write before modifying any code or moving the data.
    for relative in ("project.json", "reports/consolidation.json", "reviews/dataset-review-2026-11-30"):
        ensure_plain_path(actual_data, actual_data / relative)
    for name in REVIEW_NAMES:
        ensure_plain_path(actual_data, actual_data / "reviews/dataset-review-2026-11-30" / name)
    print(json.dumps({"website_folder": str(target), "code_files_to_add_or_update": len(updates),
                      "data_source": str(data_source), "data_destination": str(target / "AI-Crop-Data"),
                      "move_data_and_keep_old_path_as_link": should_move,
                      "dataset_download": False, "training": False, "website_source_overwrite": False,
                      "annotated_review_zip": str(review_archive) if review_archive else None,
                      "mode": "apply" if apply else "preview"}, indent=2), flush=True)
    if not apply:
        return

    # Existing application source, package files, .env, DB and certificates are untouched.
    for name in updates:
        atomic_write(target / name, (source / name).read_bytes())
    (target / "AI-Crop-Start.command").chmod(0o755)
    ignored = target / ".gitignore"
    previous = ignored.read_text() if ignored.exists() else ""
    if IGNORE_BLOCK not in previous:
        atomic_write(ignored, (previous + IGNORE_BLOCK).encode())
    commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    state = {"version": 1, "source_commit": commit, "files": {name: digest(source / name) for name in names}}
    atomic_write(target / ".ai-crop-import.json", (json.dumps(state, indent=2) + "\n").encode())

    if environment_setup:
        # Virtualenv launchers contain absolute paths: create a new one, never move the old env.
        subprocess.run(["bash", str(target / "ml/disease/setup.sh"), "--environment-only"], check=True, cwd=target)
    # Verify the selected weights on the destination runtime BEFORE moving any data.
    verify_runtime(target, actual_data)
    destination = target / "AI-Crop-Data"
    if should_move:
        move_data(data_source, destination)
    check_data(destination, config)
    if not (destination / "project.json").exists():
        atomic_write(destination / "project.json", (json.dumps(config, indent=2) + "\n").encode())
    full_review = import_review(destination, content, source)
    report = {"status": "complete", "completed_at": datetime.now(timezone.utc).isoformat(),
              "source_commit": commit, "website_folder": str(target), "data_directory": str(destination),
              "legacy_data_path": str(data_source), "checkpoint_sha256": config["checkpoint_sha256"],
              "annotated_review_imported": full_review, "website_checkpoint_integration": False,
              "dataset_download": False, "training_performed": False, "test_sets_evaluated": False}
    atomic_write(destination / "reports/consolidation.json", (json.dumps(report, indent=2) + "\n").encode())
    print("\nConsolidation complete. Open: " + str(target / "AI-Crop-ML.code-workspace"), flush=True)
    print("Website: npm run dev | ML tools: bash AI-Crop-Start.command", flush=True)
    if not full_review:
        print("Annotated review HTML not found. The CSV/provenance and existing validation audit are available.\n"
              "Download AI-Crop-Dataset-Review.zip and rerun this command with --review-zip PATH to add its gallery.", flush=True)
    print("The website's old disease endpoint is still separate from the trained model.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=ROOT.parent / "AI-Crop-Data")
    parser.add_argument("--review-zip", type=Path)
    parser.add_argument("--apply", action="store_true", help="Apply the previewed plan; default is read-only")
    args = parser.parse_args()
    archive = args.review_zip.expanduser().resolve() if args.review_zip else None
    if archive is None:
        candidate = Path.home() / "Downloads/AI-Crop-Dataset-Review.zip"
        if candidate.is_file():
            archive = candidate
    install(ROOT, args.project_dir, args.data_dir, archive, args.apply)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        raise SystemExit(f"Consolidation stopped: {error}\nExisting app files and original model weights have not been overwritten.") from error
