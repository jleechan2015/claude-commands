---
name: scratch-space
description: Admit disposable jobs and place temporary output and evidence on the execution host.
---

# Scratch space

## Choose by execution host

On a hosted agent's own isolated cloud computer, skip `diskm` for local work.
Use an isolated checkout in the provider workspace. Create a fresh private
directory there for each run, set `OUTPUT_ROOT` to its absolute path and route
builds, tests and evidence there. Verify the checkout revision and writable
output path before launch. Preserve required evidence before the workspace expires.

The managed-host rules below still apply to commands running on managed Macs
and Linux machines, including through SSH or a remote executor. Missing
`diskm` or a failed lease on a managed host does not grant a cloud exception.

## Managed hosts

Check [independent command support](../disk-magician/SKILL.md) on the execution
host first. A configured directory or environment variable does not grant
admission. Use the registered mount and estimate one positive output budget
for all workers and retries.

```bash
scratch=$(diskm volume path scratch) || exit 1
diskm volume verify-mount "$scratch" || exit 1
df -kP "$scratch" || exit 1
```

Set the purpose and budget after measuring. Pass the real command as positional
arguments. Expand `OUTPUT_ROOT` inside the child.

```bash
umask 077
diskm run --repo "$PWD" --purpose "${purpose:?}" --kind build --budget-bytes "${bytes:?}" -- "$@"
```

Use the assigned `OUTPUT_ROOT` for outputs. Respect supplied build, record
and isolated browser paths. Use `--kind evidence` for retained proof, verify
the approved evidence handoff and wait for children before exit. The launcher
owns the reservation. If a managed session requires a nested launch,
verify support before dispatch. Never unset the managed-run marker to retry. Do not reuse personal browser profiles, double-allocate
or fall back to checkout, home caches, unleased Scratch or system temp.
If admission fails or is unavailable, stop the launch. Continue lightweight work.

When supported, use `diskm scratch-temp-file "$PWD" "$purpose"` for a small
standalone file. `diskm scratch-dir` resolves a directory only. Leave TMPDIR
unchanged. Use a supported worktree allocator under `~/.worktrees/<repo>/<name>`
when available. Otherwise use an existing authorized checkout or defer creation.

## Small helper files

For a verified resolver, inspect its configured temporary directory with

```bash
SCRATCH_TMP="$(~/.claude/skills/scratch-space/scripts/scratch-dir.sh tmp)" || exit 75
printf '%s\n' "$SCRATCH_TMP"
```

For a private helper file, validate the resolver result before allocation.
Never use this recipe for build output, evidence bundles or workspaces.

```bash
SCRATCH_TMP="$(~/.claude/skills/scratch-space/scripts/scratch-dir.sh tmp)" || exit 75
[ -n "$SCRATCH_TMP" ] && [ -d "$SCRATCH_TMP" ] || exit 75
helper=$(mktemp "$SCRATCH_TMP/helper.XXXXXXXX") || exit 75
```

## Finish the job

Preserve required evidence. Verify authorized destination, privacy, lifecycle,
exact generation, byte count and checksum before reporting a transfer.
Never publish credentials, private sessions or unreviewed data. Keep durable
reports, profiles and agent state outside disposable runs. Respect holds,
retention and [whole-unit cleanup](../disk-reclaim-playbook/SKILL.md).
Never hand-delete a run.
