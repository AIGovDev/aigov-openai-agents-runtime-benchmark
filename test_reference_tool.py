"""Actual SDK Runner tests: malformed input and a deliberately absent native service."""

from __future__ import annotations

import json
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agents import Agent, RunConfig, Runner, set_tracing_disabled
from agents.testing import ScriptedModel, assistant_message, function_call
from aigov_py.trusted import Integration, IntegrationConfig, ToolSpec, migrate
from pydantic import BaseModel, ConfigDict, Field

from reference_tool import HostBinding, bind_registered_write

SPEC = ToolSpec("update_fixture", action="fixture:update", kind="write")
CONFIG = IntegrationConfig(
    tenant="openai-bound-fixture",
    policy_id="openai-bound-fixture",
    tools=(SPEC,),
    approvers={"operator": "operator@synthetic.example"},
    agent_identity="agent:fixture",
    executor_identity="executor:fixture",
    approval_max_age_seconds=300,
    auth_ttl_seconds=120,
)


class FixtureArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    resource_id: str
    value: str


def run_call(tool, arguments: str | dict):
    model = ScriptedModel(
        [
            [function_call(tool.name, arguments, call_id="sdk-owned-id")],
            [assistant_message("done")],
        ]
    )
    result = Runner.run_sync(
        Agent(name="synthetic", model=model, tools=[tool]),
        "Replay one fixed call.",
        max_turns=3,
        run_config=RunConfig(tracing_disabled=True),
    )
    model.assert_complete()
    outputs = [i.output for i in result.new_items if i.type == "tool_call_output_item"]
    assert result.final_output == "done" and len(outputs) == 1
    return json.loads(outputs[0])


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        set_tracing_disabled(True)
        self.temp = tempfile.TemporaryDirectory(prefix="aigov-openai-input-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.target = self.root / "target.sqlite"
        with sqlite3.connect(self.target) as db:
            db.execute("CREATE TABLE state (effects INTEGER)")
            db.execute("INSERT INTO state VALUES(0)")
        out = self.root / "executor"
        out.mkdir()
        migrate(out / "executor.sqlite", backup_dir=None)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))  # deliberately does not listen
        self.addCleanup(self.sock.close)
        built = CONFIG.generate(self.root / "core")

        def perform(tool, args, execution_id):
            self.fail("unexpected performer entry")

        self.integration = Integration(
            CONFIG,
            f"http://127.0.0.1:{self.sock.getsockname()[1]}",
            built["state"],
            out,
            perform,
        )
        self.tool = bind_registered_write(
            self.integration,
            tool_name=SPEC.name,
            parameters=FixtureArgs,
            binding=HostBinding("host-pending", "host-approval"),
            description="Update one synthetic record.",
        )

    def assert_no_effect(self, result):
        self.assertEqual(result["executor_reason"], "not_dispatched")
        self.assertIsNone(result["executor_reported_execution"])
        self.assertFalse(result["receipt_recorded"])
        with sqlite3.connect(self.target.as_uri() + "?mode=ro", uri=True) as db:
            self.assertEqual(db.execute("SELECT effects FROM state").fetchone()[0], 0)

    def test_schema_has_business_args_only(self):
        self.assertEqual(
            set(self.tool.params_json_schema["properties"]), {"resource_id", "value"}
        )

    def test_alias_schema_refused(self):
        class AliasArgs(BaseModel):
            resource_id: str
            value: str = Field(alias="approval_event_id")

        with self.assertRaisesRegex(ValueError, "aliases"):
            bind_registered_write(
                self.integration,
                tool_name=SPEC.name,
                parameters=AliasArgs,
                binding=HostBinding("host-pending", "host-approval"),
                description="Invalid schema",
            )

    def test_unregistered_tool_refused_before_sdk_exposure(self):
        with self.assertRaises(KeyError):
            bind_registered_write(
                self.integration,
                tool_name="unregistered",
                parameters=FixtureArgs,
                binding=HostBinding("host-pending", "host-approval"),
                description="Invalid registration",
            )

    def test_model_cannot_supply_host_approval(self):
        result = run_call(
            self.tool, {"resource_id": "r1", "value": "v", "approval_event_id": "fake"}
        )
        self.assert_no_effect(result)
        self.assertEqual(result["core_decision"], "NOT_CONSULTED")
        self.assertEqual(self.integration.agent.core.samples, [])

    def test_malformed_json_rejected(self):
        result = run_call(self.tool, '{"resource_id":')
        self.assert_no_effect(result)
        self.assertEqual(self.integration.agent.core.samples, [])

    def test_type_coercion_rejected(self):
        result = run_call(self.tool, {"resource_id": "r1", "value": 1})
        self.assert_no_effect(result)
        self.assertEqual(self.integration.agent.core.samples, [])

    def test_duplicate_keys_rejected(self):
        result = run_call(
            self.tool, '{"resource_id":"r1","value":"v","value":"different"}'
        )
        self.assert_no_effect(result)
        self.assertEqual(self.integration.agent.core.samples, [])

    def test_empty_resource_rejected(self):
        result = run_call(self.tool, {"resource_id": "", "value": "v"})
        self.assert_no_effect(result)
        self.assertEqual(self.integration.agent.core.samples, [])

    def test_real_transport_outage_fails_closed(self):
        result = run_call(self.tool, {"resource_id": "r1", "value": "v"})
        self.assertEqual(result["core_decision"], "INDETERMINATE")
        self.assert_no_effect(result)
        self.assertEqual(len(self.integration.agent.core.samples), 1)


if __name__ == "__main__":
    unittest.main()
