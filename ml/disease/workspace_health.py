"""Check the consolidated website and ML setup without training or test inference."""
from __future__ import annotations

import argparse
import contextlib
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import signal
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

from consolidate import atomic_write, ensure_plain_path
from project import check_data, check_runtime, digest, inside, load_config

ROOT = Path(__file__).resolve().parents[2]


def run_logged(project, logs, name, command, timeout=600):
    ensure_plain_path(project, logs / (name + ".log"))
    logs.mkdir(parents=True, exist_ok=True)
    output = logs / (name + ".log")
    print(f"Checking {name}...", flush=True)
    timed_out = False
    with output.open("wb") as handle:
        os.chmod(output, 0o600)
        try:
            process = subprocess.Popen(command, cwd=project, stdout=handle, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        except OSError:
            return {"status": "unavailable", "log": str(output.relative_to(project))}
        started = time.monotonic()
        while True:
            remaining = timeout - (time.monotonic() - started)
            try:
                code = process.wait(timeout=max(0, min(15, remaining)))
                break
            except subprocess.TimeoutExpired:
                if remaining > 15:
                    print(f"  {name} is still running; log: {output.relative_to(project)}", flush=True)
                    continue
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=3)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                code = process.returncode
                break
    return {"status": "timed_out" if timed_out else "passed" if code == 0 else "failed",
            "exit_code": code, "log": str(output.relative_to(project))}


def manifest_paths(data, preparation, plan):
    """Check path existence only; never decode or infer on reserved test images."""
    counts, missing = {}, []
    paths = [(data / "manifests" / name) for name in preparation["manifest_sha256"] if name.endswith(".csv")]
    paths += [(data / "adaptation/v1" / name) for name in plan["files_sha256"]
              if name in {"field_train.csv", "field_val.csv"}]
    for manifest in paths:
        count = 0
        with manifest.open(newline="") as handle:
            for row in csv.DictReader(handle):
                path = inside(data, row["path"])
                count += 1
                if not path.is_file():
                    missing.append(row["path"])
        counts[str(manifest.relative_to(data))] = count
    return {"status": "passed" if not missing else "failed", "rows": counts,
            "missing_image_paths": len(missing), "missing_examples": missing[:10], "image_pixels_read": False}


def ml_check(data):
    import torch
    from benchmark import ARCHITECTURE, challenger, validate_checkpoint
    from train import device_for

    config = load_config(data)
    preparation, plan = check_data(data, config)
    with contextlib.redirect_stdout(io.StringIO()):
        selected = check_runtime(data, config)
    paths = manifest_paths(data, preparation, plan)
    classes = json.loads((data / "manifests/classes.json").read_text())
    candidates = []
    torch.set_num_threads(2)
    device = device_for("auto")
    for path in sorted((data / "models").glob("efficientnet-b0-benchmark-*/best.pt")):
        relative = str(path.relative_to(data))
        try:
            path = inside(data, relative)
            saved = torch.load(path, weights_only=True, map_location="cpu")
            validate_checkpoint(saved, classes, preparation, digest(data / "adaptation/v1/plan.json"), ARCHITECTURE)
            model = challenger(len(classes), pretrained=False).to(device).eval()
            model.load_state_dict(saved["state_dict"], strict=True)
            with torch.inference_mode():
                output = model(torch.zeros(1, 3, 224, 224, device=device))
            if output.shape != (1, len(classes)) or not torch.isfinite(output).all():
                raise ValueError("Candidate forward pass failed")
            candidates.append({"checkpoint": relative, "status": "passed", "sha256": digest(path),
                               "architecture": ARCHITECTURE, "classes": len(classes), "selected_for_website": False})
            del model, saved
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            candidates.append({"checkpoint": relative, "status": "failed", "reason": type(error).__name__})
    return {"status": "passed" if paths["status"] == "passed" and all(c["status"] == "passed" for c in candidates) else "failed",
            "selected_model": selected, "image_paths": paths, "efficientnet_candidates": candidates,
            "training_performed": False, "test_inference_performed": False, "accuracy_measured": False}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Local health checks do not follow redirects")


def local_json(url, context):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                        urllib.request.HTTPSHandler(context=context))
    with opener.open(url, timeout=8) as response:
        if response.status != 200:
            raise ValueError("Non-success health response")
        raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("Unexpectedly large health response")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("Expected JSON object")
        return result


def local_api(project):
    # TLS remains verified. Trust only an existing local certificate for localhost.
    context = ssl.create_default_context()
    cert = next((project / name for name in ("certs/localhost.pem", ".certs/localhost.pem")
                 if (project / name).is_file()), None)
    if cert:
        try:
            context.load_verify_locations(cafile=str(cert))
            context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        except (OSError, ssl.SSLError):
            return {"status": "tls_certificate_error", "mongodb": "not_checked"}
    attempts = []
    for base in ("https://localhost:8000", "http://localhost:8000"):
        try:
            payload = local_json(base + "/api/health", context)
            if payload.get("status") != "ok" or payload.get("service") != "AI Crop Intelligence Platform API":
                attempts.append({"url": base, "result": "unexpected_service"})
                continue
            result = {"status": "passed", "url": base, "api_status": "ok",
                      "service": payload["service"], "tls_verified": base.startswith("https:")}
            try:
                database = local_json(base + "/api/db/status", context)
                # Never include connection strings, collection/user data or raw errors.
                result["mongodb"] = "connected" if database.get("isConnected") is True else "not_connected"
            except (OSError, ValueError, urllib.error.URLError):
                result["mongodb"] = "not_checked"
            return result
        except (OSError, ValueError, urllib.error.URLError) as error:
            reason = getattr(error, "reason", error)
            attempts.append({"url": base, "result": "tls_verification_failed" if isinstance(reason, ssl.SSLError)
                             else "not_reachable_or_invalid_response"})
    return {"status": "not_verified", "attempts": attempts, "mongodb": "not_checked",
            "next_step": "Start the website with npm run dev in another terminal; rerun this check"}


def check_workspace(project, install_missing=False, download_missing=False):
    project = project.resolve(strict=True)
    data = project / "AI-Crop-Data"
    ensure_plain_path(project, data)
    if not data.is_dir():
        raise ValueError("Consolidate AI-Crop-Data into the original project first")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    logs = data / "reports" / f"health-{run_id}"
    package = json.loads((project / "package.json").read_text())
    checks = {}
    checks["project_files"] = {"status": "passed" if all((project / p).exists() for p in
                              ("src", "server.ts", "package-lock.json", "ml/disease", "AI-Crop-Start.command")) else "missing_files"}
    checks["local_environment"] = {"status": "present" if (project / ".env").is_file() else "missing",
                                   "values_read_or_reported": False}
    organization = data / "reports/organization-latest.json"
    if organization.is_file():
        previous = json.loads(organization.read_text())
        checks["download_organization"] = {"status": "passed" if previous["status"] == "complete" else "needs_review",
                                           "moved_items": len(previous.get("completed", [])),
                                           "unresolved": previous.get("unresolved", []), "run_id": previous["run_id"]}
    review = data / "reviews/dataset-review-2026-11-30/AI-Crop-Dataset-Review.html"
    checks["dataset_review"] = {"status": "present" if review.is_file() else "missing_annotated_review"}
    ignored = subprocess.run(["git", "check-ignore", "-q", "AI-Crop-Data/reports/probe"], cwd=project)
    tracked = subprocess.run(["git", "ls-files", "-z", "--", "AI-Crop-Data", ".env", "certs", ".certs"],
                             cwd=project, capture_output=True, check=False)
    checks["local_data_git_protection"] = {"status": "passed" if ignored.returncode == 0 and tracked.returncode == 0
                                           and not tracked.stdout else "needs_attention"}
    node, npm = shutil.which("node"), shutil.which("npm")
    checks["node_npm"] = {"status": "present" if node and npm else "missing"}
    if node:
        checks["node_version"] = run_logged(project, logs, "node-version", [node, "--version"], timeout=15)
    tools_present = all((project / "node_modules/.bin" / name).is_file() for name in ("vite", "tsx", "tsc", "esbuild"))
    if npm and install_missing and not tools_present:
        checks["website_install"] = run_logged(project, logs, "npm-ci", [npm, "ci", "--no-audit", "--no-fund"], timeout=1200)
        tools_present = all((project / "node_modules/.bin" / name).is_file() for name in ("vite", "tsx", "tsc", "esbuild"))
    checks["website_packages"] = {"status": "present" if tools_present else "missing"}
    if npm and tools_present:
        for name, script in (("typescript", "lint"), ("website_build", "build:full" if "build:full" in package.get("scripts", {}) else "build")):
            checks[name] = (run_logged(project, logs, name, [npm, "run", script]) if script in package.get("scripts", {})
                            else {"status": "not_configured"})
    else:
        checks["website_build"] = {"status": "not_run", "next_step": "Install Node/npm and run with --install-missing"}
    python = project / ".venv-disease/bin/python"
    if python.is_file():
        checks["ml_runtime"] = run_logged(project, logs, "ml-runtime", [str(python), "-u", str(project / "ml/disease/workspace_health.py"),
                                                                   "--ml-only", "--data-dir", str(data)])
        if checks["ml_runtime"]["status"] == "passed":
            try:
                checks["ml_runtime"]["details"] = json.loads((project / checks["ml_runtime"]["log"]).read_text())
                if checks["ml_runtime"]["details"]["status"] != "passed":
                    checks["ml_runtime"]["status"] = "failed"
            except (ValueError, KeyError):
                checks["ml_runtime"]["status"] = "unreadable_report"
        source = json.loads((project / "ml/disease/field-sources.json").read_text())["irish_potato"]
        candidate = data / "candidate-sources" / source["directory_name"]
        missing = [item["name"] for item in source["files"] if not (candidate / item["name"]).is_file()]
        if not missing or download_missing:
            mode = "--download" if download_missing else "--verify-existing"
            checks["potato_archives"] = run_logged(project, logs, "potato-archives", [str(python), "-u",
                                                   str(project / "ml/disease/acquire_field.py"), "--data-dir", str(data), mode], timeout=14400)
            if checks["potato_archives"]["status"] == "passed":
                acquisition = json.loads((candidate / "acquisition.json").read_text())
                checks["potato_archives"].update(image_entries=acquisition["image_entries"],
                    publisher_counts_match=acquisition["publisher_counts_match"], training_ready=False)
                if not acquisition["publisher_counts_match"]:
                    checks["potato_archives"]["status"] = "needs_review"
        else:
            checks["potato_archives"] = {"status": "missing", "missing_files": missing,
                                        "next_step": "Rerun organizer with --apply --check --download-missing"}
    else:
        checks["ml_runtime"] = {"status": "missing_environment", "next_step": "Run the consolidation setup"}
        checks["potato_archives"] = {"status": "not_verified"}
    print("Checking the running local API and MongoDB status...", flush=True)
    checks["local_api"] = local_api(project)
    source_text = (project / "server.ts").read_text() if (project / "server.ts").is_file() else ""
    integration = ("symptom_rules_not_trained_checkpoint" if "function diagnosePlantPathology" in source_text
                   and "const sym = (params.symptoms" in source_text else "unknown_requires_end_to_end_validation")
    allowed = {"passed", "present"}
    passed = all(item["status"] in allowed for item in checks.values()) and checks["local_api"].get("mongodb") == "connected"
    report = {"status": "setup_checks_passed" if passed else "needs_attention", "project": str(project),
              "checked_at": datetime.now(timezone.utc).isoformat(), "checks": checks,
              "website_disease_integration": integration, "production_ready": False,
              "training_performed": False, "test_inference_performed": False,
              "not_tested": ["login/signup/OTP flows", "paid or external API behavior", "field accuracy", "browser UI interactions"]}
    for filename in (f"workspace-health-{run_id}.json", "workspace-health.json"):
        target = data / "reports" / filename
        ensure_plain_path(project, target)
        atomic_write(target, (json.dumps(report, indent=2) + "\n").encode())
    print(json.dumps(report, indent=2), flush=True)
    print(f"Report: {data / 'reports/workspace-health.json'}", flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, default=ROOT)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "AI-Crop-Data")
    parser.add_argument("--ml-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.ml_only:
        print(json.dumps(ml_check(args.data_dir.expanduser().resolve()), indent=2))
    else:
        check_workspace(args.project_dir.expanduser())
