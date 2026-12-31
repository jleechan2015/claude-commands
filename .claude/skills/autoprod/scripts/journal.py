"""Crash-safe JSON-lines journal for one private AutoProd run directory."""
import fcntl
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


def utc():
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat(timespec="seconds")


def _lock(base):
    base = Path(base)
    if base.is_symlink() or not base.is_dir():
        raise ValueError("run directory must be a real directory")
    handle = (base / "events.jsonl.lock").open("a")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def _read(path):
    if not path.exists():
        return [], b"", None
    if path.is_symlink():
        raise ValueError("journal cannot be a symlink")
    raw = path.read_bytes()
    lines = raw.splitlines(keepends=True)
    rows, good = [], bytearray()
    for index, line in enumerate(lines):
        try:
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError("journal record must be an object")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if index != len(lines) - 1 or line.endswith((b"\n", b"\r")):
                raise ValueError("invalid journal record before final torn tail") from exc
            return rows, bytes(good), line
        rows.append(value)
        good.extend(line)
    return rows, bytes(good), None


def history(base):
    lock = _lock(base)
    try:
        return _read(Path(base) / "events.jsonl")[0]
    finally:
        lock.close()


def _replace(path, content, before_commit=None):
    fd, name = tempfile.mkstemp(prefix=".events-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if before_commit:before_commit()
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def write_events(base, records, before_commit=None):
    lock = _lock(base)
    try:
        path = Path(base) / "events.jsonl"
        rows, prefix, torn = _read(path)
        if torn is not None:
            backup = Path(base) / ("events.jsonl.torn." + str(time.time_ns()))
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(torn)
                stream.flush()
                os.fsync(stream.fileno())
        suffix = bytearray(prefix)
        if suffix and not suffix.endswith(b"\n"):
            suffix.extend(b"\n")
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("event"), str):
                raise ValueError("records require an event name")
            if "utc" in record:
                raise ValueError("utc is assigned by the journal")
            suffix.extend((json.dumps(dict(utc=utc(), **record), separators=(",", ":")) + "\n").encode())
        if suffix != (path.read_bytes() if path.exists() else b""):
            _replace(path, bytes(suffix), before_commit)
        return rows
    finally:
        lock.close()


def write_event(base, event, **fields):
    return write_events(base, [dict(event=event, **fields)])

def orphan_observer_errors(rows):
    """A durable observation remains pending until an intent claims its reference."""
    claimed = {row.get("ref") for row in rows
               if row.get("event") in ("incident_intent", "incident_reference")}
    return [row for row in rows if row.get("event") == "observer_error"
            and row.get("ref") and row["ref"] not in claimed]


def dispatch_repair(emit, send, intent_event, delivery_event, fields, delivery_fields=None):
    """Persist before effect; an interrupted send is never presumed undelivered."""
    emit(intent_event, **fields)
    try:
        status = send()
    except Exception as exc:
        status, reason = "unverified", type(exc).__name__
    else:
        reason = ""
    if status not in ("sent", "failed", "unverified"):
        status = "unverified"
    emit(delivery_event, status=status, reason=reason,
         **(fields if delivery_fields is None else delivery_fields))
    return status
