"""Small archives/HTTP responses exercise acquisition without downloading field data."""
import argparse
import contextlib
import copy
import csv
import hashlib
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import acquire_field as acquisition


def spec_for(payload, name="earlyblt.zip"):
    return {"name": name, "bytes": len(payload), "md5": hashlib.md5(payload).hexdigest(),
            "url": "https://example.invalid/" + name, "source_label": "early blight",
            "proposed_model_label": "Potato___Early_blight", "published_images": 2}


class Response(io.BytesIO):
    def __init__(self, payload, status=200, headers=None):
        super().__init__(payload)
        self.status = status
        self.headers = headers or {}


class FieldAcquisitionTests(unittest.TestCase):
    def test_completed_manual_zip_is_verified_without_downloading(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "earlyblt.zip"
            payload = b"already downloaded"
            path.write_bytes(payload)
            with patch.object(acquisition.urllib.request, "urlopen") as request:
                result = acquisition.download(spec_for(payload), path)
            request.assert_not_called()
            self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(path.read_bytes(), payload)

    def test_completed_partial_is_promoted_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "earlyblt.zip"
            part = path.with_suffix(".zip.part")
            payload = b"completed partial"
            part.write_bytes(payload)
            with patch.object(acquisition.urllib.request, "urlopen") as request:
                acquisition.download(spec_for(payload), path)
            request.assert_not_called()
            self.assertEqual(path.read_bytes(), payload)
            self.assertFalse(part.exists())

    def test_resume_and_ignored_range_produce_exact_bytes(self):
        payload = b"0123456789"
        for honors_range in (True, False):
            with self.subTest(honors_range=honors_range), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "earlyblt.zip"
                path.with_suffix(".zip.part").write_bytes(payload[:4])
                response = Response(payload[4:], 206, {"Content-Range": "bytes 4-9/10"}) if honors_range else Response(payload)
                with patch.object(acquisition.urllib.request, "urlopen", return_value=response) as request:
                    acquisition.download(spec_for(payload), path)
                self.assertEqual(request.call_args.args[0].get_header("Range"), "bytes=4-")
                self.assertEqual(path.read_bytes(), payload)

    def test_short_response_retries_from_saved_bytes(self):
        payload = b"0123456789"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "earlyblt.zip"
            responses = [Response(payload[:4]), Response(payload[4:], 206, {"Content-Range": "bytes 4-9/10"})]
            with patch.object(acquisition.urllib.request, "urlopen", side_effect=responses) as request, \
                    patch.object(acquisition.time, "sleep"):
                acquisition.download(spec_for(payload), path)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(request.call_args.args[0].get_header("Range"), "bytes=4-")
            self.assertEqual(path.read_bytes(), payload)

    def test_wrong_range_keeps_partial_and_never_promotes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "earlyblt.zip"
            part = path.with_suffix(".zip.part")
            part.write_bytes(b"0123")
            response = Response(b"56789", 206, {"Content-Range": "bytes 5-9/10"})
            with patch.object(acquisition.urllib.request, "urlopen", return_value=response), self.assertRaises(ValueError):
                acquisition.download(spec_for(b"0123456789"), path)
            self.assertEqual(part.read_bytes(), b"0123")
            self.assertFalse(path.exists())

    def test_bad_checksum_or_size_never_replaces_existing_archive(self):
        for payload in (b"wrong", b"wrong length"):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "earlyblt.zip"
                path.write_bytes(payload)
                with patch.object(acquisition.urllib.request, "urlopen") as request, self.assertRaises(ValueError):
                    acquisition.download(spec_for(b"right"), path)
                request.assert_not_called()
                self.assertEqual(path.read_bytes(), payload)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "earlyblt.zip"
            with patch.object(acquisition.urllib.request, "urlopen", return_value=Response(b"wrong")), self.assertRaises(ValueError):
                acquisition.download(spec_for(b"right"), path)
            self.assertFalse(path.exists())
            self.assertEqual(path.with_suffix(".zip.part").read_bytes(), b"wrong")

    def test_symlinked_destination_or_partial_never_touches_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "private.txt"
            target.write_bytes(b"keep me")
            for name in ("earlyblt.zip", "earlyblt.zip.part"):
                link = root / name
                link.symlink_to(target)
                with self.assertRaises(ValueError):
                    acquisition.download(spec_for(b"payload"), root / "earlyblt.zip")
                self.assertEqual(target.read_bytes(), b"keep me")
                link.unlink()

    def test_source_identity_or_license_change_is_rejected(self):
        source = {"record_id": 123, "license_id": "cc-by-4.0", "files": [spec_for(b"data")]}
        record = {"id": 123, "metadata": {"license": {"id": "cc-by-4.0"}},
                  "files": [{"key": "earlyblt.zip", "size": 4, "checksum": "md5:" + source["files"][0]["md5"]}]}
        acquisition.verify_source_record(source, record)
        for field in ("license", "size", "checksum", "duplicate", "record"):
            changed = copy.deepcopy(record)
            if field == "license":
                changed["metadata"]["license"]["id"] = "cc-by-nc-4.0"
            elif field == "record":
                changed["id"] = 124
            elif field == "duplicate":
                changed["files"] *= 2
            else:
                changed["files"][0][field] = 1 if field == "size" else "md5:other"
            with self.subTest(field=field), self.assertRaises(ValueError):
                acquisition.verify_source_record(source, changed)

    def test_inventory_is_not_extraction_or_label_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "source.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("photos/A.JPG", b"not yet decoded")
                bundle.writestr("photos/a.jpg", b"case alias must remain a separate entry")
                bundle.writestr("__MACOSX/._a.jpg", b"metadata")
                bundle.writestr("photos/._b.jpg", b"metadata")
                bundle.writestr("README.txt", b"description")
            rows = acquisition.inventory(archive, spec_for(archive.read_bytes()))
            self.assertEqual(len(rows), 2)
            self.assertEqual({row["archive_member"] for row in rows}, {"photos/A.JPG", "photos/a.jpg"})
            self.assertTrue(all(row["split"] == "unassigned" for row in rows))
            self.assertTrue(all(row["review_status"] == "pending_image_and_duplicate_audit" for row in rows))
            self.assertFalse((Path(directory) / "photos").exists())

    def test_unsafe_or_symlinked_archive_members_are_rejected(self):
        for name in ("../escape.jpg", "/absolute.jpg", "folder\\escape.jpg", "link.jpg"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                archive = Path(directory) / "source.zip"
                entry = zipfile.ZipInfo(name)
                if name == "link.jpg":
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr(entry, b"payload")
                with self.assertRaises(ValueError):
                    acquisition.inventory(archive, spec_for(archive.read_bytes()))

    def fixture(self, root):
        source = json.loads(acquisition.CATALOG.read_text())["irish_potato"]
        data = root / "AI-Crop-Data"
        destination = data / "candidate-sources" / source["directory_name"]
        destination.mkdir(parents=True)
        for index, spec in enumerate(source["files"]):
            archive = destination / spec["name"]
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(f"leaf-{index}.jpg", b"synthetic fixture")
            replacement = spec_for(archive.read_bytes(), spec["name"])
            spec.update(bytes=replacement["bytes"], md5=replacement["md5"], published_images=1)
        catalog = root / "catalog.json"
        catalog.write_text(json.dumps({"irish_potato": source}))
        for relative in ("manifests/train.csv", "manifests/test.csv", "models/best.pt", "project.json"):
            path = data / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"existing project data")
        return data, destination, catalog

    def test_offline_verification_preserves_models_splits_and_manual_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data, destination, catalog = self.fixture(root)
            before = {path: path.read_bytes() for path in data.rglob("*") if path.is_file()}
            args = argparse.Namespace(source="irish_potato", data_dir=data, download=False, verify_existing=True)
            with patch.object(acquisition, "CATALOG", catalog), patch.object(acquisition.urllib.request, "urlopen") as request, \
                    contextlib.redirect_stdout(io.StringIO()):
                acquisition.main(args)
                acquisition.main(args)
            request.assert_not_called()
            for path, payload in before.items():
                self.assertEqual(path.read_bytes(), payload)
            report = json.loads((destination / "acquisition.json").read_text())
            self.assertEqual(report["status"], "archives_verified_inventory_created")
            self.assertTrue(report["publisher_counts_match"])
            for flag in ("training_ready", "images_decoded", "duplicates_audited", "independent_groups_assigned",
                         "training_performed", "existing_manifests_changed", "source_metadata_checked_online_this_run"):
                self.assertFalse(report[flag])
            with (destination / "inventory.csv").open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 3)
            self.assertTrue((destination / "source-attribution.txt").is_file())
            self.assertIn("cc-by-4.0", (destination / "source-attribution.txt").read_text())

    def test_preview_is_read_only_without_network_or_existing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "not-created"
            args = argparse.Namespace(source="irish_potato", data_dir=data, download=False, verify_existing=False)
            with patch.object(acquisition.urllib.request, "urlopen") as request, contextlib.redirect_stdout(io.StringIO()):
                acquisition.main(args)
            request.assert_not_called()
            self.assertFalse(data.exists())

    def test_report_symlink_is_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data, destination, catalog = self.fixture(root)
            target = root / "keep.txt"
            target.write_text("keep")
            (destination / "inventory.csv.tmp").symlink_to(target)
            args = argparse.Namespace(source="irish_potato", data_dir=data, download=False, verify_existing=True)
            with patch.object(acquisition, "CATALOG", catalog), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
                acquisition.main(args)
            self.assertEqual(target.read_text(), "keep")
            self.assertFalse((destination / "acquisition.json").exists())


if __name__ == "__main__":
    unittest.main()
