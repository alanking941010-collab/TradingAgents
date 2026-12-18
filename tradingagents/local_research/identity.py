"""Bound local task identity, private notes and resumable, exact-input checkpoints."""

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )


def identify(req):
    fields = (
        "schema",
        "question",
        "symbol",
        "modules",
        "contract",
        "as_of",
        "trade_date",
        "intent",
        "access",
        "snapshot_digest",
        "task",
    )
    fields += tuple(k for k in ("relation", "targets", "subject", "sessions", "start_date") if k in req)
    if "iv_basis" in req:
        fields += ("iv_basis", "iv_version")
    if "iv_mode" in req:
        fields += ("iv_mode",)
    if "evidence_options" in req:
        fields += ("evidence_options",)
    return digest(encoded(["4b.1", {k: req.get(k) for k in fields}]))


def scoped_config(config, task_id):
    """Use separate SQLite directories, log names and result trees without mutating globals."""
    if len(task_id) != 64 or any(c not in "0123456789abcdef" for c in task_id):
        raise ValueError("invalid task id")
    cfg = dict(config)
    for field in ("data_cache_dir", "results_dir"):
        if cfg.get(field):
            cfg[field] = str(Path(cfg[field]) / "research_tasks" / task_id)
    if cfg.get("memory_log_path"):
        path = Path(cfg["memory_log_path"]).expanduser()
        cfg["memory_log_path"] = str(path.parent / "research_tasks" / task_id / path.name)
    return cfg


@contextmanager
def _exclusive(folder):
    lock = folder / ".write.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ValueError("task writer active; verify owner before removing stale lock") from None
    try:
        yield
    finally:
        os.close(fd)
        lock.unlink()


def persist(packet, root, *, resume=False, note=None):
    """Opt-in only. On resume, re-read evidence and compare before returning any saved notes."""
    if "local_state" in packet or packet.get("status") == "NEEDS_INPUT" or not packet.get("sources"):
        raise ValueError("insufficient evidence for checkpoint")
    task = identify(packet)
    if task != packet.get("task_id"):
        raise ValueError("task identity mismatch")
    root = Path(root).expanduser().resolve()
    if root.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("private state must be outside the repository")
    folder = root / task
    if folder.is_symlink() or folder.resolve().parent != root:
        raise ValueError("invalid state folder")
    if not resume:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not folder.is_dir():
        raise ValueError("no checkpoint for this task")
    with _exclusive(folder):
        return _write(packet, folder, task, resume, note)


def _write(packet, folder, task, resume, note):
    target = folder / "checkpoint.json"
    fp = digest(encoded(packet))
    notes = []
    if resume:
        if not target.is_file() or target.is_symlink():
            raise ValueError("no checkpoint for this task")
        saved = json.loads(target.read_text(encoding="utf-8"))
        if (
            saved.get("id") != task
            or saved.get("evidence") != fp
            or digest(encoded(saved.get("packet"))) != fp
        ):
            raise ValueError("checkpoint evidence changed")
        notes = saved["notes"]
        if (
            not isinstance(notes, list)
            or not all(isinstance(n, str) for n in notes)
            or saved.get("notes_digest") != digest(encoded([task, notes]))
        ):
            raise ValueError("checkpoint notes changed")
    elif target.exists():
        raise ValueError("task exists; use --resume or a distinct --task")
    if note is not None:
        if not isinstance(note, str) or len(note) > 4096:
            raise ValueError("invalid private note")
        notes.append(note)
    if not resume or note is not None:
        obj = dict(
            id=task, evidence=fp, packet=packet, notes=notes, notes_digest=digest(encoded([task, notes]))
        )
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as file:
            file.write(encoded(obj))
            file.flush()
            os.fsync(file.fileno())
            temp = Path(file.name)
        try:
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
    return dict(packet, local_state=dict(resumed=resume, notes=notes))
