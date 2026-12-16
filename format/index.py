# SPDX-License-Identifier: copyleft-next-0.3.1
"""Build and refresh the derived SQLite index of a records tree.

The canonical records remain the Git-tracked JSON files. This module maintains
a derived, gitignored SQLite database with FTS5 at ``<records>/.krecords.sqlite``
for fast read-only CLI and MCP queries.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

if TYPE_CHECKING:
    from collections.abc import Generator

INDEX_NAME = ".krecords.sqlite"
LOCK_NAME = ".krecords.sqlite.lock"
INDEX_SCHEMA_VERSION = 4
NO_BUILD_DIR = "-"

_ANCHOR_RE = re.compile(r"[^A-Za-z0-9._-]")
_YEAR_LEN = 4
_DATE_MIN_PARTS = 6
_COMPARISON_PARTS = 2

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS indexed_files (
    path TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS series (
    file_path TEXT PRIMARY KEY REFERENCES indexed_files(path) ON DELETE CASCADE,
    project TEXT NOT NULL,
    dir_name TEXT NOT NULL,
    commit_sha TEXT,
    message_id TEXT,
    subject TEXT,
    base_commit TEXT,
    mailing_lists_json TEXT,
    cover_letter TEXT
);

CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT UNIQUE NOT NULL REFERENCES indexed_files(path) ON DELETE CASCADE,
    project TEXT NOT NULL,
    commit_sha TEXT,
    commit_name TEXT NOT NULL,
    subject_file TEXT,
    subject_test TEXT,
    subject_range TEXT,
    message_id TEXT,
    suite TEXT NOT NULL,
    record_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    entry_index INTEGER NOT NULL,
    anchor TEXT NOT NULL,
    url_path TEXT NOT NULL,
    command TEXT NOT NULL,
    status TEXT NOT NULL,
    exit_code INTEGER,
    config_sha TEXT,
    build_config TEXT,
    build_arch TEXT,
    build_compiler TEXT,
    shape TEXT,
    machine_cpu TEXT,
    machine_arch TEXT,
    machine_json TEXT,
    device_model TEXT,
    device_max_hw_sectors_kb INTEGER,
    device_json TEXT,
    output_text TEXT
);

CREATE TABLE IF NOT EXISTS entry_tools (
    entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    build TEXT NOT NULL,
    url TEXT,
    version TEXT,
    PRIMARY KEY (entry_id, position)
);

CREATE TABLE IF NOT EXISTS invocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    invocation_index INTEGER NOT NULL,
    anchor TEXT NOT NULL,
    run_id TEXT,
    started TEXT,
    duration_s REAL,
    wall_command TEXT,
    cpu_user_s REAL,
    cpu_sys_s REAL,
    mem_peak_bytes INTEGER
);

CREATE TABLE IF NOT EXISTS metrics (
    invocation_id INTEGER NOT NULL REFERENCES invocations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    value REAL,
    value_text TEXT,
    unit TEXT
);

CREATE TABLE IF NOT EXISTS comparisons (
    name TEXT PRIMARY KEY,
    file_path TEXT NOT NULL REFERENCES indexed_files(path) ON DELETE CASCADE,
    title TEXT,
    summary TEXT,
    baseline INTEGER,
    runs_json TEXT NOT NULL,
    report_md TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS output_fts USING fts5(
    ref_id UNINDEXED,
    kind UNINDEXED,
    title,
    body
);

CREATE TABLE IF NOT EXISTS fts_map (
    file_path TEXT NOT NULL REFERENCES indexed_files(path) ON DELETE CASCADE,
    fts_rowid INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fts_map_file
    ON fts_map(file_path);

CREATE INDEX IF NOT EXISTS idx_records_project_commit
    ON records(project, commit_name);
CREATE INDEX IF NOT EXISTS idx_records_commit_sha
    ON records(commit_sha);
CREATE INDEX IF NOT EXISTS idx_records_suite
    ON records(suite);
CREATE INDEX IF NOT EXISTS idx_entries_record
    ON entries(record_id);
CREATE INDEX IF NOT EXISTS idx_entries_status
    ON entries(status);
CREATE INDEX IF NOT EXISTS idx_entries_anchor
    ON entries(anchor);
CREATE INDEX IF NOT EXISTS idx_entries_build
    ON entries(build_config, build_arch, build_compiler);
CREATE INDEX IF NOT EXISTS idx_entries_shape
    ON entries(shape);
CREATE INDEX IF NOT EXISTS idx_entry_tools_name
    ON entry_tools(name);
CREATE INDEX IF NOT EXISTS idx_invocations_entry
    ON invocations(entry_id);
CREATE INDEX IF NOT EXISTS idx_invocations_anchor
    ON invocations(anchor);
CREATE INDEX IF NOT EXISTS idx_invocations_started
    ON invocations(started);
CREATE INDEX IF NOT EXISTS idx_metrics_inv_name
    ON metrics(invocation_id, name);
CREATE INDEX IF NOT EXISTS idx_metrics_name_val
    ON metrics(name, value);
CREATE INDEX IF NOT EXISTS idx_series_commit
    ON series(commit_sha);
CREATE INDEX IF NOT EXISTS idx_series_msgid
    ON series(message_id);
"""

_READONLY_ACTIONS = frozenset(
    {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
    }
)
_BLOCKED_FUNCTIONS = frozenset({"zeroblob", "randomblob", "load_extension"})


@dataclass(frozen=True, slots=True)
class SyncStats:
    """Counts from one incremental index synchronization pass."""

    indexed: int
    removed: int
    unchanged: int
    elapsed_s: float


def index_path(records: Path) -> Path:
    """Return the derived SQLite database path inside a records tree."""
    return records / INDEX_NAME


def _readonly_authorizer(
    action: int,
    arg1: str | None,
    arg2: str | None,
    _dbname: str | None,
    _source: str | None,
) -> int:
    if action in _READONLY_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        if arg2 and arg2.lower() in _BLOCKED_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and arg1 == "data_version" and arg2 is None:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextlib.contextmanager
def _sync_lock(records: Path) -> Generator[None]:
    lock_file = records / LOCK_NAME
    with lock_file.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _schema_matches(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None and str(row[0]) == str(INDEX_SCHEMA_VERSION)


def _walk_records(records: Path) -> dict[str, tuple[int, int]]:
    """Return relative POSIX paths mapped to (mtime_ns, size_bytes)."""
    found: dict[str, tuple[int, int]] = {}
    root_str = str(records)
    for dirpath, dirnames, filenames in os.walk(root_str):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        dir_p = Path(dirpath)
        rel_dir = os.path.relpath(dirpath, root_str)
        for name in filenames:
            if name.startswith(".") or not name.endswith(".json"):
                continue
            full = dir_p / name
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            try:
                st = full.stat()
            except OSError:
                continue
            mtime_ns = st.st_mtime_ns
            size_bytes = st.st_size
            if rel.startswith("comparisons/"):
                md_path = full.with_suffix(".md")
                try:
                    md_st = md_path.stat()
                    mtime_ns = max(mtime_ns, md_st.st_mtime_ns)
                    size_bytes += md_st.st_size
                except OSError:
                    pass
            found[rel] = (mtime_ns, size_bytes)
    return found


def _commit_parts(records: Path, rel_path: str) -> tuple[str, str, str, str]:
    """Derive (project, commit_name, suite, record_name) from a record path."""
    parts = rel_path.split("/")
    project = parts[0] if parts else ""
    commit_idx = 2
    if (
        len(parts) >= _DATE_MIN_PARTS
        and parts[1].isdigit()
        and len(parts[1]) == _YEAR_LEN
    ):
        commit_idx = 4
    # A message-id directory sits above either a commit dir (with series.json)
    # or unapplied-series records (such as b4/shazam.json).
    if len(parts) > commit_idx + 1 and "@" in parts[commit_idx]:
        child_dir = records.joinpath(*parts[: commit_idx + 2])
        if (child_dir / "series.json").is_file():
            commit_idx += 1
    commit_name = parts[commit_idx] if len(parts) > commit_idx else ""
    rest = parts[commit_idx + 1 :]
    suite = rest[0] if rest else ""
    record_name = "/".join(rest).removesuffix(".json")
    return project, commit_name, suite, record_name


def _short_shape(shape: str | None) -> str:
    return (shape or "").rpartition(":")[2][:12]


def _make_anchor(
    record_name: str,
    shape: str | None,
    taken: set[str],
    *,
    include_shape: bool,
) -> str:
    base = "r-" + _ANCHOR_RE.sub("-", record_name)
    short = _short_shape(shape) if include_shape else ""
    stem = f"{base}-{short}" if short else base
    anchor = stem
    num = 1
    while anchor in taken:
        num += 1
        anchor = f"{stem}-{num}"
    taken.add(anchor)
    return anchor


def _make_url_path(
    project: str,
    commit_name: str,
    build: tuple[str | None, str | None, str | None],
    anchor: str,
) -> str:
    q_proj = quote(project, safe="")
    q_commit = quote(commit_name, safe="")
    build_config, build_arch, build_compiler = build
    if build_config and build_arch and build_compiler:
        q_cfg = quote(build_config, safe="+")
        q_arch = quote(build_arch, safe="")
        q_comp = quote(build_compiler, safe="")
        return f"/{q_proj}/{q_commit}/{q_cfg}/{q_arch}/{q_comp}/index.html#{anchor}"
    return f"/{q_proj}/{q_commit}/{NO_BUILD_DIR}/index.html#{anchor}"


def _as_dict(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return cast("dict[str, Any]", value)
    return {}


def _as_list(value: object) -> list[Any]:
    if isinstance(value, list):
        return cast("list[Any]", value)
    return []


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    return None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _as_int_or_digits(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _as_str(value: object) -> str | None:
    if isinstance(value, str):
        return value
    return None


def _extract_output(entry: dict[str, Any]) -> str | None:
    out = entry.get("output")
    if isinstance(out, str):
        return out
    out_dict = _as_dict(out)
    if out_dict:
        chunks = [
            f"{k}:\n{v}"
            for k, v in out_dict.items()
            if isinstance(v, str) and v.strip()
        ]
        return "\n".join(chunks) if chunks else None
    return None


def _index_series(
    conn: sqlite3.Connection,
    rel_path: str,
    data: dict[str, Any],
) -> None:
    parts = rel_path.split("/")
    project = parts[0] if parts else ""
    dir_name = "/".join(parts[:-1])
    commit_sha = _as_str(data.get("commit"))
    message_id = _as_str(data.get("message_id"))
    cover_obj = _as_dict(data.get("cover"))
    subject = _as_str(cover_obj.get("subject")) or _as_str(data.get("subject"))
    cover = (
        _as_str(cover_obj.get("text"))
        or _as_str(data.get("text"))
        or _as_str(data.get("cover"))
    )
    base_commit = _as_str(data.get("base"))
    lists = data.get("lists")
    lists_json = json.dumps(lists) if lists is not None else None
    conn.execute(
        """
        INSERT INTO series(
            file_path, project, dir_name, commit_sha, message_id,
            subject, base_commit, mailing_lists_json, cover_letter
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rel_path,
            project,
            dir_name,
            commit_sha,
            message_id,
            subject,
            base_commit,
            lists_json,
            cover,
        ),
    )
    if cover or subject:
        fcur = conn.execute(
            """
            INSERT INTO output_fts(ref_id, kind, title, body)
            VALUES (?, 'series', ?, ?)
            """,
            (rel_path, subject or dir_name, cover or ""),
        )
        if fcur.lastrowid is not None:
            conn.execute(
                "INSERT INTO fts_map(file_path, fts_rowid) VALUES (?, ?)",
                (rel_path, fcur.lastrowid),
            )


def _index_comparison(
    conn: sqlite3.Connection,
    records: Path,
    rel_path: str,
    data: dict[str, Any],
) -> None:
    name = Path(rel_path).stem
    md_path = (records / rel_path).with_suffix(".md")
    report_md: str | None = None
    if md_path.is_file():
        try:
            report_md = md_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            report_md = None
    conn.execute(
        """
        INSERT INTO comparisons(
            name, file_path, title, summary, baseline, runs_json, report_md
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            rel_path,
            _as_str(data.get("title")),
            _as_str(data.get("summary")),
            _as_int(data.get("baseline")),
            json.dumps(data.get("runs", [])),
            report_md,
        ),
    )


def _insert_metrics(
    conn: sqlite3.Connection,
    inv_id: int,
    raw_metrics: object,
) -> None:
    rows: list[tuple[int, str, float | None, str | None, str | None]] = []
    metric_list = _as_list(raw_metrics)
    metric_dict = _as_dict(raw_metrics)
    if metric_list:
        for raw_item in metric_list:
            item = _as_dict(raw_item)
            mname = _as_str(item.get("name"))
            if not mname:
                continue
            val = item.get("value")
            num = _as_float(val)
            txt = None if num is not None else (str(val) if val is not None else None)
            rows.append((inv_id, mname, num, txt, _as_str(item.get("unit"))))
    elif metric_dict:
        for mname, raw_item in metric_dict.items():
            item = _as_dict(raw_item)
            if item:
                val = item.get("value")
                unit = _as_str(item.get("unit"))
            else:
                val = raw_item
                unit = None
            num = _as_float(val)
            txt = None if num is not None else (str(val) if val is not None else None)
            rows.append((inv_id, mname, num, txt, unit))
    if rows:
        conn.executemany(
            """
            INSERT INTO metrics(invocation_id, name, value, value_text, unit)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows,
        )


def _insert_entry_tools(
    conn: sqlite3.Connection,
    entry_id: int,
    raw_tools: object,
) -> None:
    tool_rows: list[tuple[int, int, str, str, str | None, str | None]] = []
    for pos, raw_t in enumerate(_as_list(raw_tools)):
        t = _as_dict(raw_t)
        tname = _as_str(t.get("name"))
        tbuild = _as_str(t.get("build"))
        if tname and tbuild:
            tool_rows.append(
                (
                    entry_id,
                    pos,
                    tname,
                    tbuild,
                    _as_str(t.get("url")),
                    _as_str(t.get("version")),
                )
            )
    if tool_rows:
        conn.executemany(
            """
            INSERT INTO entry_tools(entry_id, position, name, build, url, version)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            tool_rows,
        )


def _insert_invocations(
    conn: sqlite3.Connection,
    entry_id: int,
    anchor_key: tuple[str, str | None, bool],
    raw_invs: object,
    taken_inv_anchors: set[str],
) -> None:
    record_name, shape, include_shape = anchor_key
    for inv_idx, raw_inv in enumerate(_as_list(raw_invs)):
        inv = _as_dict(raw_inv)
        if not inv:
            continue
        resources = _as_dict(inv.get("resources"))
        cpu = _as_dict(resources.get("cpu"))
        mem = _as_dict(resources.get("memory"))
        inv_anchor = _make_anchor(
            record_name, shape, taken_inv_anchors, include_shape=include_shape
        )
        icur = conn.execute(
            """
            INSERT INTO invocations(
                entry_id, invocation_index, anchor, run_id, started,
                duration_s, wall_command, cpu_user_s, cpu_sys_s,
                mem_peak_bytes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id,
                inv_idx,
                inv_anchor,
                _as_str(inv.get("run")),
                _as_str(inv.get("started")),
                _as_float(inv.get("seconds")),
                _as_str(inv.get("line")),
                _as_float(cpu.get("user_seconds")),
                _as_float(cpu.get("system_seconds")),
                _as_int(mem.get("peak")),
            ),
        )
        inv_id = icur.lastrowid
        if inv_id is not None:
            _insert_metrics(conn, inv_id, inv.get("metrics"))


def _latest_machine(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the latest invocation's machine dict (or entry fallback)."""
    invs = [_as_dict(x) for x in _as_list(entry.get("invocations"))]
    invs = [x for x in invs if x]
    if invs:
        latest = max(invs, key=lambda x: _as_str(x.get("started")) or "")
        machine = _as_dict(latest.get("machine"))
        if machine:
            return machine
    return _as_dict(entry.get("machine"))


def _index_entry(  # noqa: PLR0913
    conn: sqlite3.Connection,
    record_id: int,
    idx: int,
    entry: dict[str, Any],
    *,
    meta: tuple[str, str, str, str, bool],
    taken_anchors: set[str],
    taken_inv_anchors: set[str],
) -> None:
    rel_path, project, commit_name, record_name, multi_entry = meta
    build = _as_dict(entry.get("build"))
    cfg_list = _as_list(build.get("configuration"))
    build_config = "+".join(str(x) for x in cfg_list) if cfg_list else None
    build_arch = _as_str(build.get("arch"))
    build_compiler = _as_str(build.get("compiler"))
    shape = _as_str(entry.get("shape"))

    machine = _latest_machine(entry)
    device = _as_dict(machine.get("device")) or _as_dict(entry.get("device"))
    dev_queue = _as_dict(device.get("queue"))

    anchor = _make_anchor(record_name, shape, taken_anchors, include_shape=multi_entry)
    url_path = _make_url_path(
        project, commit_name, (build_config, build_arch, build_compiler), anchor
    )
    output_text = _extract_output(entry)

    ecur = conn.execute(
        """
        INSERT INTO entries(
            record_id, entry_index, anchor, url_path,
            command, status, exit_code, config_sha,
            build_config, build_arch, build_compiler,
            shape, machine_cpu, machine_arch, machine_json,
            device_model, device_max_hw_sectors_kb, device_json,
            output_text
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record_id,
            idx,
            anchor,
            url_path,
            _as_str(entry.get("command")) or "",
            _as_str(entry.get("status")) or "unknown",
            _as_int(entry.get("exit")),
            _as_str(entry.get("config")),
            build_config,
            build_arch,
            build_compiler,
            shape,
            _as_str(machine.get("cpu")),
            _as_str(machine.get("arch")),
            json.dumps(machine) if machine else None,
            _as_str(device.get("model")),
            _as_int_or_digits(dev_queue.get("max_hw_sectors_kb")),
            json.dumps(device) if device else None,
            output_text,
        ),
    )
    entry_id = ecur.lastrowid
    if entry_id is None:
        return
    if output_text:
        fcur = conn.execute(
            """
            INSERT INTO output_fts(ref_id, kind, title, body)
            VALUES (?, 'entry', ?, ?)
            """,
            (str(entry_id), f"{commit_name} {record_name}", output_text),
        )
        if fcur.lastrowid is not None:
            conn.execute(
                "INSERT INTO fts_map(file_path, fts_rowid) VALUES (?, ?)",
                (rel_path, fcur.lastrowid),
            )
    _insert_entry_tools(conn, entry_id, entry.get("tools"))
    _insert_invocations(
        conn,
        entry_id,
        (record_name, shape, multi_entry),
        entry.get("invocations"),
        taken_inv_anchors,
    )


def _index_record(
    conn: sqlite3.Connection,
    records: Path,
    rel_path: str,
    data: dict[str, Any],
) -> None:
    subject = _as_dict(data.get("subject"))
    entries = _as_list(data.get("entries"))
    if not subject or not entries:
        return

    project, commit_name, suite, record_name = _commit_parts(records, rel_path)
    proj_field = _as_str(subject.get("project"))
    if proj_field:
        project = proj_field

    cur = conn.execute(
        """
        INSERT INTO records(
            file_path, project, commit_sha, commit_name,
            subject_file, subject_test, subject_range, message_id,
            suite, record_name
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rel_path,
            project,
            _as_str(subject.get("commit")),
            commit_name,
            _as_str(subject.get("file")),
            _as_str(subject.get("test")),
            _as_str(subject.get("range")),
            _as_str(subject.get("message_id")),
            suite,
            record_name,
        ),
    )
    record_id = cur.lastrowid
    if record_id is None:
        return

    multi_entry = len(entries) > 1
    taken_anchors: set[str] = set()
    taken_inv_anchors: set[str] = set()
    for idx, raw_entry in enumerate(entries):
        entry = _as_dict(raw_entry)
        if entry:
            _index_entry(
                conn,
                record_id,
                idx,
                entry,
                meta=(rel_path, project, commit_name, record_name, multi_entry),
                taken_anchors=taken_anchors,
                taken_inv_anchors=taken_inv_anchors,
            )


def _delete_file_fts(conn: sqlite3.Connection, rel_path: str) -> None:
    conn.execute(
        """
        DELETE FROM output_fts
        WHERE rowid IN (SELECT fts_rowid FROM fts_map WHERE file_path = ?)
        """,
        (rel_path,),
    )


def _classify(rel_path: str, data: dict[str, Any]) -> str:
    if rel_path.endswith("/series.json") or rel_path == "series.json":
        return "series"
    parts = rel_path.split("/")
    if len(parts) == _COMPARISON_PARTS and parts[0] == "comparisons":
        return "comparison"
    if "entries" in data and "subject" in data:
        return "record"
    return "other"


def _open_writable(db_file: Path, *, force: bool) -> sqlite3.Connection:
    if force and db_file.exists():
        for suffix in ("", "-wal", "-shm"):
            Path(f"{db_file}{suffix}").unlink(missing_ok=True)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        if not _schema_matches(conn):
            conn.close()
            for suffix in ("", "-wal", "-shm"):
                Path(f"{db_file}{suffix}").unlink(missing_ok=True)
            conn = sqlite3.connect(str(db_file), isolation_level=None)
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(INDEX_SCHEMA_VERSION),),
            )
        else:
            conn.execute("PRAGMA foreign_keys = ON")
    except Exception:
        conn.close()
        raise
    return conn


def _index_one_file(
    conn: sqlite3.Connection,
    records: Path,
    rel_path: str,
    sig: tuple[int, int],
) -> bool:
    try:
        raw: object = json.loads((records / rel_path).read_bytes())
    except (OSError, json.JSONDecodeError):
        return False
    data = _as_dict(raw)
    if not data:
        return False
    kind = _classify(rel_path, data)
    mtime_ns, size_bytes = sig
    conn.execute(
        """
        INSERT INTO indexed_files(path, kind, mtime_ns, size_bytes)
        VALUES (?, ?, ?, ?)
        """,
        (rel_path, kind, mtime_ns, size_bytes),
    )
    if kind == "series":
        _index_series(conn, rel_path, data)
    elif kind == "comparison":
        _index_comparison(conn, records, rel_path, data)
    elif kind == "record":
        _index_record(conn, records, rel_path, data)
    return True


def sync(records: Path, *, force: bool = False) -> SyncStats:
    """Synchronize ``<records>/.krecords.sqlite`` with the JSON tree."""
    t0 = time.monotonic()
    records = records.resolve()
    with _sync_lock(records):
        conn = _open_writable(index_path(records), force=force)
        try:
            existing: dict[str, tuple[int, int]] = {
                str(row[0]): (int(row[1]), int(row[2]))
                for row in conn.execute(
                    "SELECT path, mtime_ns, size_bytes FROM indexed_files"
                )
            }
            current = _walk_records(records)
            to_remove = [p for p in existing if p not in current]
            to_update = [p for p, sig in current.items() if existing.get(p) != sig]
            unchanged = len(current) - len(to_update)

            indexed = 0
            conn.execute("BEGIN IMMEDIATE")
            try:
                for rel_path in to_remove:
                    _delete_file_fts(conn, rel_path)
                    conn.execute(
                        "DELETE FROM indexed_files WHERE path = ?", (rel_path,)
                    )
                for rel_path in to_update:
                    if rel_path in existing:
                        _delete_file_fts(conn, rel_path)
                        conn.execute(
                            "DELETE FROM indexed_files WHERE path = ?", (rel_path,)
                        )
                    if _index_one_file(conn, records, rel_path, current[rel_path]):
                        indexed += 1
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) "
                    "VALUES ('indexed_at_ns', ?)",
                    (str(time.time_ns()),),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()

    return SyncStats(
        indexed=indexed,
        removed=len(to_remove),
        unchanged=unchanged,
        elapsed_s=time.monotonic() - t0,
    )


def _is_stale(records: Path, db_file: Path) -> bool:
    if not db_file.is_file():
        return True
    try:
        db_mtime = db_file.stat().st_mtime_ns
    except OSError:
        return True
    probes = (
        records,
        records / ".git" / "logs" / "HEAD",
        records / ".git" / "index",
        records / "comparisons",
    )
    for probe in probes:
        try:
            if probe.exists() and probe.stat().st_mtime_ns > db_mtime:
                return True
        except OSError:
            continue
    return False


def open_readonly(records: Path, *, auto_sync: bool = True) -> sqlite3.Connection:
    """Open the derived index read-only with a strict SQL authorizer."""
    records = records.resolve()
    db_file = index_path(records)
    if auto_sync and _is_stale(records, db_file):
        sync(records)
    conn = sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_readonly_authorizer)
    except Exception:
        conn.close()
        raise
    return conn
