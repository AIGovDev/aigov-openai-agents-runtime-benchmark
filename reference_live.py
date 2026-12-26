"""Reproduce the host-bound tool against native Core + a disposable local PostgreSQL.

Separate from the frozen historical benchmark: tests only the governed path.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import aigov_py
from agents import set_tracing_disabled
from aigov_py.trusted import Decision, Integration, migrate

from benchmark import port
from reference_tool import HostBinding, bind_registered_write
from test_reference_tool import CONFIG, SPEC, FixtureArgs, run_call

EXPECTED_TREE = "72694ade6b4f9f3acae7c772772ca5cb3abe33ef"


def _run(*command: str):
    return subprocess.run(
        command, check=True, capture_output=True, text=True, timeout=90
    )


def _git(source: Path, *args: str) -> str:
    return _run("git", "-C", str(source), *args).stdout.strip()


@contextmanager
def native_runtime(root: Path, binary: Path, pg: Path, pg_share: Path):
    data = root / "pg"
    core_port, pg_port = port(), port()
    while pg_port == core_port:
        pg_port = port()
    _run(
        str(pg / "initdb"),
        "-D",
        str(data),
        "-L",
        str(pg_share),
        "-A",
        "trust",
        "-U",
        "postgres",
        "--no-locale",
        "-E",
        "UTF8",
    )
    _run(
        str(pg / "pg_ctl"),
        "-D",
        str(data),
        "-l",
        str(root / "pg.log"),
        "-o",
        f"-h 127.0.0.1 -p {pg_port} -c unix_socket_directories=''",
        "-w",
        "start",
    )
    proc = None
    try:
        built = CONFIG.generate(root / "core")
        ledger = root / "ledger"
        ledger.mkdir()
        url = f"http://127.0.0.1:{core_port}"
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(root),
            "LANG": "C.UTF-8",
            "RUST_LOG": "warn",
            **built["env"],
            "AIGOV_BIND": f"127.0.0.1:{core_port}",
            "AIGOV_DATABASE_URL": f"postgresql://postgres@127.0.0.1:{pg_port}/postgres",
            "AIGOV_LEDGER_DIR": str(ledger),
        }
        log_path = root / "core.log"
        with log_path.open("w", encoding="utf-8") as log:
            proc = subprocess.Popen(
                [str(binary)], cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT
            )
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"Native Core exited: {log_path.read_text()[-1000:]}"
                    )
                try:
                    with urllib.request.urlopen(url + "/health", timeout=1) as response:
                        health = json.load(response)
                    break
                except OSError:
                    time.sleep(0.25)
            else:
                raise RuntimeError("native Core health timed out")
            if health.get("ok") is not True:
                raise RuntimeError("unexpected health response")
            yield url, built["state"], health.get("build_revision")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        _run(str(pg / "pg_ctl"), "-D", str(data), "-m", "fast", "-w", "stop")


def readback(target: Path) -> tuple[str, int]:
    with sqlite3.connect(target.as_uri() + "?mode=ro", uri=True) as db:
        return db.execute(
            "SELECT value,effects FROM target WHERE id='record-1'"
        ).fetchone()


def live_case(root: Path, url: str, state: dict, case: str):
    root.mkdir()
    target = root / "target.sqlite"
    with sqlite3.connect(target) as db:
        db.execute(
            "CREATE TABLE target(id TEXT PRIMARY KEY, value TEXT, effects INTEGER)"
        )
        db.execute("INSERT INTO target VALUES('record-1','initial',0)")
    out_dir = root / "executor"
    out_dir.mkdir()
    migrate(out_dir / "executor.sqlite", backup_dir=None)
    dispatches = 0

    def perform(tool: str, arguments: dict, execution_id: str):
        nonlocal dispatches
        dispatches += 1
        assert tool == SPEC.name
        if case == "performer_refusal":
            return {"success": False, "blocked_reason": "known_fixture_refusal"}
        with sqlite3.connect(target.as_uri() + "?mode=rw", uri=True) as db:
            changed = db.execute(
                "UPDATE target SET value=?, effects=effects+1 WHERE id=?",
                (arguments["value"], arguments["resource_id"]),
            ).rowcount
        return {"success": changed == 1, "data": {"updated": changed}}

    integration = Integration(CONFIG, url, state, out_dir, perform)
    args = {"resource_id": "record-1", "value": "approved"}
    call_id = "host-pending"
    request = integration.request_approval(SPEC.name, args, call_id)
    assert request.decision == Decision.ALLOW and request.event_id
    approval_id = "missing-approval"
    if case != "missing":
        approval = integration.approve("operator", request, SPEC.name, args, call_id)
        assert approval.decision == Decision.ALLOW and approval.event_id
        approval_id = approval.event_id
        if case == "revoked":
            revoke = integration.revoke("operator", approval_id, "synthetic_fixture")
            assert revoke.decision == Decision.ALLOW
    # Binding comes from a trusted operator, not SDK function-call arguments.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        call_integration = (
            Integration(
                CONFIG,
                f"http://127.0.0.1:{sock.getsockname()[1]}",
                state,
                out_dir,
                perform,
                run_id=integration.run_id,
            )
            if case == "outage"
            else integration
        )
        tool = bind_registered_write(
            call_integration,
            tool_name=SPEC.name,
            parameters=FixtureArgs,
            binding=HostBinding(call_id, approval_id),
            description="Update one synthetic record.",
        )
        rows = []
        calls = (
            [{"resource_id": "record-1", "value": "different"}]
            if case == "changed"
            else [args]
        )
        if case == "repeat":
            calls += [args]
        for proposed in calls:
            old_dispatches, before = dispatches, readback(target)
            response = run_call(tool, proposed)
            after = readback(target)
            rows.append(
                {
                    **response,
                    "before": before,
                    "after": after,
                    "observed_effects": after[1] - before[1],
                    "observed_dispatches": dispatches - old_dispatches,
                }
            )
    ok, detail = integration.agent.core.verify_run(integration.run_id)
    assert ok, detail
    expected = {
        "approved": [("ALLOW", 1, 1, True)],
        "missing": [("REQUIRE_APPROVAL", 0, 0, False)],
        "changed": [("DENY", 0, 0, False)],
        "revoked": [("DENY", 0, 0, False)],
        "repeat": [("ALLOW", 1, 1, True), ("DENY", 0, 0, False)],
        "outage": [("INDETERMINATE", 0, 0, False)],
        "performer_refusal": [("ALLOW", 1, 0, True)],
    }[case]
    actual = [
        (
            r["core_decision"],
            r["observed_dispatches"],
            r["observed_effects"],
            r["receipt_recorded"],
        )
        for r in rows
    ]
    assert actual == expected, (case, rows, expected)
    return {"case": case, "calls": rows, "core_chain_verified": ok}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-source", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--binary-sha256", required=True)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--pg-share", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = args.core_source.resolve(strict=True)
    binary = args.binary.resolve(strict=True)
    with binary.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    assert digest == args.binary_sha256
    assert _git(source, "rev-parse", "HEAD^{tree}") == EXPECTED_TREE
    _git(source, "diff", "--quiet", "HEAD", "--", "python", "rust")
    assert Path(aigov_py.__file__).resolve().is_relative_to(source / "python")
    set_tracing_disabled(True)
    rows = []
    with tempfile.TemporaryDirectory(prefix="aigov-openai-bound-live-") as tmp:
        root = Path(tmp)
        with native_runtime(
            root, binary, args.pg_bin.resolve(), args.pg_share.resolve()
        ) as (url, state, health_revision):
            for case in (
                "approved",
                "missing",
                "changed",
                "revoked",
                "repeat",
                "outage",
                "performer_refusal",
            ):
                row = live_case(root / case, url, state, case)
                rows.append(row)
                print(case, "PASS", flush=True)
    report = {
        "core_source_commit": _git(source, "rev-parse", "HEAD"),
        "core_source_tree": EXPECTED_TREE,
        "core_binary_sha256": digest,
        "reported_health_revision": health_revision,
        "python": platform.python_version(),
        "openai_agents": importlib.metadata.version("openai-agents"),
        "postgres": _run(str(args.pg_bin / "postgres"), "--version").stdout.strip(),
        "model_api_calls": 0,
        "cases": rows,
    }
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
