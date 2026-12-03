"""Collect AI Crop downloads into the consolidated project; optionally run setup checks."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import zipfile

from consolidate import atomic_write, ensure_plain_path

ROOT = Path(__file__).resolve().parents[2]
ARTIFACT_NAMES = {
    "AI-Crop-Mac-Setup", "AI-Crop-Mac-Setup.zip", "AI-Crop-Validation-Review",
    "AI-Crop-Validation-Review.zip", "AI-Crop-Dataset-Review", "AI-Crop-Dataset-Review.zip",
    "AI-Crop-Setup-Results", "AI-Crop-Setup-Results.zip",
}


def fingerprint(path):
    """Hash regular files/trees without following links or executing their contents."""
    mode = path.lstat().st_mode
    if stat.S_ISREG(mode):
        sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
                sha.update(block)
                md5.update(block)
        return {"kind": "file", "bytes": path.stat().st_size, "sha256": sha.hexdigest(), "md5": md5.hexdigest()}
    if not stat.S_ISDIR(mode):
        raise ValueError(f"Refusing symlink/special file: {path}")
    entries = [(child.name, fingerprint(child)) for child in sorted(path.iterdir())]
    return {"kind": "directory", "sha256": hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest(),
            "bytes": sum(item[1]["bytes"] for item in entries), "entries": len(entries)}


def save_report(project, name, value):
    target = project / "AI-Crop-Data/reports" / name
    ensure_plain_path(project, target)
    atomic_write(target, (json.dumps(value, indent=2) + "\n").encode())


def known_archive_sources():
    catalog = json.loads((Path(__file__).with_name("field-sources.json")).read_text())["irish_potato"]
    sources = json.loads(Path(__file__).with_name("sources.json").read_text())
    known_sha = {item["sha256"]: (dataset, item["local"]) for dataset, source in sources.items()
                 for item in source["files"] if item["local"].endswith(".zip")}
    return catalog, known_sha


def archive_preview(path):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            images = [entry for entry in entries if Path(entry.filename).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}]
            return {"format": "zip", "entries": len(entries), "image_entries": len(images),
                    "sample_members": [entry.filename for entry in (images or entries)[:8]], "extracted": False}
    except (OSError, zipfile.BadZipFile):
        return {"format": "not_a_readable_zip", "extracted": False}


def plan_moves(project, downloads, run_id):
    project, downloads = project.resolve(strict=True), downloads.resolve(strict=True)
    if project == downloads or downloads.is_relative_to(project):
        raise ValueError("Choose the Downloads folder outside the project")
    data = project / "AI-Crop-Data"
    ensure_plain_path(project, data)
    if not data.is_dir() or not (project / "package.json").is_file() or not (project / "src").is_dir():
        raise ValueError("Use the original website folder after consolidation")
    catalog, known_sha = known_archive_sources()
    candidate_names = ARTIFACT_NAMES | {"data.zip", "plantvillage-data.zip", "plantdoc.zip"} | {f["name"] for f in catalog["files"]}
    moves, unresolved = [], []
    reserved = set()
    for source in sorted(downloads.iterdir()):
        if source.name not in candidate_names:
            continue
        print(f"Identifying {source.name}...", flush=True)
        try:
            identity = fingerprint(source)
        except (OSError, ValueError) as error:
            unresolved.append({"name": source.name, "reason": str(error)})
            continue
        archive_copy = data / "imports" / f"downloads-{run_id}" / source.name
        destination, meaning = archive_copy, "archived AI Crop setup/review material; not executed"
        if source.name not in ARTIFACT_NAMES:
            if identity["kind"] != "file":
                unresolved.append({"name": source.name, "reason": "Expected a ZIP file"})
                continue
            potato = next((item for item in catalog["files"] if identity["bytes"] == item["bytes"]
                           and identity["md5"] == item["md5"]), None)
            if potato:
                destination = data / "candidate-sources" / catalog["directory_name"] / potato["name"]
                meaning = f"verified Irish Potato archive: {potato['name']}"
            elif identity["sha256"] in known_sha:
                dataset, relative = known_sha[identity["sha256"]]
                destination, meaning = data / relative, f"verified {dataset} archive"
            else:
                unresolved.append({"name": source.name, "reason": "Archive identity is unknown; left in Downloads",
                                   "bytes": identity["bytes"], "sha256": identity["sha256"],
                                   "archive_preview": archive_preview(source)})
                continue
            if destination.exists() or destination.is_symlink() or destination in reserved:
                # Preserve both copies. Never overwrite a canonical dataset archive.
                destination = archive_copy
                meaning += "; canonical path occupied, source retained as an archival copy"
        ensure_plain_path(project, destination)
        if destination.exists() or destination in reserved:
            raise ValueError(f"Destination already exists; nothing moved: {destination}")
        if source.stat().st_dev != data.stat().st_dev:
            raise ValueError("Downloads and project are on different volumes; no automatic copy/delete is performed")
        reserved.add(destination)
        moves.append({"source": str(source), "destination": str(destination), "identity": identity, "meaning": meaning})
    return {"run_id": run_id, "project": str(project), "downloads": str(downloads), "status": "preview",
            "moves": moves, "unresolved": unresolved, "unrelated_downloads_touched": False,
            "training_performed": False, "website_source_modified": False}


def apply_moves(project, plan):
    """Preflight all moves, then journal and roll back on a filesystem failure."""
    ignored = subprocess.run(["git", "check-ignore", "-q", "AI-Crop-Data/imports/probe"], cwd=project)
    if ignored.returncode != 0:
        raise ValueError("AI-Crop-Data must be Git-ignored; run consolidation first")
    for item in plan["moves"]:
        source, destination = Path(item["source"]), Path(item["destination"])
        ensure_plain_path(Path(plan["downloads"]), source)
        ensure_plain_path(project, destination)
        if destination.exists() or fingerprint(source) != item["identity"]:
            raise ValueError(f"Source changed or destination appeared; no files moved: {source}")
    plan["status"], plan["completed"] = "in_progress", []
    journal_name = f"organization-{plan['run_id']}.json"
    save_report(project, journal_name, plan)
    moved = []
    try:
        for item in plan["moves"]:
            source, destination = Path(item["source"]), Path(item["destination"])
            destination.parent.mkdir(parents=True, exist_ok=True)
            ensure_plain_path(project, destination)
            if destination.exists() or fingerprint(source) != item["identity"]:
                raise ValueError(f"Concurrent file change: {source}")
            source.rename(destination)
            moved.append(item)
            if fingerprint(destination) != item["identity"]:
                raise ValueError(f"Moved payload differs: {destination}")
            plan["completed"].append(item["source"])
            save_report(project, journal_name, plan)
            print(f"Organized: {source.name} -> {destination.relative_to(project)}", flush=True)
    except Exception as error:
        failures = []
        for item in reversed(moved):
            source, destination = Path(item["source"]), Path(item["destination"])
            try:
                if source.exists() or source.is_symlink():
                    raise ValueError("Original path is now occupied")
                destination.rename(source)
            except (OSError, ValueError) as rollback_error:
                failures.append({"source": str(source), "reason": str(rollback_error)})
        plan.update(status="rollback_incomplete" if failures else "rolled_back",
                    error=str(error), rollback_failures=failures)
        save_report(project, journal_name, plan)
        save_report(project, "organization-latest.json", plan)
        raise
    review_archive = next((Path(item["destination"]) for item in plan["moves"]
                           if Path(item["source"]).name == "AI-Crop-Dataset-Review.zip"), None)
    if review_archive:
        from consolidate import import_review, review_payload
        try:
            content = review_payload(review_archive)
            imported = import_review(project / "AI-Crop-Data", content, ROOT)
            plan["annotated_review"] = {"status": "imported" if imported else "partial", "archive": str(review_archive)}
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            plan["annotated_review"] = {"status": "verification_failed_archive_retained",
                                         "archive": str(review_archive), "reason": str(error)}
    plan["status"] = "needs_review" if plan["unresolved"] or plan.get("annotated_review", {}).get("status") in {
        "partial", "verification_failed_archive_retained"} else "complete"
    save_report(project, journal_name, plan)
    save_report(project, "organization-latest.json", plan)
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, default=ROOT)
    parser.add_argument("--downloads-dir", type=Path, default=Path.home() / "Downloads")
    parser.add_argument("--apply", action="store_true", help="Move recognized project downloads; default is preview")
    parser.add_argument("--check", action="store_true", help="Write a setup/runtime health report")
    parser.add_argument("--install-missing", action="store_true", help="Install website packages only when required tools are missing")
    parser.add_argument("--download-missing", action="store_true", help="Acquire/verify pinned potato archives, up to 7.2 GB")
    args = parser.parse_args()
    if (args.install_missing or args.download_missing) and not (args.apply and args.check):
        parser.error("--install-missing/--download-missing require --apply --check")
    project = args.project_dir.expanduser().resolve(strict=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    plan = plan_moves(project, args.downloads_dir.expanduser(), run_id)
    print(json.dumps(plan, indent=2), flush=True)
    if args.apply:
        apply_moves(project, plan)
    if args.check:
        from workspace_health import check_workspace
        check_workspace(project, install_missing=args.install_missing, download_missing=args.download_missing)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Project organization stopped: {error}") from error
