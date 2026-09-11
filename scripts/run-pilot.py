#!/usr/bin/env python3
"""Run the bounded local pilot and optionally publish only its measured report.

No scheduler, credential handling, automatic reset, or spending policy lives here.
The backend CLI remains the single owner of admission, reservations and recovery.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import uuid


REPORT_PATHS = ("docs/validation/campaign-report.md", "docs/validation/campaign-report.json")
EXPECTED_REPOSITORY = "fionacsamson/angstrom-atelier"


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    if path.is_symlink():
        raise ValueError(f"Report destination is a symlink: {path.name}")
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def report_paths(repo):
    for directory in [repo / "docs", repo / "docs/validation"]:
        if directory.is_symlink():
            raise ValueError("Report directories must not be symlinks")
    return [repo / relative for relative in REPORT_PATHS]


def snapshot_reports(repo):
    return {str(path.relative_to(repo)): digest(path) for path in report_paths(repo)}


def git(repo, *arguments):
    return subprocess.run(["git", "-C", str(repo), *arguments], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


def expected_origin(url):
    return url in {
        f"https://github.com/{EXPECTED_REPOSITORY}",
        f"https://github.com/{EXPECTED_REPOSITORY}.git",
        f"git@github.com:{EXPECTED_REPOSITORY}",
        f"git@github.com:{EXPECTED_REPOSITORY}.git",
        f"ssh://git@github.com/{EXPECTED_REPOSITORY}",
        f"ssh://git@github.com/{EXPECTED_REPOSITORY}.git",
    }


def check_publish_destination(repo):
    if Path(git(repo, "rev-parse", "--show-toplevel")).resolve() != repo.resolve():
        raise ValueError("The runner must operate at its own repository root")
    if git(repo, "symbolic-ref", "--quiet", "--short", "HEAD") != "main":
        raise ValueError("Report publication requires the existing main branch")
    for args in [("remote", "get-url", "--all", "origin"),
                 ("remote", "get-url", "--push", "--all", "origin")]:
        urls = git(repo, *args).splitlines()
        if len(urls) != 1 or not expected_origin(urls[0]):
            raise ValueError("Report publication requires origin to be fionacsamson/angstrom-atelier on GitHub")


def check_publish_start(repo):
    check_publish_destination(repo)
    if git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--", *REPORT_PATHS):
        raise ValueError("Report publication cannot start with pre-existing uncommitted or staged changes in the two report paths")
    return git(repo, "rev-parse", "HEAD")


def replace_reports(repo, staged, baseline):
    paths = report_paths(repo)
    if snapshot_reports(repo) != baseline:
        raise ValueError("A campaign report changed while the campaign ran; generated reports remain in the local data directory")
    payloads = [staged.read_bytes(), staged.with_suffix(".json").read_bytes()]
    for path, payload in zip(paths, payloads):
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".campaign-report-", delete=False) as handle:
            pending = Path(handle.name)
            handle.write(payload)
        try:
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)
    return snapshot_reports(repo)


def publish_report(repo, generated, starting_head):
    check_publish_destination(repo)
    if git(repo, "rev-parse", "HEAD") != starting_head:
        raise ValueError("HEAD changed while the campaign ran; the generated report remains local and no report commit or push was attempted")
    if snapshot_reports(repo) != generated:
        raise ValueError("A generated report changed before publication; no commit or push was attempted")
    git(repo, "add", "--", *REPORT_PATHS)
    if git(repo, "rev-parse", "HEAD") != starting_head or snapshot_reports(repo) != generated:
        raise ValueError("The checkout changed during publication checks; generated report files remain local and no push was attempted")
    changed = git(repo, "diff", "--cached", "--name-only", "--", *REPORT_PATHS)
    publish_head = starting_head
    if changed:
        # --only commits these paths from the working tree, preserving unrelated
        # staged changes even when another collaborator is working in this checkout.
        git(repo, "commit", "--only", "-m", "docs: record measured pilot campaign outcome", "--", *REPORT_PATHS)
        publish_head = git(repo, "rev-parse", "HEAD")
        if git(repo, "rev-parse", f"{publish_head}^") != starting_head:
            raise ValueError("HEAD changed during the report commit; the report commit remains local and no push was attempted")
    check_publish_destination(repo)
    if git(repo, "rev-parse", "HEAD") != publish_head:
        raise ValueError("HEAD changed after the report commit; the report remains local and no push was attempted")
    # Pin the expected commit rather than pushing a later collaborator commit if
    # HEAD changes between the final check and Git's network operation.
    git(repo, "push", "origin", f"{publish_head}:refs/heads/main")
    return bool(changed)


@contextmanager
def runner_lock(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "pilot-runner.lock").open("a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another pilot runner is active for this local data directory") from None
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def run_process(command, repo, log_path, forward_interrupt=False):
    """Keep the parent alive to write a report after CLI cancellation completes."""
    interrupted = None
    handlers = {}
    with log_path.open("a", buffering=1) as log:
        log.write(f"\n[{timestamp()}] {' '.join(command[:4])}\n")
        child = subprocess.Popen(command, cwd=repo, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
        def forward(signum, _frame):
            nonlocal interrupted
            if interrupted is None:
                interrupted = signum
                print("Stopping the campaign through the CLI; waiting for its durable cleanup.", flush=True)
                try:
                    os.killpg(child.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        if forward_interrupt:
            for signum in [signal.SIGINT, signal.SIGTERM]:
                handlers[signum] = signal.signal(signum, forward)
        try:
            code = child.wait()
        finally:
            for signum, previous in handlers.items():
                signal.signal(signum, previous)
    return code, interrupted


def annotate_runner_report(staged, *, data_dir, started, return_code, interrupted,
                           max_ns, log_path):
    data = json.loads(staged.with_suffix(".json").read_text())
    campaign_path = data_dir / "campaign.json"
    state = json.loads(campaign_path.read_text()) if campaign_path.exists() else {}
    reason = state.get("stopReason")
    cohort = set(state.get("runs", {}).values())
    rows = [row for row in data.get("runs", []) if row.get("runId") in cohort]
    allocation_complete = (return_code == 0 and not interrupted and len(cohort) == 9
                           and len(rows) == 9 and all(row.get("simulatedNs", 0) >= max_ns - 1e-6 for row in rows)
                           and reason == "Requested production allocation completed")
    if interrupted:
        outcome = "interrupted"
        explanation = "The campaign was interrupted. This is a partial report of durable recorded results."
    elif return_code != 0:
        outcome = "failed"
        explanation = "The campaign CLI exited with an error. This is a partial report; completion is not claimed."
    elif allocation_complete:
        outcome = "allocation_complete"
        explanation = "All nine replicas reached the requested simulated-time allocation. Scientific interpretation and any failed or unresolved measurements remain separate."
    else:
        outcome = "stopped"
        explanation = "The bounded campaign stopped before the full requested allocation. This report preserves the measured partial results."
    runner = {"startedAt": started, "finishedAt": timestamp(), "campaignReturnCode": return_code,
              "interruptedBySignal": interrupted, "outcome": outcome, "explanation": explanation,
              "campaignStopReason": reason, "requestedNsPerReplica": max_ns,
              "targetReplicaCount": 9, "logFile": str(log_path.relative_to(data_dir))}
    data["pilotRunner"] = runner
    staged.with_suffix(".json").write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    prefix = f"# Pilot campaign execution\n\n{explanation}\n\nOutcome: **{outcome}**. CLI exit code: {return_code}.\n\n"
    if reason:
        prefix += "Recorded stop reason: " + reason.replace("\n", " ") + ".\n\n"
    staged.write_text(prefix + staged.read_text())
    return runner


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--data-dir", type=Path, help="Existing pilot data; defaults to ANGSTROM_DATA_DIR or .atelier")
    result.add_argument("--wall-seconds", type=int, default=1800, choices=range(10, 1801), metavar="10..1800")
    result.add_argument("--max-ns", type=int, default=50, choices=range(5, 51, 5))
    result.add_argument("--max-invocations", type=int, default=100)
    result.add_argument("--publish-report", action="store_true", help="Commit only the two generated report files and push the verified main/origin")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if args.max_invocations <= 0:
        parser().error("--max-invocations must be positive")
    repo = Path(__file__).resolve().parents[1]
    data_dir = (args.data_dir or Path(os.environ.get("ANGSTROM_DATA_DIR", repo / ".atelier"))).resolve()
    try:
        with runner_lock(data_dir):
            starting_head = check_publish_start(repo) if args.publish_report else None
            baseline = snapshot_reports(repo)
            tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
            log_path = data_dir / "logs" / f"pilot-{tag}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            staged = data_dir / "reports" / f"pilot-{tag}" / "campaign-report.md"
            staged.parent.mkdir(parents=True, exist_ok=True)
            base = [sys.executable, "-m", "backend.cli", "--data-dir", str(data_dir)]
            print(f"Running the bounded campaign. Log: {log_path}\nCurrent snapshots: {data_dir / 'reports/campaign.md'}", flush=True)
            started = timestamp()
            code, interrupted = run_process(base + ["campaign", "--wall-seconds", str(args.wall_seconds),
                "--max-ns", str(args.max_ns), "--max-invocations", str(args.max_invocations)], repo, log_path, True)
            report_code, _ = run_process(base + ["report", "--output", str(staged)], repo, log_path)
            if report_code != 0:
                raise ValueError(f"Final report generation failed; durable campaign data and logs remain at {data_dir}")
            outcome = annotate_runner_report(staged, data_dir=data_dir, started=started, return_code=code,
                interrupted=interrupted, max_ns=args.max_ns, log_path=log_path)
            generated = replace_reports(repo, staged, baseline)
            print(f"Measured report: {repo / REPORT_PATHS[0]}\nCampaign outcome: {outcome['outcome']}", flush=True)
            if args.publish_report:
                publish_report(repo, generated, starting_head)
                print("Pushed the campaign report to fionacsamson/angstrom-atelier on main.", flush=True)
            return 128 + interrupted if interrupted else (code if code >= 0 else 128 - code)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        # Avoid echoing Git stderr, which can contain credential-bearing remotes.
        detail = str(exc) if not isinstance(exc, subprocess.CalledProcessError) else "Git verification or publication failed; no pull, merge, reset or force push was attempted"
        print(f"Pilot runner: {detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
