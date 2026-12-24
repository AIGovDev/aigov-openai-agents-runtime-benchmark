# Notices
The benchmark-specific authored Python harness, independent verifier and tests are licensed AGPL-3.0-only (see LICENSE). The protocol, result observations and synthetic fixture are included for reproducibility. No licence change or additional licence grant is made for any separately maintained repository or upstream dependency.

Separate dependencies are installed or cloned by the reproducer, not redistributed here:
- AIGov Core source and its in-tree Python trusted SDK, pinned 296fc39571f77113e5ef5fee9c41a51b729d9056, AGPL-3.0-only: https://github.com/AIGovDev/aigov-core
- OpenAI Agents SDK for Python 0.30.0, MIT per installed package metadata; official testing helpers: https://openai.github.io/openai-agents-python/testing/
- OpenAI Python SDK 3.76.1, Apache-2.0 per installed package metadata.
- Local PostgreSQL 17.12 and other dependencies retain their respective licenses; exact tested Python dependency versions are listed.

The disposable Core provisioning pattern follows the project's existing public Inspect AI source fixture (https://github.com/AIGovDev/aigov-inspect), not a new server or authorization implementation. No Core, OpenAI or third-party source tree or binary is vendored. No private research assets have been used. Implementation and documentation are AI-assisted. The named frameworks do not endorse this artifact.
