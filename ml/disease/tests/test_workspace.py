"""Organization and health checks use isolated fixtures, never the user's Downloads."""
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import organize
import workspace_health as health


class OrganizationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="AI Crop organization ")
        self.addCleanup(temporary.cleanup)
        self.downloads = Path(temporary.name) / "Downloads"
        self.project = self.downloads / "AI Crop Profit"
        self.project.mkdir(parents=True)
        (self.project / "src").mkdir()
        (self.project / "AI-Crop-Data").mkdir()
        (self.project / "package.json").write_text('{"scripts": {"dev": "node server.js"}}')
        (self.project / ".env").write_text("PRIVATE_SECRET=never_shared")
        (self.project / ".gitignore").write_text("/AI-Crop-Data/\n.env\n")
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)

    def plan(self, run="fixture"):
        with contextlib.redirect_stdout(io.StringIO()):
            return organize.plan_moves(self.project, self.downloads, run)

    def apply(self, plan):
        with contextlib.redirect_stdout(io.StringIO()):
            return organize.apply_moves(self.project, plan)

    def test_moves_only_related_files_preserves_app_and_reruns(self):
        archive = self.downloads / "AI-Crop-Validation-Review.zip"
        archive.write_bytes(b"review archive")
        folder = self.downloads / "AI-Crop-Mac-Setup"
        folder.mkdir()
        (folder / "Install.command").write_text("do not execute this file")
        unrelated = self.downloads / "mongodb-macos-aarch64-8.3.8"
        unrelated.mkdir()
        (unrelated / "binary").write_bytes(b"system dependency")
        app = {name: (self.project / name).read_bytes() for name in (".env", "package.json", ".gitignore")}
        plan = self.plan()
        self.assertTrue(archive.exists())  # preview made no moves or reports
        self.assertFalse((self.project / "AI-Crop-Data/reports").exists())
        self.assertEqual(len(plan["moves"]), 2)
        result = self.apply(plan)
        self.assertEqual(result["status"], "complete")
        self.assertFalse(archive.exists())
        self.assertFalse(folder.exists())
        self.assertEqual((unrelated / "binary").read_bytes(), b"system dependency")
        for name, payload in app.items():
            self.assertEqual((self.project / name).read_bytes(), payload)
        for item in result["moves"]:
            self.assertEqual(organize.fingerprint(Path(item["destination"])), item["identity"])
        self.assertEqual(self.plan("rerun")["moves"], [])

    def test_unknown_data_zip_is_not_assumed_to_be_potato(self):
        unknown = self.downloads / "data.zip"
        unknown.write_bytes(b"unidentified other project")
        plan = self.plan()
        self.assertEqual(plan["moves"], [])
        self.assertEqual(plan["unresolved"][0]["name"], "data.zip")
        self.assertEqual(self.apply(plan)["status"], "needs_review")
        self.assertEqual(unknown.read_bytes(), b"unidentified other project")

    def test_generic_name_is_identified_by_content_and_existing_dataset_never_overwritten(self):
        payload = b"verified source fixture"
        (self.downloads / "data.zip").write_bytes(payload)
        canonical = self.project / "AI-Crop-Data/downloads/plantvillage-data.zip"
        canonical.parent.mkdir()
        canonical.write_bytes(b"existing dataset archive")
        catalog, _ = organize.known_archive_sources()
        known = {hashlib.sha256(payload).hexdigest(): ("plantvillage", "downloads/plantvillage-data.zip")}
        with patch.object(organize, "known_archive_sources", return_value=(catalog, known)):
            plan = self.plan()
        self.assertIn("imports", plan["moves"][0]["destination"])
        self.apply(plan)
        self.assertEqual(canonical.read_bytes(), b"existing dataset archive")
        self.assertEqual(Path(plan["moves"][0]["destination"]).read_bytes(), payload)

    def test_verified_potato_archive_goes_to_canonical_folder(self):
        payload = b"verified potato fixture"
        (self.downloads / "earlyblt.zip").write_bytes(payload)
        catalog, known = organize.known_archive_sources()
        catalog["files"][0].update(bytes=len(payload), md5=hashlib.md5(payload).hexdigest())
        with patch.object(organize, "known_archive_sources", return_value=(catalog, known)):
            plan = self.plan()
        destination = self.project / "AI-Crop-Data/candidate-sources/irish-potato-8286529/earlyblt.zip"
        self.assertEqual(plan["moves"][0]["destination"], str(destination))
        self.apply(plan)
        self.assertEqual(destination.read_bytes(), payload)

    def test_dataset_review_zip_is_verified_and_imported_without_overwriting_decisions(self):
        archive = self.downloads / "AI-Crop-Dataset-Review.zip"
        archive.write_bytes(b"verified archive fixture")
        decisions = self.project / "AI-Crop-Data/reviews/dataset-review-2026-11-30/AI-Crop-Curation-Review.csv"
        decisions.parent.mkdir(parents=True)
        decisions.write_text("my reviewed decisions")
        review_files = {"AI-Crop-Curation-Review.csv": b"starter decisions",
                        "review-provenance.json": b"{}", "AI-Crop-Dataset-Review.html": b"<html>review</html>",
                        "README.txt": b"review guide"}
        plan = self.plan()
        with patch("consolidate.review_payload", return_value=review_files):
            result = self.apply(plan)
        self.assertEqual(result["annotated_review"]["status"], "imported")
        self.assertEqual(decisions.read_text(), "my reviewed decisions")
        self.assertEqual((decisions.parent / "AI-Crop-Dataset-Review.html").read_bytes(), b"<html>review</html>")
        self.assertTrue(archive.parent == self.downloads and not archive.exists())

    def test_changed_source_prevents_all_moves(self):
        source = self.downloads / "AI-Crop-Mac-Setup.zip"
        source.write_bytes(b"first")
        plan = self.plan()
        source.write_bytes(b"edited after preview")
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.apply(plan)
        self.assertTrue(source.exists())
        self.assertFalse((self.project / "AI-Crop-Data/imports").exists())

    def test_move_failure_rolls_back_prior_moves_and_records_it(self):
        for name in ("AI-Crop-Mac-Setup.zip", "AI-Crop-Validation-Review.zip"):
            (self.downloads / name).write_bytes(name.encode())
        plan = self.plan()
        original_rename = Path.rename

        def interrupted(source, destination):
            if source.parent == self.downloads and source.name == "AI-Crop-Validation-Review.zip":
                raise OSError("simulated rename failure")
            return original_rename(source, destination)

        with patch.object(Path, "rename", interrupted), self.assertRaises(OSError):
            self.apply(plan)
        for item in plan["moves"]:
            self.assertEqual(organize.fingerprint(Path(item["source"])), item["identity"])
            self.assertFalse(Path(item["destination"]).exists())
        report = json.loads((self.project / "AI-Crop-Data/reports/organization-latest.json").read_text())
        self.assertEqual(report["status"], "rolled_back")

    def test_source_tree_symlink_is_not_followed(self):
        folder = self.downloads / "AI-Crop-Mac-Setup"
        folder.mkdir()
        (folder / "private").symlink_to(self.project / ".env")
        plan = self.plan()
        self.assertEqual(plan["moves"], [])
        self.assertEqual(len(plan["unresolved"]), 1)
        self.assertNotIn("never_shared", json.dumps(plan))

    def test_symlinked_import_destination_and_unignored_data_are_refused(self):
        (self.downloads / "AI-Crop-Mac-Setup.zip").write_bytes(b"fixture")
        imports = self.project / "AI-Crop-Data/imports"
        imports.symlink_to(self.downloads, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.plan()
        imports.unlink()
        plan = self.plan()
        (self.project / ".gitignore").write_text(".env\n")
        with self.assertRaisesRegex(ValueError, "Git-ignored"):
            self.apply(plan)


class WorkspaceHealthTests(unittest.TestCase):
    def test_api_report_keeps_only_safe_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            replies = [{"status": "ok", "service": "AI Crop Intelligence Platform API", "secret": "DO_NOT_SHARE"},
                       {"isConnected": True, "uriMasked": "DO_NOT_SHARE", "counts": {"users": 123}, "connectionError": "DO_NOT_SHARE"}]
            with patch.object(health, "local_json", side_effect=replies) as request:
                result = health.local_api(Path(directory))
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["mongodb"], "connected")
            self.assertNotIn("DO_NOT_SHARE", json.dumps(result))
            self.assertNotIn("users", json.dumps(result))
            self.assertEqual(request.call_args_list[1].args[0], "https://localhost:8000/api/db/status")

    def test_api_unavailable_is_not_reported_as_working(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(health, "local_json", side_effect=OSError("private error")):
            result = health.local_api(Path(directory))
        self.assertEqual(result["status"], "not_verified")
        self.assertEqual(result["mongodb"], "not_checked")
        self.assertNotIn("private error", json.dumps(result))

    def test_json_request_does_not_follow_redirects(self):
        visited = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                visited.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/other")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaises(ValueError):
                health.local_json(f"http://127.0.0.1:{server.server_port}/health", ssl.create_default_context())
            self.assertEqual(visited, ["/health"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_manifest_check_detects_missing_and_escaping_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "manifests").mkdir()
            manifest = root / "manifests/test.csv"
            manifest.write_text("path,label\nimages/missing.jpg,A\n")
            report = {"manifest_sha256": {"test.csv": "unused for path-only check"}}
            result = health.manifest_paths(root, report, {"files_sha256": {}})
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["missing_image_paths"], 1)
            self.assertFalse(result["image_pixels_read"])
            manifest.write_text("path,label\n../outside.jpg,A\n")
            with self.assertRaisesRegex(ValueError, "escapes"):
                health.manifest_paths(root, report, {"files_sha256": {}})

    def test_command_output_is_private_and_failure_or_timeout_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            logs = root / "reports"
            with contextlib.redirect_stdout(io.StringIO()):
                result = health.run_logged(root, logs, "failure", [sys.executable, "-c", "print('PRIVATE_VALUE'); raise SystemExit(2)"])
                timeout = health.run_logged(root, logs, "timeout", [sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.1)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["exit_code"], 2)
            self.assertNotIn("PRIVATE_VALUE", json.dumps(result))
            self.assertEqual((root / result["log"]).stat().st_mode & 0o777, 0o600)
            self.assertEqual(timeout["status"], "timed_out")

    def test_missing_runtime_or_packages_never_produces_all_passed(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "AI-Crop-Data").mkdir()
            (project / "package.json").write_text('{"scripts": {}}')
            (project / "server.ts").write_text("function diagnosePlantPathology() {}\nconst sym = (params.symptoms || '')")
            (project / ".env").write_text("PRIVATE_SECRET=DO_NOT_SHARE")
            (project / ".gitignore").write_text("AI-Crop-Data/\n.env\n")
            subprocess.run(["git", "init", "-q", str(project)], check=True)
            with patch.object(health.shutil, "which", return_value=None), \
                    patch.object(health, "local_api", return_value={"status": "not_verified", "mongodb": "not_checked"}), \
                    contextlib.redirect_stdout(io.StringIO()):
                result = health.check_workspace(project)
            self.assertEqual(result["status"], "needs_attention")
            self.assertEqual(result["checks"]["ml_runtime"]["status"], "missing_environment")
            self.assertFalse(result["production_ready"])
            self.assertEqual(result["website_disease_integration"], "symptom_rules_not_trained_checkpoint")
            self.assertNotIn("DO_NOT_SHARE", json.dumps(result))
            self.assertTrue((project / "AI-Crop-Data/reports/workspace-health.json").exists())


if __name__ == "__main__":
    unittest.main()
