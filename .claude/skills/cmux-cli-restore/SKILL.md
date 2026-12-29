---
name: cmux-cli-restore
description: "Exit a stuck CLI in a cmux surface and restart with its exact session ID, transfer exhausted Codex/Claude lanes to new Claude Opus/Sonnet or AGY surfaces (preserving old panes), clear CSI-u residue, or recreate lost surfaces from session snapshots."
---

# cmux-cli-restore

Restart a wedged CLI with its exact conversation ID, transfer walled lanes to another provider (in-place or on fresh surfaces), or recreate lost cmux panels. **A restart never clears an account-level wall** — diagnose the wall first.

## 1. Pick the Right Action

| Wall / Symptom | How It Reads | Action |
|---|---|---|
| Stalled turn, abandoned bg wait, malformed prompt | Live timer with no transcript event | Restart same CLI with explicit session ID (§2) |
| Usage limit spent | `You've hit your usage limit … try again at <date>` | Probe account quota first (§6 trap 2); then transfer (§3) |
| Model at capacity / 429 exhaustion | `Selected model is at capacity` / `last status: 429` | Wait or switch model; restart only re-hits it |
| Autonomy box expired | `eight-hour authorization expired` | Live human renewal required |
| Human gate | `blocked pending human merge approval` | Wait for `MERGE APPROVED` |
| Lost surface / closed workspace | Process gone, panel missing | Recreate from session snapshot (§4) |

## 2. Restart a Wedged CLI In-Place (Explicit Session ID)

Never guess from tab titles or run `codexc`/`claudec` (`--last` grabs the wrong session in shared worktrees).

1. **Confirm current state:** full scrollback (`cmux-steer` rule) + two captures 20–30 s apart + process/transcript check. Leave active spinners, dialogs, or ambiguous lanes alone.
2. **Resolve tty & CLI:**
   ```bash
   cmux top --workspace <ws> --processes | grep "surface surface:<sf>"
   ps -Ao pid,tty,etime,command | awk '$2=="ttysNNN"'
   ```
   - `codex resume <uuid>` → Codex (record `<uuid>` before exiting).
   - `claude` with `CLAUDE_CONFIG_DIR=~/.claude-wa` → `claudewac` (refuse blind `--continue`).
   - `claude` → Claude Code (refuse blind `--continue` without `<uuid>`).
   - `agy.real` → no resume alias; relaunch `agy --model gemini-helium-high` and recover via `/hr`.
   - Shell only → `SHELL`, nothing to restore.
3. **Exit cleanly:** `cmux send-key --workspace <ws> --surface <sf> ctrl+c` (use `--force` if a dialog is latched; Codex may need a second `ctrl+c`). Confirm shell prompt (`[$%] ?$`).
4. **Sanitize CSI-u residue (mandatory):** send `ctrl+c` on the shell line (or `printf '\x1b[<u'`) to clear `9;5u` / `17;5u` before typing.
5. **Restart with explicit ID:**
   ```bash
   cmux send --force --workspace <ws> --surface <sf> "codex resume <uuid>"
   cmux send-key --force --workspace <ws> --surface <sf> enter
   ```
   Do **not** accept a `Resume goal` dialog until step 6 confirms identity.
6. **Verify new PID + same session + live transcript:** compare `ps -Ao tty,pid,etime,command` against pre-restart PIDs (require a NEW PID and matching `<uuid>`), check `send`/`Enter` exit codes, and confirm a new non-timer event in the session transcript (`~/.codex/sessions/**/rollout-*<uuid>*.jsonl` or `~/.pi/agent/sessions/*/*.jsonl`). Only then accept `Resume goal`.

## 3. Transfer a Walled Lane to Another Provider

### A. Preferred: Fresh New Surfaces (Preserves Old Panes & History)
Use when keeping exhausted Codex/Claude tabs intact for inspection or post-reset return:
1. Run read-only `/cmux-bulk-read` (two samples) across all old tabs; verify zero active work.
2. Publish one `/nextsteps` handoff Markdown doc (branches, SHAs, dirty files, beads, holds, hard stop).
3. Spawn bare shells with `--focus false` (one writer per worktree):
   ```bash
   cmux new-surface --workspace <ws> --pane <pane> --working-directory <dir> --focus false
   ```
4. Launch the target CLI (match the old lane's permission mode):
   - **Claude Opus:** `claude --model opus --permission-mode bypassPermissions`
   - **Claude Sonnet:** `ANTHROPIC_MODEL=claude-sonnet-5-6 claude --permission-mode bypassPermissions`
   - **AGY (Gemini):** `agy --model gemini-helium-high --dangerously-skip-permissions`
5. Wait until the prompt (`❯` or `>`) appears (≤36 s; never type into splash). Send a **single-line, paren-free** pointer brief referencing the handoff doc, plus `enter`, then verify active pickup (spinner / tool call).

### B. In-Place Swap (Codex → Claude)
1. Confirm wall via §6 trap 2; record Codex `<uuid>`. `ctrl+c` ×2 (`--force` if dialog) → confirm shell prompt.
2. Launch `claude` (matching permission mode) → wait for `bypass permissions` or `? for shortcuts` (≤36 s; stop on folder-trust prompt).
3. Send `"/hr resume the work Codex session <uuid> was doing in this worktree; it stopped at the usage limit; continue until done."` + `enter`. Verify spinner within ~60 s. If it stops at a recap, send once to continue through non-gated steps.
   - Codex menus: `Hooks need review` → pick **3** (`Continue without trusting`), never `Trust all`.

### C. In-Place Swap (Claude → AGY / Gemini)
1. Confirm wall; send `escape` first (`Automatic continue cancelled`), then `/exit` + `enter` (option **1** stops tasks; **2** keeps live subagents).
2. Save printed `claude --resume <uuid>` above the shell prompt.
3. Launch `agy --model gemini-helium-high --dangerously-skip-permissions` (match old mode) → wait for `Gemini Helium` + `>`.
4. Send one-line brief (cwd, branch, PR, why it stopped, `Run the /hr history-resume workflow`). Verify `Gemini Helium` footer + active tool call; add standing goal instructions if `/hr` parks after summarizing.

## 4. Recreate Lost Surfaces or Workspaces

- Source: newest `~/Library/Application Support/cmux/session-history/*.json` (`terminal.resumeBinding.command`, `checkpointId`). Diff **panel IDs**, not just workspace IDs.
- Recreate shells only (never pass recorded `resumeBinding.command` as `--command`):
  - `cmux workspace create --name=<title> --cwd <dir> --focus false` (`--name=` prevents `-----` flag parsing)
  - `cmux new-surface --workspace <ref> --working-directory <dir> --focus false`
  - `cmux new-surface --type browser --workspace <ref> --focus false --url <url>`
  - Pin/order with `workspace-action --workspace <ref> --action pin` and `reorder-workspace --workspace <ref> --index <n>`.
- Always pass `--workspace <ref>` explicitly; skip missing cwds; never focus. Resume agents only by explicit `<uuid>` from the snapshot (leave bare if no UUID or another writer exists). Unpin before `close-workspace` on a duplicate. Record layout in `~/roadmap/cmux-workspace-layout-<date>.md`.

## 5. Automation & Fleet Recovery

- Single surface helper: `scripts/cmux-cli-restore.sh [--dry-run | --list-above-p1] --workspace <ws> --surface <sf>` (run §2 preflight first; never run non-dry-run on unverified lanes).
- Fleet order: (1) settle quota once (§6 trap 2), (2) enumerate fresh `cmux list-workspaces` / `cmux tree --all` (trap 12), (3) process distinct worktrees in parallel (serialize shared worktrees), (4) verify new PID + same UUID + non-timer transcript event per lane. If a resumed lane immediately re-hits the wall, stop and report the reset time.

## 6. Traps (Do Not Skip)

0. **Stale footer ≠ live state.** Verify from full scrollback + process/transcript evidence.
1. **Open dialog swallows plain keys.** Send `esc --force`, then `--force` on exit/restart.
2. **Stale quota banner ≠ quota state.** Probe account quota once fleet-wide (not per lane): run 3× `codex exec --skip-git-repo-check --output-last-message "$f" "reply P$i"`. Only 3 clean `P1`/`P2`/`P3` replies prove open quota; 3 confirmed limit errors prove a real account wall; anything else is inconclusive.
3. **CSI-u residue (`5u`, `9;5u`).** Cancel with `ctrl+c` or `printf '\x1b[<u'` before typing.
4. **Live timer ≠ progress.** Require a new non-timer transcript event (not mtime/spinner).
5. **Human-gated lane.** Never restart a lane merely awaiting `MERGE APPROVED`.
6. **One lane, one writer.** Never restart mid-push or overlap two writers on one worktree.
7. **Never kill by pattern.** `pkill -f` can match `/usr/bin/login` and wipe cmux workspaces. Use `ctrl+c` or `pgrep -f -- '<anchored>'` + `kill <PID>`.
8. **Dialog flag latches.** After a dialog clears, `cmux send`/`send-key` may still require `--force`.
9. **Parens in early brief hit bash.** Wait for composer prompt and send paren-free text.
10. **Short capture misses delegation.** Always use full scrollback (`cmux-steer`).
11. **`codexc`/`claudec` are interactive aliases only.** Scripts must dispatch explicit `codex resume <uuid>` / `claude --resume <uuid>`.
12. **Surface refs re-number on restart.** Re-run `cmux list-workspaces` and `cmux tree --all` every session.

## Canonical Source

Repo `jleechan-skills/.claude/skills/cmux-cli-restore/SKILL.md` → live `~/.claude/skills/cmux-cli-restore/SKILL.md` (one-way; `~/.agents/skills/cmux-cli-restore` is a symlink). Always diff live against `origin/main` before editing, and verify matching `sha256sum` after copying.
