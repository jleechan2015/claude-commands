# Disable Tab queueing in the Codex CLI

If you want to draft a follow-up while Codex is working, you can unbind **Tab**.
The text stays editable even after the current turn ends. Press **Enter** when
you want to send it.

These examples assume the other keys use their defaults. If you remapped
Submit, check which key sends a message before trying Tab.

| Key while Codex is working | Default binding | With `queue = []` |
| --- | --- | --- |
| Tab | Queues the message for automatic submission after the turn ends | Leaves the draft in the composer |
| Enter | Sends immediately to steer the active turn | Still sends immediately |

When Codex is idle, Enter submits normally in both configurations.

## Configure the composer

1. Open `~/.codex/config.toml` on the machine running Codex. If you set
   `CODEX_HOME`, use the `config.toml` in that directory instead.
2. Add the following table at the end of the file. If the table already
   exists, set only its `queue` entry. Keep the other bindings and save any
   previous `queue` value for rollback.

   ```toml
   [tui.keymap.composer]
   queue = []
   ```

3. Start a new Codex CLI session to load the change.

## Verify and undo

During a turn, type a short draft and press Tab. No queued follow-up should
appear. Let the turn finish. The draft should still be editable. Clear it or
press Enter to send it.

If Tab still queues a message, check whether a launcher, profile, or project
configuration overrides the binding in your user config.

To restore the default, remove the `queue = []` line. If you had a custom
binding, restore its previous value instead. Start a new session.

Verified in isolated Codex CLI sessions on macOS (0.178.0) and Linux (0.177.3)
using a local simulated provider. Existing sessions were not tested for hot reload.
