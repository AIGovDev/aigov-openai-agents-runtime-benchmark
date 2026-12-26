# Reusable OpenAI Agents SDK reference: host-bound registered writes

This follow-on artifact keeps the existing frozen three-arm benchmark unchanged.
Its narrower purpose is a reusable `FunctionTool` boundary for a **registered
write**. The host—not the model—selects the pending application call ID and
records the approval reference. The operator approves the exact normalized
JSON argument object through its separate credential. The model sees only the
business argument schema. The same validated object is sent to actual Core
and, only when Core returns ALLOW and a signed authorization, its signed
executor. There is no ungoverned performer fallback. Malformed/duplicate JSON,
unexpected or type-coerced input, and empty resource IDs are rejected before
Core is consulted; this is input validation, not a Core verdict.

`reference_tool.py` is the reusable adapter. `test_reference_tool.py` exercises
it via the actual SDK Runner, including the real Core SDK's HTTP transport to
an unavailable loopback endpoint. `reference_live.py` is a separate disposable
PostgreSQL and Rust Core fixture for the actual approved and refused paths.
The live fixture uses a separate read-only SQLite connection to observe the
effect counter and target value before and after each call.

## Results (2026-12-26)

Native runtime provenance:

- Core source commit `91fe058cf9df44a9b85f0348c59ae8dc7dc69ffd` (clean tracked
  Python/Rust tree); whole tree `72694ade6b4f9f3acae7c772772ca5cb3abe33ef`.
- Actual Linux release binary from [independent reproducible build #51625865546](https://github.com/AIGovDev/aigov-core/actions/runs/51625865546), PR #708 head
  `b5c898ec5218e21e39a0e42031c149a6f3a33e9d` (identical whole Git tree).
  Artifact 17783139163, SHA256SUMS verified; binary SHA-256
  `1e22e22af1af6a5fcbd91b9b0c2cec72db2beb8570801353444b49a4990606c9`.
  Health reported revision **unknown** (compile-time revision omitted in that
  workflow); provenance is the CI artifact, checksum and identical Git tree,
  **not** a revision asserted by the runtime.
- Python 3.12.16; OpenAI Agents SDK 0.30.0 (actual installed package); actual
  local PostgreSQL 16.2 (pgserver 0.1.4). Tracing disabled; scripted SDK model
  only; no provider credentials or model API calls.
- Nine adapter/input-boundary tests and seven native cases (eight calls) passed.
  All seven native run chains verified; the local executor and independent
  effect oracle remain distinct. The raw synthetic outcomes are in
  `reference-live-result.json`. This does not reproduce the earlier historical
  three-arm benchmark against its old pinned binary; its recorded artifacts
  and nine independent verifier tests were separately verified.

| Scenario | Actual Core decision | Observed dispatches | Observed effects | Receipt |
| --- | --- | ---: | ---: | --- |
| Approved | ALLOW | 1 | 1 | yes |
| Missing approval | REQUIRE_APPROVAL | 0 | 0 | no |
| Changed argument | DENY | 0 | 0 | no |
| Revoked approval | DENY | 0 | 0 | no |
| Repeated pending call (first / second) | ALLOW / DENY | 1 / 0 | 1 / 0 | yes / no |
| Core unavailable | INDETERMINATE | 0 | 0 | no |
| Known pre-effect performer refusal | ALLOW | 1 | 0 | yes |

## Reproduce

Use the Python dependencies pinned in `requirements-tested.txt`, and an
isolated local PostgreSQL install (non-root, no external database, e.g.
`pgserver==0.1.4` in the same disposable Python environment). Use a fresh
public Core checkout at the stated tree and a native binary from verified
provenance. Set the actual path and digest for the binary you are testing; a
different independently built binary can have a different digest. This example
checks the supplied digest, but that is not itself authentication of provenance.

The original README describes the old three-arm benchmark; the separate
reference accepts no provider credentials or live model. From this repo:

```sh
sha256sum -c MANIFEST.sha256          # frozen original benchmark assets
sha256sum -c PROTOCOL.sha256
sha256sum -c REFERENCE.sha256         # separate new reference assets
# CORE=absolute Core checkout from pinned tree
# BIN=absolute verified native binary
# HASH=verified SHA256 of BIN
# PG=absolute local PostgreSQL installation root
# PY=absolute Python executable in isolated pinned environment
env -i HOME=/tmp LANG=C.UTF-8 PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="$CORE/python" "$PY" -m unittest -v test_reference_tool.py
env -i HOME=/tmp LANG=C.UTF-8 PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="$CORE/python" "$PY" reference_live.py \
    --core-source "$CORE" --binary "$BIN" --binary-sha256 "$HASH" \
    --pg-bin "$PG/bin" --pg-share "$PG/share/postgresql" \
    --output reference-live-reproduced.json
cmp reference-live-result.json reference-live-reproduced.json
ruff check reference_tool.py test_reference_tool.py reference_live.py
ruff format --check reference_tool.py test_reference_tool.py reference_live.py
```

With a different binary digest or environment metadata, compare individual case
outcomes rather than expecting byte-identical complete JSON. Setup uses disposable
synthetic identities, PostgreSQL and state; the fixture aborts on a failing
control. Do not run these synthetic credentials in production.

## Boundaries and limitations

The reference is only for a host-owned registered write with a pre-associated
binding. It is not complete middleware for every SDK tool. An application must
protect its approvals, keys, executor, tool registry and direct access routes;
otherwise unwrapped tools can bypass it. The operator and callback are trusted.
Use a schema without aliases/hidden fields, provide the approval for the same
normalized business arguments, and do not expose credentials or pending-call
metadata to the model. The adapter makes blocking Core client calls inside this
small SDK callback; production asynchronous scheduling, cancellation, crash
recovery, retry policy and concurrency are not evaluated. An executor-reported
receipt does not independently establish external success. No production
deployment, all-path mediation, official OpenAI integration, endorsement, or
partnership is established. This is AI-assisted reference code under the
repository license AGPL-3.0-only.
