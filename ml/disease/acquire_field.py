"""Download pinned candidate field archives and inventory them without changing training data."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import stat
import time
import urllib.error
import urllib.request
import zipfile

from prepare import IMAGE_SUFFIXES, safe_member, write_json

ROOT = Path(__file__).resolve().parents[2]
CATALOG = Path(__file__).with_name("field-sources.json")
USER_AGENT = "AI-Crop-field-acquisition/1"


def verified_hashes(path, spec):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular, non-symlink archive: {path}")
    print(f"Checking size and publisher checksum: {path.name}", flush=True)
    if path.stat().st_size != spec["bytes"]:
        raise ValueError(f"Size mismatch: {path}. Expected {spec['bytes']} bytes, found {path.stat().st_size}; file retained.")
    md5 = hashlib.md5(usedforsecurity=False)
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            md5.update(block)
            sha.update(block)
    if md5.hexdigest() != spec["md5"]:
        raise ValueError(f"Publisher checksum mismatch: {path}. File retained for inspection.")
    return {"md5": md5.hexdigest(), "sha256": sha.hexdigest(), "bytes": path.stat().st_size}


def verify_source_record(source, record):
    if record["id"] != source["record_id"] or record["metadata"]["license"]["id"] != source["license_id"]:
        raise ValueError("Source record or declared license differs from the pinned catalog")
    actual = {item["key"]: item for item in record["files"]}
    if len(actual) != len(record["files"]) or set(actual) != {item["name"] for item in source["files"]}:
        raise ValueError("Source archive list changed")
    for spec in source["files"]:
        item = actual[spec["name"]]
        if item["size"] != spec["bytes"] or item["checksum"] != "md5:" + spec["md5"]:
            raise ValueError(f"Publisher archive identity changed: {spec['name']}")


def download(spec, destination):
    if destination.is_symlink():
        raise ValueError(f"Refusing a symlinked download: {destination}")
    if destination.exists():
        result = verified_hashes(destination, spec)
        print(f"Verified existing {destination.name}", flush=True)
        return result
    part = destination.with_suffix(destination.suffix + ".part")
    if part.is_symlink():
        raise ValueError(f"Refusing a symlinked partial download: {part}")
    for attempt in range(4):
        offset = part.stat().st_size if part.exists() else 0
        if offset > spec["bytes"]:
            raise ValueError(f"Partial file is larger than the source: {part}")
        if offset == spec["bytes"]:
            result = verified_hashes(part, spec)
            part.replace(destination)
            return result
        request = urllib.request.Request(spec["url"], headers={"User-Agent": USER_AGENT})
        if offset:
            request.add_header("Range", f"bytes={offset}-")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status not in (200, 206):
                    raise ValueError(f"Unexpected download status: {response.status}")
                partial = response.status == 206
                if partial:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if (not match or int(match[1]) != offset or int(match[3]) != spec["bytes"]
                            or not offset <= int(match[2]) < spec["bytes"]):
                        raise ValueError("Source returned an unexpected byte range")
                downloaded = offset if partial else 0
                last_print = time.monotonic()
                print(f"Downloading {spec['name']}: {downloaded / 1e9:.2f}/{spec['bytes'] / 1e9:.2f} GB", flush=True)
                with part.open("ab" if partial else "wb") as handle:
                    while block := response.read(1024 * 1024):
                        if downloaded + len(block) > spec["bytes"]:
                            raise ValueError("Download exceeded the pinned archive size")
                        handle.write(block)
                        downloaded += len(block)
                        if time.monotonic() - last_print >= 10:
                            print(f"  {spec['name']}: {100 * downloaded / spec['bytes']:.1f}%", flush=True)
                            last_print = time.monotonic()
            if downloaded != spec["bytes"]:
                raise OSError("Download ended early; resuming")
            result = verified_hashes(part, spec)
            part.replace(destination)
            return result
        except urllib.error.HTTPError as error:
            if error.code == 416 or attempt == 3:
                raise
            time.sleep(2 ** attempt)
        except (OSError, http.client.IncompleteRead):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError(f"Download failed: {destination}")


def inventory(archive, spec):
    rows, seen = [], set()
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            path = safe_member(item.filename)
            if stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1:
                raise ValueError(f"Symlink/encrypted archive member: {item.filename}")
            if item.filename in seen:
                raise ValueError(f"Duplicate member name: {item.filename}")
            seen.add(item.filename)
            if item.is_dir() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            if "__MACOSX" in path.parts or path.name.startswith("._"):
                continue
            rows.append({"archive": spec["name"], "archive_member": item.filename,
                         "source_label": spec["source_label"], "proposed_model_label": spec["proposed_model_label"],
                         "bytes": item.file_size, "crc32": f"{item.CRC:08x}",
                         "review_status": "pending_image_and_duplicate_audit", "split": "unassigned"})
    return rows


def main(args):
    catalog_bytes = CATALOG.read_bytes()
    source = json.loads(catalog_bytes)[args.source]
    data = args.data_dir.expanduser().resolve()
    # Match the folder already used by the manual Mac curl commands.
    directory = data / "candidate-sources" / source["directory_name"]
    total = sum(item["bytes"] for item in source["files"])
    print(json.dumps({"source": source["title"], "source_url": source["source_url"],
                      "declared_license": source["license_id"], "archive_bytes": total,
                      "published_images": sum(item["published_images"] for item in source["files"]),
                      "destination": str(directory), "training_performed": False,
                      "training_manifests_changed": False, "mode": "download" if args.download else
                      "verify_existing" if args.verify_existing else "preview"}, indent=2), flush=True)
    if not args.download and not args.verify_existing:
        return
    if not data.is_dir():
        raise ValueError("Existing project data directory not found; consolidate the project first")
    for path in (data / "candidate-sources", directory):
        if path.is_symlink():
            raise ValueError(f"Refusing a symlinked candidate-source directory: {path}")
    if directory.exists() and not directory.is_dir():
        raise ValueError("Candidate-source path is not a directory")
    for name in ("source-record.json", "source-catalog.json", "source-attribution.txt", "inventory.csv", "acquisition.json"):
        for path in (directory / name, directory / (name + ".tmp")):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError(f"Expected a regular, non-symlink report path: {path}")
    if args.download:
        request = urllib.request.Request(source["metadata_url"], headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            record = json.load(response)
        verify_source_record(source, record)
        remaining = sum(max(0, item["bytes"] - ((directory / (item["name"] + ".part")).stat().st_size
                        if (directory / (item["name"] + ".part")).exists() else 0))
                        for item in source["files"] if not (directory / item["name"]).exists())
        if shutil.disk_usage(data).free < remaining + 1024 ** 3:
            raise ValueError("Insufficient free space: allow archive bytes still missing plus 1 GiB headroom")
        directory.mkdir(parents=True, exist_ok=True)
        write_json(directory / "source-record.json", record)
    elif not directory.is_dir():
        raise ValueError("No downloaded candidate source exists")
    rows, hashes = [], {}
    for spec in source["files"]:
        path = directory / spec["name"]
        if path.is_symlink():
            raise ValueError(f"Symlinked source archive: {path}")
        hashes[spec["name"]] = download(spec, path) if args.download else verified_hashes(path, spec)
        rows.extend(inventory(path, spec))
    counts = Counter(row["archive"] for row in rows)
    report = {"status": "archives_verified_inventory_created", "archive_hashes": hashes,
              "image_entries": dict(counts), "publisher_counts_match": all(
                  counts[item["name"]] == item["published_images"] for item in source["files"]),
              "source_url": source["source_url"], "declared_license": source["license_id"],
              "source_catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
              "source_metadata_checked_online_this_run": args.download,
              "images_decoded": False, "duplicates_audited": False, "independent_groups_assigned": False,
              "training_ready": False, "training_performed": False, "existing_manifests_changed": False}
    fields = ["archive", "archive_member", "source_label", "proposed_model_label", "bytes", "crc32", "review_status", "split"]
    with (directory / "inventory.csv.tmp").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    (directory / "inventory.csv.tmp").replace(directory / "inventory.csv")
    write_json(directory / "source-catalog.json", source)
    attribution = (f"{source['title']}\n{source['authors']}\nDOI: {source['doi']}\n"
                   f"Source: {source['source_url']}\nDeclared license: {source['license_id']} ({source['license_url']})\n"
                   "Original archives retained unchanged. Label mappings in inventory.csv are proposals, not reviewed diagnoses.\n"
                   "No image transformations, train/validation split or commercial release approval have been performed.\n")
    (directory / "source-attribution.txt.tmp").write_text(attribution, encoding="utf-8")
    (directory / "source-attribution.txt.tmp").replace(directory / "source-attribution.txt")
    write_json(directory / "acquisition.json", report)
    print(json.dumps(report, indent=2), flush=True)
    print(f"Saved {directory / 'acquisition.json'}\nArchives are not yet training-ready. No model or existing split was changed.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["irish_potato"], default="irish_potato")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "AI-Crop-Data")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download", action="store_true")
    mode.add_argument("--verify-existing", action="store_true")
    try:
        main(parser.parse_args())
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        raise SystemExit(f"Field acquisition stopped: {error}") from error
