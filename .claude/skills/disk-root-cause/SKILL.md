---
name: disk-root-cause
description: Measure live disk use and attribute growth using comparable filesystem history.
---

# Diagnose disk pressure

Inspect each requested host directly. Record capture times, hostname, raw
`df -kP` and mount identities. If the active repository provides a disk
attribution procedure, follow it for host-specific details. Missing history
or an unavailable CLI never prevents live inspection.

## Walk and reconcile

Start with `du -kx -d 1 "$root"` for a verified root. Inspect files with
`find "$root" -xdev` and lstat or use a [verified inventory](../disk-magician/SKILL.md).
Include temporary storage, hidden paths, worktrees, Scratch and unregistered
locations. Walk separate mounts independently. Include every directory at
least 100 MiB, direct files and smaller siblings. Treat symlinks as leaves.

Record logical bytes separately from allocated blocks. Deduplicate hard links
by device and inode across the scan. Never add parents to descendants, shared
APFS free space twice, or loop-mounted usage to the backing image. Use
`diskutil apfs list` or `findmnt` and `losetup -l` where available. Keep
unmeasured private extents unknown. Report disjoint allocations and the
signed difference from filesystem usage.

Preserve errors and unfinished paths. If a tree stalls, measure its siblings
then retry within budget. Mark coverage partial for unreadable paths, omitted
classes, timeouts or sampling. Count deferred verdicts. A display limit must
never truncate totals.

## Compare with history

Read available snapshot history from the configured state repository.
Match host, mountpoint, device identity, capacity and units. Within the last
seven days, report sample count, time span, gaps and dates of the lowest
used and lowest available readings separately. Subtract the used floor
from current used space. Show current headroom and shortfall against the
requested target. Label sparse samples and missing history. Never reconstruct
a mount floor from directory totals.

Compare paths only across compatible walks and accounting methods. Correlate
recent changes with open files, process activity and scheduler receipts.
Distinguish measured growth from suspected writers. Show largest paths,
allocation, age, provenance, holds, coverage gaps and next checks. Old bytes
inside an active unit do not establish eligibility. This workflow removes nothing.
