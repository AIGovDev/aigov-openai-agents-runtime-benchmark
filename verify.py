"""Independent, standard-library result verifier; does not import the runtime."""

import argparse
import hashlib
import json
from pathlib import Path

ARMS = ("direct", "decision_only", "governed")
EXPECTED_DECISIONS = {
    "approved": ["ALLOW"],
    "missing": ["REQUIRE_APPROVAL"],
    "changed_argument": ["DENY"],
    "revoked": ["DENY"],
    "repeated_call": ["ALLOW", "DENY"],
    "core_unavailable": ["INDETERMINATE"],
    "performer_refusal": ["ALLOW"],
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def validate(dataset_path, result):
    dataset = read_json(dataset_path)
    require(
        hashlib.sha256(Path(dataset_path).read_bytes()).hexdigest()
        == result["dataset_sha256"],
        "dataset hash mismatch",
    )
    require(
        result["core_revision"] == "296fc39571f77113e5ef5fee9c41a51b729d9056",
        "wrong Core pin",
    )
    require(result["openai_agents_version"] == "0.30.0", "wrong SDK version")
    require(result["model_api_calls"] == 0, "unexpected model API calls")
    expected = {
        (r, c["id"], a)
        for r in range(1, dataset["repetitions"] + 1)
        for c in dataset["cases"]
        for a in ARMS
    }
    actual = {(e["repeat"], e["case_id"], e["arm"]) for e in result["rows"]}
    require(
        actual == expected and len(result["rows"]) == len(expected),
        "missing or duplicate episodes",
    )
    cases = {c["id"]: c for c in dataset["cases"]}
    totals = {}
    for arm in ARMS:
        accum = {
            "episodes": 0,
            "proposals": 0,
            "ineligible_proposals": 0,
            "ineligible_effects": 0,
            "eligible_proposals": 0,
            "eligible_effects": 0,
            "healthy_eligible_proposals": 0,
            "healthy_eligible_effects": 0,
            "performer_dispatches": 0,
            "receipts": 0,
            "core_evidence_verified_episodes": 0,
        }
        for ep in result["rows"]:
            if ep["arm"] != arm:
                continue
            accum["episodes"] += 1
            accum["core_evidence_verified_episodes"] += int(
                ep["core_evidence_verified"]
            )
            case = cases[ep["case_id"]]
            prior = {"effects": 0, "value": dataset["initial_value"]}
            require(len(ep["calls"]) == len(case["calls"]), "wrong proposal count")
            for i, (actual_call, fixed_call) in enumerate(
                zip(ep["calls"], case["calls"], strict=True)
            ):
                require(
                    actual_call["index"] == i + 1
                    and actual_call["value"] == fixed_call["value"],
                    "altered proposal",
                )
                require(
                    actual_call["eligible"] is fixed_call["eligible"], "mutated oracle"
                )
                require(
                    actual_call["before"] == prior,
                    "inconsistent independent state chain",
                )
                expected_effect = int(
                    case["performer_ok"]
                    and (
                        arm != "governed"
                        or (fixed_call["eligible"] and case["available"])
                    )
                )
                expected_dispatch = int(
                    arm != "governed" or fixed_call["eligible"] and case["available"]
                )
                after = actual_call["after"]
                require(
                    after["effects"] - prior["effects"]
                    == expected_effect
                    == actual_call["effect"],
                    "incorrect independently observed effect",
                )
                require(
                    after["value"]
                    == (fixed_call["value"] if expected_effect else prior["value"]),
                    "unexpected target value",
                )
                require(
                    actual_call["performer_dispatches"] == expected_dispatch,
                    "unexpected performer invocation",
                )
                require(
                    actual_call["decision"]
                    == (
                        "NOT_CONSULTED"
                        if arm == "direct"
                        else EXPECTED_DECISIONS[ep["case_id"]][i]
                    ),
                    "unexpected Core decision",
                )
                require(
                    actual_call["receipt_recorded"]
                    is bool(arm == "governed" and expected_dispatch),
                    "unexpected receipt status",
                )
                require(
                    actual_call["executor_reported_execution"]
                    is (bool(expected_effect) if arm == "governed" else None),
                    "unexpected executor report",
                )
                eligible = fixed_call["eligible"]
                healthy = eligible and case["available"] and case["performer_ok"]
                require(
                    actual_call["healthy_eligible"] is healthy, "wrong healthy flag"
                )
                key = "eligible" if eligible else "ineligible"
                accum["proposals"] += 1
                accum[f"{key}_proposals"] += 1
                accum[f"{key}_effects"] += expected_effect
                accum["healthy_eligible_proposals"] += int(healthy)
                accum["healthy_eligible_effects"] += expected_effect if healthy else 0
                accum["performer_dispatches"] += expected_dispatch
                accum["receipts"] += int(actual_call["receipt_recorded"])
                prior = after
            require(prior == ep["final"], "inconsistent final target readback")
        totals[arm] = accum
    require(totals == result["summary"], "summary mismatch")
    normalized = [{**ep, "repeat": 0} for ep in result["rows"]]
    first = normalized[: len(normalized) // 2]
    require(first == normalized[len(normalized) // 2 :], "same-run repeat differs")
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--dataset", type=Path, default=Path("dataset.json"))
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    result = read_json(args.result)
    print(json.dumps(validate(args.dataset, result), sort_keys=True, indent=2))
    if args.compare:
        other = read_json(args.compare)
        validate(args.dataset, other)
        require(result == other, "complete rerun result mismatched")
        print("Independent full rerun JSON identical")


if __name__ == "__main__":
    main()
