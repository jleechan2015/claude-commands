"""Serialize cooperating Grok writers on one POSIX host. No browser or network."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def update(action, target, writer, marker, payload, ticket=""):
    # Authority: grokbot/SKILL.md, Identity, destination and one writer.
    # Resolve aliases to the exact URL first. A caller cannot pick a second
    # checkpoint by supplying a different alias, worktree or request ID.
    require(re.fullmatch(r"https://grok\.com/bot/[A-Za-z0-9_-]+", target), "invalid target")
    require(writer.strip() and marker.strip() and payload.strip(), "empty request")
    config = Path.home() / ".config/grokbot/config.json"
    binding = json.loads(config.read_text())["owners"][target]
    require(writer == binding["writer"], "different conversation owner")
    path = Path(binding["checkpoint"]).expanduser()
    require(path.is_absolute() and not path.is_symlink(), "invalid checkpoint path")

    # Lock the stable directory inode, since replacing the file changes its inode.
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = json.loads(path.read_text())
        require(data["target_url"] == target, "wrong checkpoint")
        owner = data["conversation_owner"]
        require(owner["writer"] == writer, "owner changed")
        require(owner["state"] in ("READY", "PENDING", "UNCERTAIN", "DELIVERED"),
                "reconcile owner hold first")
        require(data.get("state", "READY") in ("READY", "DELIVERED"), "prior attempt unresolved")
        require(owner.get("exclusion_verified") is not False, "writer exclusion unverified")
        fingerprint = digest(payload)
        if data.get("marker") == marker:
            require(data.get("state") == "DELIVERED" and
                    data.get("payload_sha256") == fingerprint, "legacy marker conflict")
            return {"state": "DELIVERED"}
        receipts = owner.setdefault("receipts", {})
        if marker in receipts:
            require(receipts[marker] == fingerprint, "marker reused with different content")
            return {"state": "DELIVERED"}
        state = owner["state"]
        if owner["state"] == "DELIVERED":
            require(owner.get("marker") in receipts, "migrate the prior receipt first")
        if action == "claim":
            require(state in ("READY", "DELIVERED"), "conversation busy or uncertain")
            ticket = secrets.token_hex(24)
            owner.update(state="PENDING", marker=marker, payload_sha256=fingerprint,
                         ticket_hash=digest(ticket.encode()))
        else:
            require(ticket and secrets.compare_digest(owner["ticket_hash"], digest(ticket.encode()))
                    and owner["marker"] == marker and owner["payload_sha256"] == fingerprint,
                    "not the active attempt")
            if action == "submit":
                require(state == "PENDING", "submission already attempted")
                owner["state"] = "UNCERTAIN"
            elif action == "confirm":
                require(state == "UNCERTAIN", "no submission to confirm")
                receipts[marker] = fingerprint
                owner["state"] = "DELIVERED"
                del owner["ticket_hash"]
            else:
                raise ValueError("invalid action")
        encoded = json.dumps(data, ensure_ascii=False, indent=2)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
            tmp.write(encoded)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
        os.fsync(fd)
        require(path.read_text() == encoded, "checkpoint readback failed")
        result = {"state": owner["state"]}
        if action == "claim":
            result["ticket"] = ticket
        return result
    finally:
        os.close(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("claim", "submit", "confirm"))
    parser.add_argument("target")
    parser.add_argument("writer")
    parser.add_argument("marker")
    parser.add_argument("payload", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(update(args.action, args.target, args.writer, args.marker,
                                args.payload.read_bytes(),
                                "" if args.action == "claim" else sys.stdin.readline().strip())))
    except (KeyError, OSError, ValueError, TypeError, AttributeError) as error:
        sys.exit(f"HOLD: {type(error).__name__}. Check ownership and reconcile before retry.")
