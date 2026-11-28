# PR Night-Watchman

Work in progress for the Agentware 2026 hackathon, Track T5 (Developer Workflow).

Status: DRAFT. The agent is implemented and has had one independent review. Setup instructions for a judge, `SAFETY.md`
and `AGENT.md` are not written yet (Task 10). No requirement is claimed as met; see `docs/spec.md` and `docs/evidence/`.

What it does: an unattended agent that verifies a pull request fixture. A local model chooses among permitted checks,
a supervisor runs them in an isolated container, and the report states only what was observed. It has no merge, push or
comment authority and uses no paid services.

License: MIT.
