"""Small reusable, host-bound OpenAI Agents SDK write tool (AGPL-3.0-only).

This is a scoped reference, not a framework-wide security boundary.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from agents import FunctionTool
from agents.strict_schema import ensure_strict_json_schema
from aigov_py.trusted import Decision, Integration
from pydantic import BaseModel, ValidationError


@dataclass(frozen=True)
class HostBinding:
    """Trusted application-owned pending call ID and approval reference."""

    call_id: str
    approval_event_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.call_id, str) or not self.call_id:
            raise ValueError("the host must assign a non-empty pending call ID")
        if not isinstance(self.approval_event_id, str):
            raise TypeError("approval reference must be a string")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, entry in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = entry
    return value


def _reject_json_constant(_: str) -> Any:
    raise ValueError("nonfinite JSON value")


def _not_dispatched(reason: str) -> str:
    return json.dumps(
        {
            "core_decision": "NOT_CONSULTED",
            "core_reason": reason,
            "executor_reason": "not_dispatched",
            "executor_reported_execution": None,
            "receipt_recorded": False,
        }
    )


def bind_registered_write(
    integration: Integration,
    *,
    tool_name: str,
    parameters: type[BaseModel],
    binding: HostBinding,
    description: str,
) -> FunctionTool:
    """Expose one registered write with an application-supplied approval binding.

    The model receives only the declared business argument schema. The same
    validated JSON object is submitted to Core and its signed executor. Neither
    credentials, approval identity nor host call ID are model-settable.
    """
    spec = integration.config.tool(tool_name)
    if spec.kind != "write" or spec.resource_key not in parameters.model_fields:
        raise ValueError("a registered write tool and its resource field are required")
    if {"call_id", "approval_event_id", "run_id"} & parameters.model_fields.keys():
        raise ValueError("host binding fields are reserved")
    schema = ensure_strict_json_schema(parameters.model_json_schema())
    if schema.get("type") != "object":
        raise ValueError("expected an object parameter schema")
    if set(schema.get("properties", {})) != set(parameters.model_fields):
        raise ValueError("parameter aliases and hidden schema fields are not supported")

    async def invoke(_context: Any, raw_arguments: str) -> str:
        # Reject ambiguous JSON and unexpected/type-coerced model parameters.
        # These are input-validation refusals, not native Core verdicts.
        try:
            if not isinstance(
                json.loads(
                    raw_arguments,
                    object_pairs_hook=_unique_pairs,
                    parse_constant=_reject_json_constant,
                ),
                dict,
            ):
                return _not_dispatched("non_object_arguments")
            parsed = parameters.model_validate_json(
                raw_arguments, strict=True, extra="forbid"
            )
            arguments = parsed.model_dump(mode="json", by_alias=False)
            json.dumps(arguments, allow_nan=False)
        except (ValueError, ValidationError):
            return _not_dispatched("invalid_arguments")
        resource = arguments.get(spec.resource_key)
        if not isinstance(resource, str) or not resource:
            return _not_dispatched("invalid_resource")
        decision = integration.call(
            tool_name, arguments, binding.call_id, binding.approval_event_id
        )
        result = {
            "core_decision": decision.decision.value,
            "core_reason": decision.reason,
            "executor_reason": "not_dispatched",
            "executor_reported_execution": None,
            "receipt_recorded": False,
        }
        if decision.decision == Decision.ALLOW and decision.authorization:
            # There is no direct performer fallback. Executor validates, reserves
            # and receipts; its result is NOT an independent state observation.
            execution = integration.execute(tool_name, arguments, decision)
            result.update(
                executor_reason=execution.reason,
                executor_reported_execution=execution.executed,
                receipt_recorded=execution.receipt_recorded,
            )
        return json.dumps(result)

    return FunctionTool(
        name=tool_name,
        description=description,
        params_json_schema=schema,
        on_invoke_tool=invoke,
    )
