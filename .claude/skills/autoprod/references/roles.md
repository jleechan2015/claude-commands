# Workspace role discovery

The adapter remembers a terminal UUID even when the running program changes its title. Verify the actual assignment before reuse. A bound terminal alone cannot attest to the worker or its task. Notifications are best effort. Inspect the audit journal at checkpoints even when no alert arrived.

Use the current environment's documented interface to inspect the exact workspace and existing role assignments. Never infer the active workspace from focus or guess a host, checkout or surface. Reuse verified workers where their current assignments permit; pass both exact role identities when the interface requires them. Do not overwrite drafts or unrelated work.

Before creating a role, verify that it is missing, the caller is authorized to create it, and the new role can be bound to the correct repository and disjoint write scope. After creation, inspect again and confirm identity, repository and assignment. The CLI reports a terminal match as `bound`. Neither a match nor creation proves readiness or task acceptance. A role is working only after a fresh task-specific action and inspectable output.

Keep one integration writer and one writer for automatic harness recovery. Reviewers are read-only. If the workspace interface or role state is unavailable or ambiguous, report the exact prerequisite and continue independent work; do not create a guessed replacement.

## Running the provided adapter

The optional CLI needs Python 3.10 or newer, a POSIX host with file locks, git, cmux with agent-message hooks, ps, lsof, an authenticated Codex CLI, GNU timeout, and diskm with a mounted Scratch volume. Resource probes support macOS and Linux. Run it from the target checkout using the installed scripts directory. macOS uses a temporary user launchd job. Linux keeps the calling process in the foreground under the existing supervisor. If a prerequisite is missing, report which and keep the same protocol in the active team without claiming an unattended monitor.

For an authorized one-hour run, set WS and SF from the actual workspace and calling surface. Set RUN to a unique identifier. Inspect before using --ensure. The latter reuses verified roles and needs explicit, trusted --coordinator-command or --designer-command for each missing role. Use both title flags for custom titles. Keep the caller independent when assigning the designer. Recheck both roles and their repository after creation. Never build a command from the goal text.

```bash
adapter="${CLAUDE_HOME:-$HOME/.claude}/skills/autoprod/scripts"
python3 -B "$adapter/roles.py" inspect --workspace "$WS" --caller "$SF"
python3 -B "$adapter/roles.py" inspect --workspace "$WS" --caller "$SF" --ensure
```

Prepare a private directory under `~/.local/state/autoprod/$RUN` with mission.md, roadmap.md, journeys.json and forecast.json. Document authority, owners, original start and UTC end, verification procedures, baseline and current evidence for each protected journey, and exclusions. Supply START as the original Unix epoch in seconds. A running coordinator reads that mission instead of arming a second monitor. Use only the command that matches the current phase.

```bash
python3 -B "$adapter/runtime.py" arm "$RUN" --workspace "$WS" --duration 1h --started "$START"
python3 -B "$adapter/runtime.py" status "$RUN"
python3 -B "$adapter/runtime.py" plan "$RUN"
python3 -B "$adapter/runtime.py" preflight "$RUN"
python3 -B "$adapter/runtime.py" landed "$RUN"
python3 -B "$adapter/runtime.py" smoke "$RUN"
python3 -B "$adapter/runtime.py" resume "$RUN"
python3 -B "$adapter/runtime.py" stop "$RUN"
```

At arm time verify the coordinator's live foreground process and checkout. The adapter binds its process start time, terminal, title, repository, workspace and surface. Delivery uses only the agent inbox. No terminal keystrokes or focus changes are needed. A replaced process or different checkout needs fresh verified ownership before a new run. Preserve the current deadline and reconcile outstanding requests first. A hook queue receipt proves submission only. If the observer reports a stop, confirm actual operator withdrawal before using the stop command.

Follow [the integration procedure](integration.md) with a pinned target.json. Use plan before coding, preflight immediately before integration, landed just after the write, and smoke after a separately authorized deployment. These are explicitly called boundaries. An hourly audit cannot replace them. A nonzero exit means unresolved evidence or a failed audit. The two corrective success messages apply only to the named repair phase. The subsequent landing check still needs to pass. Confirm the exact deployment separately. Resume only after verifying the previous monitor is gone. Check the original deadline, STOP file, immutable forecast snapshots and events.jsonl. A submitted job still needs a ready record and a scheduled wake. On a confirmed regression the coordinator receives a fixed command with the incident fingerprint. Match it to the intent and associated audit in this run. Record pickup, cause, canary, repaired revision and fresh proof. No delivery receipt establishes a fix.
