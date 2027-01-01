---
name: linux
description: Use when the user invokes /linux or $linux to work on their Linux machine through an existing connection.
---

Read [the canonical linux-remote skill](../linux-remote/SKILL.md) completely and apply it to the request using the current runtime’s supported tools and permission boundaries. A skill alias does not grant new tool access.

When reading this alias in the source repository rather than an installed
canonical package root, resolve `../../../.claude/skills/linux-remote/SKILL.md`
instead. Use the path appropriate to the inspected package location.

For disposable jobs follow [Scratch](../scratch-space/SKILL.md) on the execution host. A failed or unsupported launch never authorizes a fallback.
