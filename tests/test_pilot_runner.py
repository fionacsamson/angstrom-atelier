"""Offline checks for the long-running wrapper; no Modal calls or Git pushes."""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


spec = importlib.util.spec_from_file_location("pilot_runner", Path(__file__).resolve().parents[1] / "scripts/run-pilot.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def shell(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True,
                          capture_output=True).stdout.strip()


@pytest.fixture
def repository(tmp_path):
    shell(tmp_path, "init", "-b", "main")
    shell(tmp_path, "config", "user.name", "Offline Test")
    shell(tmp_path, "config", "user.email", "test@example.invalid")
    shell(tmp_path, "remote", "add", "origin", "git@github.com:fionacsamson/angstrom-atelier.git")
    (tmp_path / "unrelated.txt").write_text("initial\n")
    shell(tmp_path, "add", "unrelated.txt")
    shell(tmp_path, "commit", "-m", "initial")
    return tmp_path


def staged_report(root):
    path = root / "local-report/campaign-report.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Measured report\n")
    path.with_suffix(".json").write_text(json.dumps({"runs": [], "completedInitialReplicas": 0}))
    return path


def test_publish_only_owns_two_paths_and_preserves_unrelated_index(repository, monkeypatch):
    starting_head = runner.check_publish_start(repository)
    staged = staged_report(repository)
    baseline = runner.snapshot_reports(repository)
    generated = runner.replace_reports(repository, staged, baseline)
    (repository / "unrelated.txt").write_text("another collaborator's staged work\n")
    shell(repository, "add", "unrelated.txt")
    calls = []
    original = runner.git
    def no_network(repo, *args):
        if args[0] == "push":
            calls.append(args)
            return ""
        return original(repo, *args)
    monkeypatch.setattr(runner, "git", no_network)
    assert runner.publish_report(repository, generated, starting_head)
    assert set(shell(repository, "show", "--format=", "--name-only", "HEAD").splitlines()) == set(runner.REPORT_PATHS)
    assert shell(repository, "diff", "--cached", "--name-only") == "unrelated.txt"
    assert calls == [("push", "origin", f"{shell(repository, 'rev-parse', 'HEAD')}:refs/heads/main")]


def test_rejects_different_push_origin_before_commit(repository):
    shell(repository, "remote", "set-url", "--push", "origin", "https://github.com/someone/other.git")
    with pytest.raises(ValueError, match="origin"):
        runner.check_publish_destination(repository)
    assert shell(repository, "log", "--format=%s", "-1") == "initial"


def test_rejects_branch_other_than_main(repository):
    shell(repository, "checkout", "-b", "codex/work")
    with pytest.raises(ValueError, match="main"):
        runner.check_publish_destination(repository)


def test_changed_report_during_run_is_preserved(tmp_path):
    baseline = runner.snapshot_reports(tmp_path)
    target = tmp_path / runner.REPORT_PATHS[0]
    target.parent.mkdir(parents=True)
    target.write_text("new content from another writer\n")
    staged = staged_report(tmp_path)
    with pytest.raises(ValueError, match="changed while"):
        runner.replace_reports(tmp_path, staged, baseline)
    assert target.read_text() == "new content from another writer\n"
    assert not (tmp_path / runner.REPORT_PATHS[1]).exists()


def test_changed_report_before_publish_is_preserved(repository):
    starting_head = runner.check_publish_start(repository)
    staged = staged_report(repository)
    generated = runner.replace_reports(repository, staged, runner.snapshot_reports(repository))
    (repository / runner.REPORT_PATHS[0]).write_text("new changes")
    with pytest.raises(ValueError, match="before publication"):
        runner.publish_report(repository, generated, starting_head)
    assert shell(repository, "log", "--format=%s", "-1") == "initial"


@pytest.mark.parametrize("staged", [False, True])
def test_preexisting_dirty_report_rejects_publication_start(repository, staged):
    path = repository / runner.REPORT_PATHS[0]
    path.parent.mkdir(parents=True)
    path.write_text("existing work\n")
    if staged:
        shell(repository, "add", "--", runner.REPORT_PATHS[0])
    with pytest.raises(ValueError, match="pre-existing"):
        runner.check_publish_start(repository)


def test_new_commit_during_campaign_prevents_report_commit_and_push(repository, monkeypatch):
    starting_head = runner.check_publish_start(repository)
    staged = staged_report(repository)
    generated = runner.replace_reports(repository, staged, runner.snapshot_reports(repository))
    (repository / "unrelated.txt").write_text("collaborator update\n")
    shell(repository, "add", "unrelated.txt")
    shell(repository, "commit", "-m", "collaborator commit")
    with pytest.raises(ValueError, match="HEAD changed while"):
        runner.publish_report(repository, generated, starting_head)
    assert shell(repository, "log", "--format=%s", "-1") == "collaborator commit"
    assert (repository / runner.REPORT_PATHS[0]).exists()


def test_symlink_report_parent_rejected(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "docs").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        runner.snapshot_reports(tmp_path)


def test_cli_error_still_writes_truthful_partial_report(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "scripts/run-pilot.py"))
    data_dir = tmp_path / ".atelier"
    calls = []
    def fake_process(command, repo, log_path, forward_interrupt=False):
        calls.append((command, forward_interrupt))
        if "report" in command:
            output = Path(command[command.index("--output") + 1])
            output.write_text("# Measured report\n\nNo fresh frames yet.\n")
            output.with_suffix(".json").write_text(json.dumps({"runs": [], "completedInitialReplicas": 0}))
            return 0, None
        # A stale completed marker cannot override the current failed invocation.
        (data_dir / "campaign.json").write_text(json.dumps({"stopReason": "Requested production allocation completed", "runs": {}}))
        return 2, None
    monkeypatch.setattr(runner, "run_process", fake_process)
    assert runner.main(["--data-dir", str(data_dir)]) == 2
    assert len(calls) == 2
    command, forwards = calls[0]
    assert forwards and command[command.index("--max-ns") + 1] == "50"
    assert "--initial-only" not in command
    report = json.loads((tmp_path / runner.REPORT_PATHS[1]).read_text())
    assert report["pilotRunner"]["outcome"] == "failed"
    assert "partial report" in (tmp_path / runner.REPORT_PATHS[0]).read_text()


@pytest.mark.parametrize("code,signum,ns,outcome", [(0, None, 50, "allocation_complete"),
                                                    (0, None, 5, "stopped"),
                                                    (-2, 2, 50, "interrupted"),
                                                    (2, None, 50, "failed")])
def test_outcome_requires_full_nine_replica_allocation(tmp_path, code, signum, ns, outcome):
    staged = staged_report(tmp_path)
    ids = [f"run-{i}" for i in range(9)]
    staged.with_suffix(".json").write_text(json.dumps({"runs": [{"runId": rid, "simulatedNs": ns} for rid in ids]}))
    (tmp_path / "campaign.json").write_text(json.dumps({"runs": dict(enumerate(ids)), "stopReason": "Requested production allocation completed"}))
    result = runner.annotate_runner_report(staged, data_dir=tmp_path, started="2026-09-11T00:00:00Z",
        return_code=code, interrupted=signum, max_ns=50, log_path=tmp_path / "logs/pilot.log")
    assert result["outcome"] == outcome


def test_two_runner_coordinators_are_rejected(tmp_path):
    with runner.runner_lock(tmp_path):
        with pytest.raises(ValueError, match="Another pilot runner"):
            with runner.runner_lock(tmp_path):
                pytest.fail("Concurrent runner was incorrectly admitted")


def test_run_process_keeps_stdout_and_stderr_in_local_log(tmp_path):
    code, interrupted = runner.run_process([runner.sys.executable, "-c",
        "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"], tmp_path, tmp_path / "test.log")
    assert (code, interrupted) == (3, None)
    assert "out" in (tmp_path / "test.log").read_text()
    assert "err" in (tmp_path / "test.log").read_text()
