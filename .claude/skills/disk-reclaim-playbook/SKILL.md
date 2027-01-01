---
name: disk-reclaim-playbook
description: Verify recovery and reclaim authorized whole units using supported Disk Magician operations.
---

# Reclaim disk space

Measure [current use](../disk-root-cause/SKILL.md) and check
[command support](../disk-magician/SKILL.md). Follow the owning repository's
current policy, explicit holds and operator scope. If authority or the
applicable retention policy is unknown, stay read-only.

1. Rank whole units by likely private allocation. Keep worktrees, their nested
   caches and builds together. Only independent captures stand alone.
   Inspect every descendant, Git state, open handles, required evidence and
   protected stores. Keep active, unreadable or uncertain units intact.
2. Apply the newest meaningful content change. Metadata churn alone does
   not reset age. Where the Disk Magician four-hour policy applies, keep
   younger units even during emergencies. Through 48 hours inclusive verify
   recovery of every nonempty unit. Afterward only disposable material can
   expire directly. A backup-first request requires recovery at every age.
3. Verify a remote push and recovery of required Git refs, dirty and ignored
   source, submodules and LFS before repository removal. For needed evidence
   verify private storage, required retention, exact generation, size and
   checksum by readback. Never upload credentials or private sessions as
   evidence. A copy does not release a hold.
4. Recheck identity, mount, contents, age, holds, writers, recovery and path
   safety for one exact unit at a time. Respect the canonical cleaner's actual
   scope. A release limited to declared single-artifact builds cannot reclaim
   arbitrary directories. Never hand-delete, clear holds or widen a refusal.
5. Verify path absence, deletion log and fresh `df -kP`. Record private
   receipts and net free-space change separately from logged removal bytes.
   Continue other eligible units and report remaining blockers and growth.
