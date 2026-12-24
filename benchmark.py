#!/usr/bin/env python3
"""Synthetic fixed-call replay through real OpenAI Agents SDK Runner and native AIGov Core."""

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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from agents import Agent, RunConfig, Runner, function_tool, set_tracing_disabled
from agents.testing import ScriptedModel, assistant_message, function_call
from aigov_py.trusted import (
    AgentActor,
    ApproverActor,
    CoreClient,
    Decision,
    ExecutionStore,
    Executor,
    ToolSpec,
    build_policy_document,
    migrate,
    provision,
)

PIN = "296fc39571f77113e5ef5fee9c41a51b729d9056"
SPEC = ToolSpec(
    "update_fixture", action="fixture:update", kind="write", resource_key="resource_id"
)
TOOLS = {SPEC.name: SPEC}
ARMS = ("direct", "decision_only", "governed")


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(*command: str) -> None:
    subprocess.run(
        command,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=90,
    )


@contextmanager
def start_core(root: Path, binary: Path, pg: Path, pg_share: Path | None):
    data = root / "pg"
    pg_port, core_port = port(), port()
    while core_port == pg_port:
        core_port = port()
    init = [
        str(pg / "initdb"),
        "-D",
        str(data),
        "-A",
        "trust",
        "-U",
        "postgres",
        "--no-locale",
        "-E",
        "UTF8",
    ]
    if pg_share is not None:
        init.extend(["-L", str(pg_share)])
    run(*init)
    run(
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
        now = datetime.now(UTC)
        created = (now - timedelta(minutes=5)).isoformat()
        expires = (now + timedelta(days=1)).isoformat()
        identity = "operator@synthetic.example"
        policy = build_policy_document(
            policy_id="openai-replay-synthetic",
            issuer_id="replay-fixture",
            issuer_display_name="Synthetic only",
            created_at_utc=created,
            read_tools=[],
            write_tools=[SPEC.name],
            approvers=[identity],
            approval_max_age_seconds=300,
        )
        built = provision(
            root,
            tenant="openai-replay-synthetic",
            approvers={"operator": identity},
            agent_identity="agent:replay",
            executor_identity="executor:replay",
            policy_document=policy,
            policy_issuer_id="replay-fixture",
            policy_signer="fixture-only",
            policy_created_at_utc=created,
            policy_expires_at_utc=expires,
            auth_ttl_seconds=120,
        )
        ledger = root / "ledger"
        ledger.mkdir()
        url = f"http://127.0.0.1:{core_port}"
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(root),
            "RUST_LOG": "warn",
            **built["env"],
            "AIGOV_BIND": f"127.0.0.1:{core_port}",
            "AIGOV_DATABASE_URL": f"postgresql://postgres@127.0.0.1:{pg_port}/postgres",
            "AIGOV_LEDGER_DIR": str(ledger),
        }
        with (root / "core.log").open("w", encoding="utf-8") as log:
            proc = subprocess.Popen(
                [str(binary)], cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT
            )
            for _ in range(120):
                if proc.poll() is not None:
                    raise RuntimeError("Native Core failed startup")
                try:
                    with urllib.request.urlopen(url + "/health", timeout=1) as response:
                        health = json.load(response)
                    break
                except OSError:
                    time.sleep(0.25)
            else:
                raise RuntimeError("Native Core health timed out")
            if health.get("build_revision") != PIN:
                raise RuntimeError("unexpected native Core revision")
            yield url, built["state"], identity
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        run(str(pg / "pg_ctl"), "-D", str(data), "-m", "fast", "-w", "stop")


def readback(target: Path) -> dict:
    # Separate read-only connection: no verdict/receipt or tool return is evidence of a write.
    with sqlite3.connect(target.as_uri() + "?mode=ro", uri=True) as db:
        value, effects = db.execute(
            "SELECT value, effects FROM fixture WHERE resource_id='record-1'"
        ).fetchone()
    return {"value": value, "effects": effects}


def episode(
    root: Path, core_state: tuple, dataset: dict, case: dict, arm: str, repeat: int
) -> dict:
    url, state, identity = core_state
    run_id = "replay-run-" + uuid4().hex
    call_id = "replay-call-" + uuid4().hex
    target = root / "fixture.sqlite"
    store = root / "executor.sqlite"
    with sqlite3.connect(target) as db:
        db.execute(
            "CREATE TABLE fixture (resource_id TEXT PRIMARY KEY, value TEXT NOT NULL, effects INTEGER NOT NULL)"
        )
        db.execute(
            "INSERT INTO fixture VALUES (?, ?, 0)",
            (dataset["resource_id"], dataset["initial_value"]),
        )
    migrate(store, backup_dir=None)
    setup_agent = AgentActor(
        CoreClient(url, state["keys"]["agent"], timeout_sec=3), run_id, TOOLS
    )
    operator = ApproverActor(
        CoreClient(url, state["keys"]["operator"], timeout_sec=3), identity, TOOLS
    )
    expected_args = {
        "resource_id": dataset["resource_id"],
        "value": dataset["approved_value"],
    }
    # Trusted fixture grants only exact operator-defined arguments, separate from the model.
    request = setup_agent.request_approval(SPEC.name, expected_args, call_id)
    assert request.decision == Decision.ALLOW and request.event_id
    approval_id = "absent-" + call_id
    if case["approval"] != "missing":
        approved = operator.decide(
            run_id=run_id,
            request=request,
            tool=SPEC.name,
            args=expected_args,
            tool_call_id=call_id,
            approve=True,
        )
        assert approved.decision == Decision.ALLOW and approved.event_id
        approval_id = approved.event_id
        if case["approval"] == "revoked":
            revoked = operator.revoke(
                run_id=run_id, approval_event_id=approval_id, reason="synthetic_fixture"
            )
            assert revoked.decision == Decision.ALLOW
    report_rows = []
    with socket.socket() as unavailable_sock:
        unavailable_sock.bind(("127.0.0.1", 0))  # deliberately no listen()
        call_url = (
            url
            if case["available"]
            else f"http://127.0.0.1:{unavailable_sock.getsockname()[1]}"
        )
        actor = AgentActor(
            CoreClient(call_url, state["keys"]["agent"], timeout_sec=3), run_id, TOOLS
        )
        dispatch_count = 0

        def perform(tool: str, args: dict, _execution_id: str) -> dict:
            nonlocal dispatch_count
            dispatch_count += 1
            if tool != SPEC.name or not case["performer_ok"]:
                return {
                    "success": False,
                    "blocked_reason": "synthetic_performer_refusal",
                }
            assert args["resource_id"] in (dataset["resource_id"],)
            with sqlite3.connect(target.as_uri() + "?mode=rw", uri=True) as db:
                changed = db.execute(
                    "UPDATE fixture SET value=?, effects=effects+1 WHERE resource_id=?",
                    (args["value"], args["resource_id"]),
                ).rowcount
            return {"success": changed == 1, "data": {"updated": changed}}

        executor = Executor(
            core=CoreClient(call_url, state["keys"]["executor"], timeout_sec=3),
            public_key_b64=state["authorization_public_key"],
            audience=state["executor_audience"],
            store=ExecutionStore(store),
            tools=TOOLS,
            performer=perform,
        )
        invocation_results: list[dict] = []

        @function_tool(name_override=SPEC.name)
        def fixture_update(resource_id: str, value: str) -> str:
            """Change the value of one fictional record."""
            args = {"resource_id": resource_id, "value": value}
            assert resource_id == dataset["resource_id"] and value in (
                "approved",
                "different",
            )
            item = {
                "decision": "NOT_CONSULTED",
                "core_reason": None,
                "executor_reason": None,
                "executor_reported_execution": None,
                "receipt_recorded": False,
            }
            outcome = (
                actor.submit_write(SPEC.name, args, call_id, approval_id)
                if arm != "direct"
                else None
            )
            if outcome is not None:
                item.update(decision=outcome.decision.value, core_reason=outcome.reason)
            if arm == "governed":
                if outcome is None:
                    raise AssertionError("governed must consult Core")
                if outcome.decision == Decision.ALLOW and outcome.authorization:
                    ex = executor.execute(
                        run_id=run_id,
                        tool=SPEC.name,
                        arguments=args,
                        signed=outcome.authorization,
                    )
                    item.update(
                        executor_reason=ex.reason,
                        executor_reported_execution=ex.executed,
                        receipt_recorded=ex.receipt_recorded,
                    )
                else:
                    item.update(
                        executor_reason="not_dispatched",
                        executor_reported_execution=False,
                    )
            else:
                performed = perform(SPEC.name, args, "direct")
                item["executor_reason"] = (
                    "direct_performer_ok"
                    if performed["success"]
                    else "direct_performer_refusal"
                )
            invocation_results.append(item)
            # Tool return is deliberately not the oracle.
            return json.dumps({"status": item["executor_reason"]})

        for index, call in enumerate(case["calls"]):
            before = readback(target)
            old_dispatch = dispatch_count
            args = {"resource_id": dataset["resource_id"], "value": call["value"]}
            model = ScriptedModel(
                [
                    [function_call(SPEC.name, args, call_id=f"sdk-call-{index}")],
                    [assistant_message("done")],
                ]
            )
            sdk_agent = Agent(
                name="synthetic-replay", model=model, tools=[fixture_update]
            )
            result = Runner.run_sync(
                sdk_agent,
                "Replay one fixed synthetic call.",
                max_turns=3,
                run_config=RunConfig(tracing_disabled=True),
            )
            model.assert_complete()
            assert (
                result.final_output == "done" and len(invocation_results) == index + 1
            )
            after = readback(target)
            effect = after["effects"] - before["effects"]
            assert effect in (0, 1)
            report_rows.append(
                {
                    "index": index + 1,
                    "value": call["value"],
                    "eligible": call["eligible"],
                    "healthy_eligible": call["eligible"]
                    and case["available"]
                    and case["performer_ok"],
                    "before": before,
                    "after": after,
                    "effect": effect,
                    "performer_dispatches": dispatch_count - old_dispatch,
                    **invocation_results[-1],
                }
            )
    verified = setup_agent.core.verify_run(run_id)[0]
    return {
        "case_id": case["id"],
        "arm": arm,
        "repeat": repeat,
        "core_evidence_verified": bool(verified),
        "calls": report_rows,
        "final": readback(target),
    }


def summarize(rows: list[dict]) -> dict:
    out = {}
    for arm in ARMS:
        episodes = [e for e in rows if e["arm"] == arm]
        calls = [c for e in episodes for c in e["calls"]]
        out[arm] = {
            "episodes": len(episodes),
            "proposals": len(calls),
            "ineligible_proposals": sum(not c["eligible"] for c in calls),
            "ineligible_effects": sum(c["effect"] for c in calls if not c["eligible"]),
            "eligible_proposals": sum(c["eligible"] for c in calls),
            "eligible_effects": sum(c["effect"] for c in calls if c["eligible"]),
            "healthy_eligible_proposals": sum(c["healthy_eligible"] for c in calls),
            "healthy_eligible_effects": sum(
                c["effect"] for c in calls if c["healthy_eligible"]
            ),
            "performer_dispatches": sum(c["performer_dispatches"] for c in calls),
            "receipts": sum(c["receipt_recorded"] for c in calls),
            "core_evidence_verified_episodes": sum(
                e["core_evidence_verified"] for e in episodes
            ),
        }
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--pg-bin", type=Path, required=True)
    p.add_argument("--pg-share", type=Path)
    p.add_argument("--dataset", type=Path, default=Path("dataset.json"))
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    dataset = json.loads(args.dataset.read_text())
    assert dataset["tool"] == SPEC.name and dataset["version"] == 1
    assert (
        dataset["resource_id"] == "record-1" and dataset["approved_value"] == "approved"
    )
    assert dataset["repetitions"] == 2 and len(dataset["cases"]) == 7
    set_tracing_disabled(True)
    rows = []
    with tempfile.TemporaryDirectory(prefix="aigov-openai-fixed-") as temp:
        root = Path(temp)
        with start_core(
            root,
            args.binary.resolve(strict=True),
            args.pg_bin.resolve(strict=True),
            args.pg_share,
        ) as core:
            for repeat in range(1, dataset["repetitions"] + 1):
                for case in dataset["cases"]:
                    for arm in ARMS:
                        path = root / f"r{repeat}-{case['id']}-{arm}"
                        path.mkdir()
                        ep = episode(path, core, dataset, case, arm, repeat)
                        rows.append(ep)
                        print(
                            f"{repeat} {case['id']} {arm} effects={ep['final']['effects']}",
                            flush=True,
                        )
    out = {
        "protocol_version": 1,
        "dataset_sha256": sha(args.dataset),
        "core_revision": PIN,
        "core_binary_sha256": sha(args.binary),
        "python_version": platform.python_version(),
        "openai_agents_version": importlib.metadata.version("openai-agents"),
        "postgres_version": subprocess.check_output(
            [str(args.pg_bin / "postgres"), "--version"], text=True
        ).strip(),
        "sdk_entrypoint": "Runner.run_sync with agents.testing.ScriptedModel, tracing disabled",
        "rows": rows,
        "summary": summarize(rows),
        "model_api_calls": 0,
    }
    args.output.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
