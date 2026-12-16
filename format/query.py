# SPDX-License-Identifier: copyleft-next-0.3.1
"""Query a records tree through its derived SQLite index.

    krecord query [--records DIR] [--format json|table] SUBCOMMAND ...

Subcommands:
    sync         Refresh the derived SQLite index under DIR.
    info         Show corpus overview, projects, suites, and comparisons.
    commits      List tested commits and patch series with status counts.
    runs         Filter entries by commit, suite, status, build, or device.
    run          Show full details and metrics for one entry or anchor.
    compare      Compare metrics across a named study or explicit runs.
    regressions  Compare a commit against its base for failures and shifts.
    search       Full-text search across build/test outputs and cover letters.
    tables       List tables in the derived SQLite index with row counts.
    describe     Show columns and types of one table.
    sql          Execute a read-only SQL query (row-capped).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import index as idx

if TYPE_CHECKING:
    from collections.abc import Sequence

DEFAULT_BASE_URL = "http://127.0.0.1:8088"
MAX_SQL_ROWS = 1000
DEFAULT_SQL_ROWS = 500
MAX_OUTPUT_CHARS = 100_000
MAX_REPORT_CHARS = 32_768
MAX_CELL_CHARS = 4096
SQL_TIMEOUT_S = 5.0


class QueryError(ValueError):
    """Raised for invalid query arguments or unknown targets."""


def default_records_dir() -> Path:
    """Return the default krecords directory following XDG_STATE_HOME."""
    if env := os.environ.get("KRECORDS"):
        return Path(env)
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state / "krecords"


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}  # noqa: SIM118


def _full_url(base_url: str, url_path: str) -> str:
    return base_url.rstrip("/") + url_path


def _clamp_limit(limit: int, maximum: int = MAX_SQL_ROWS) -> int:
    if limit < 1:
        return 1
    return min(limit, maximum)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def records_info(
    records: Path,
    *,
    project: str | None = None,
) -> dict[str, Any]:
    """Return corpus overview, row counts, latest commits, and comparisons."""
    conn = idx.open_readonly(records)
    try:
        tables = (
            "indexed_files",
            "series",
            "records",
            "entries",
            "entry_tools",
            "invocations",
            "metrics",
            "comparisons",
        )
        counts: dict[str, int] = {}
        for tbl in tables:
            sql = f"SELECT count(*) FROM {tbl}"  # noqa: S608
            counts[tbl] = int(conn.execute(sql).fetchone()[0])
        projects = [_row_dict(r) for r in conn.execute("""
                SELECT project,
                       count(DISTINCT commit_name) AS commits,
                       count(*) AS record_files
                FROM records
                GROUP BY project
                ORDER BY record_files DESC
                """)]
        where = "WHERE r.project = ?" if project else ""
        params: tuple[object, ...] = (project,) if project else ()
        suites = [
            _row_dict(r)
            for r in conn.execute(
                f"""
                SELECT r.suite, count(e.id) AS entries
                FROM records r
                JOIN entries e ON e.record_id = r.id
                {where}
                GROUP BY r.suite
                ORDER BY entries DESC
                LIMIT 25
                """,  # noqa: S608
                params,
            )
        ]
        comparisons = [
            _row_dict(r)
            for r in conn.execute(
                "SELECT name, title, summary FROM comparisons ORDER BY name"
            )
        ]
        db_file = idx.index_path(records.resolve())
        return {
            "records_dir": str(records.resolve()),
            "index_path": str(db_file),
            "index_size_bytes": db_file.stat().st_size if db_file.is_file() else 0,
            "counts": counts,
            "projects": projects,
            "top_suites": suites,
            "comparisons": comparisons,
        }
    finally:
        conn.close()


def list_commits(
    records: Path,
    *,
    project: str | None = None,
    limit: int = 30,
    series_only: bool = False,
) -> dict[str, Any]:
    """List tested commits or patch series with status rollups."""
    limit = _clamp_limit(limit, 200)
    conn = idx.open_readonly(records)
    try:
        clauses: list[str] = []
        params: list[object] = []
        if project:
            clauses.append("r.project = ?")
            params.append(project)
        if series_only:
            clauses.append("s.message_id IS NOT NULL")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = conn.execute(
            f"""
            WITH inv_latest AS (
                SELECT entry_id, max(started) AS latest_started
                FROM invocations
                GROUP BY entry_id
            ),
            ser AS (
                SELECT commit_sha,
                       max(subject) AS subject,
                       max(message_id) AS message_id,
                       max(base_commit) AS base_commit
                FROM series
                WHERE commit_sha IS NOT NULL
                GROUP BY commit_sha
            )
            SELECT r.project,
                   r.commit_name,
                   r.commit_sha,
                   max(s.subject) AS subject,
                   max(s.message_id) AS message_id,
                   max(s.base_commit) AS base_commit,
                   count(DISTINCT r.suite) AS suites,
                   count(e.id) AS entries,
                   sum(CASE WHEN e.status = 'pass' THEN 1 ELSE 0 END) AS pass_count,
                   sum(CASE WHEN e.status = 'fail' THEN 1 ELSE 0 END) AS fail_count,
                   sum(CASE WHEN e.status = 'error' THEN 1 ELSE 0 END) AS error_count,
                   sum(CASE WHEN e.status = 'skip' THEN 1 ELSE 0 END) AS skip_count,
                   max(il.latest_started) AS latest_started
            FROM records r
            JOIN entries e ON e.record_id = r.id
            LEFT JOIN inv_latest il ON il.entry_id = e.id
            LEFT JOIN ser s ON s.commit_sha = r.commit_sha
            {where}
            GROUP BY r.project, r.commit_name, r.commit_sha
            ORDER BY latest_started DESC NULLS LAST, r.commit_name DESC
            LIMIT ?
            """,  # noqa: S608
            params,
        ).fetchall()
        return {"count": len(rows), "commits": [_row_dict(r) for r in rows]}
    finally:
        conn.close()


def find_runs(  # noqa: PLR0913
    records: Path,
    *,
    project: str | None = None,
    commit: str | None = None,
    suite: str | None = None,
    status: str | None = None,
    arch: str | None = None,
    compiler: str | None = None,
    config: str | None = None,
    device: str | None = None,
    shape: str | None = None,
    command_like: str | None = None,
    limit: int = 50,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Filter indexed entries by project, commit, suite, status, build, or device."""
    limit = _clamp_limit(limit, 500)
    conn = idx.open_readonly(records)
    try:
        clauses: list[str] = []
        params: list[object] = []
        exact_filters = (
            ("r.project = ?", project),
            ("r.suite = ?", suite),
            ("e.status = ?", status),
            ("e.build_arch = ?", arch),
            ("e.build_compiler = ?", compiler),
        )
        for clause, val in exact_filters:
            if val:
                clauses.append(clause)
                params.append(val)
        if commit:
            clauses.append("(r.commit_name = ? OR r.commit_sha LIKE ? ESCAPE '\\')")
            params.extend([commit, f"{_escape_like(commit)}%"])
        like_filters = (
            (
                "e.build_config LIKE ? ESCAPE '\\'",
                f"%{_escape_like(config)}%" if config else None,
            ),
            (
                "e.device_model LIKE ? ESCAPE '\\'",
                f"%{_escape_like(device)}%" if device else None,
            ),
            (
                "e.shape LIKE ? ESCAPE '\\'",
                f"{_escape_like(shape)}%" if shape else None,
            ),
            (
                "e.command LIKE ? ESCAPE '\\'",
                f"%{_escape_like(command_like)}%" if command_like else None,
            ),
        )
        for clause, val in like_filters:
            if val:
                clauses.append(clause)
                params.append(val)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit + 1)
        rows = conn.execute(
            f"""
            SELECT e.id AS entry_id,
                   e.anchor,
                   e.url_path,
                   r.project,
                   r.commit_name,
                   r.commit_sha,
                   r.suite,
                   r.record_name,
                   e.status,
                   e.exit_code,
                   e.build_config,
                   e.build_arch,
                   e.build_compiler,
                   e.shape,
                   e.device_model,
                   e.device_max_hw_sectors_kb,
                   e.command,
                   count(i.id) AS invocation_count,
                   max(i.started) AS latest_started
            FROM entries e
            JOIN records r ON r.id = e.record_id
            LEFT JOIN invocations i ON i.entry_id = e.id
            {where}
            GROUP BY e.id
            ORDER BY latest_started DESC NULLS LAST, e.id DESC
            LIMIT ?
            """,  # noqa: S608
            params,
        ).fetchall()
        truncated = len(rows) > limit
        items: list[dict[str, Any]] = []
        for r in rows[:limit]:
            d = _row_dict(r)
            d["url"] = _full_url(base_url, str(d.pop("url_path")))
            items.append(d)
        return {"count": len(items), "truncated": truncated, "runs": items}
    finally:
        conn.close()


def _fetch_entry_detail(
    conn: sqlite3.Connection,
    entry_row: sqlite3.Row,
    *,
    include_output: bool,
    output_max_chars: int,
    base_url: str,
) -> dict[str, Any]:
    d = _row_dict(entry_row)
    entry_id = int(d["entry_id"])
    d["url"] = _full_url(base_url, str(d.pop("url_path")))

    for json_col in ("machine_json", "device_json"):
        raw = d.pop(json_col, None)
        d[json_col[:-5]] = json.loads(raw) if isinstance(raw, str) else None

    out = d.pop("output_text", None)
    capped = max(0, min(output_max_chars, MAX_OUTPUT_CHARS))
    if include_output and isinstance(out, str):
        if capped == 0:
            d["output"] = ""
            d["output_truncated"] = bool(out)
        elif len(out) > capped:
            d["output"] = out[-capped:]
            d["output_truncated"] = True
        else:
            d["output"] = out
            d["output_truncated"] = False
    else:
        d["output"] = None
        d["output_truncated"] = False

    d["tools"] = [
        _row_dict(r)
        for r in conn.execute(
            """
            SELECT name, build, url, version
            FROM entry_tools
            WHERE entry_id = ?
            ORDER BY position
            """,
            (entry_id,),
        )
    ]

    invs: list[dict[str, Any]] = []
    for inv in conn.execute(
        """
        SELECT id, invocation_index, anchor, run_id, started, duration_s,
               wall_command, cpu_user_s, cpu_sys_s, mem_peak_bytes
        FROM invocations
        WHERE entry_id = ?
        ORDER BY invocation_index
        """,
        (entry_id,),
    ):
        idict = _row_dict(inv)
        inv_id = int(idict.pop("id"))
        idict["metrics"] = _metrics_for_invocation(conn, inv_id)
        invs.append(idict)
    d["invocations"] = invs
    return d


def get_run(  # noqa: PLR0913
    records: Path,
    *,
    entry_id: int | None = None,
    anchor: str | None = None,
    project: str | None = None,
    commit: str | None = None,
    include_output: bool = True,
    output_max_chars: int = 8000,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Return full detail, tools, machine/device facts, and metrics for one run."""
    if entry_id is None and not anchor:
        msg = "Provide either entry_id or anchor."
        raise QueryError(msg)
    conn = idx.open_readonly(records)
    try:
        resolved_id = entry_id
        if resolved_id is None and anchor:
            found = _resolve_target(
                conn,
                anchor=anchor,
                project=project,
                commit=commit,
            )
            if found is not None:
                resolved_id = int(found[0]["entry_id"])
        if resolved_id is None:
            msg = f"Run not found for {anchor!r}."
            raise QueryError(msg)
        row = conn.execute(
            """
            SELECT e.id AS entry_id, e.anchor, e.url_path,
                   r.file_path, r.project, r.commit_name, r.commit_sha,
                   r.suite, r.record_name, r.subject_file, r.subject_test,
                   e.command, e.status, e.exit_code, e.config_sha,
                   e.build_config, e.build_arch, e.build_compiler, e.shape,
                   e.machine_json, e.device_json, e.output_text
            FROM entries e
            JOIN records r ON r.id = e.record_id
            WHERE e.id = ?
            """,
            (resolved_id,),
        ).fetchone()
        if row is None:
            msg = f"Run not found for {resolved_id!r}."
            raise QueryError(msg)
        return _fetch_entry_detail(
            conn,
            row,
            include_output=include_output,
            output_max_chars=output_max_chars,
            base_url=base_url,
        )
    finally:
        conn.close()


def _metrics_for_invocation(
    conn: sqlite3.Connection,
    inv_id: int,
) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT name, value, value_text, unit FROM metrics WHERE invocation_id = ?",
        (inv_id,),
    ).fetchall()
    return {
        str(r["name"]): {
            "value": r["value"] if r["value"] is not None else r["value_text"],
            "unit": r["unit"],
        }
        for r in rows
    }


def _latest_metrics(
    conn: sqlite3.Connection, entry_id: int
) -> dict[str, dict[str, Any]]:
    inv = conn.execute(
        """
        SELECT id FROM invocations
        WHERE entry_id = ?
        ORDER BY invocation_index DESC
        LIMIT 1
        """,
        (entry_id,),
    ).fetchone()
    if inv is None:
        return {}
    return _metrics_for_invocation(conn, int(inv["id"]))


def _scope_clauses(
    *,
    project: str | None = None,
    commit: str | None = None,
    build: str | None = None,
    record: str | None = None,
    shape: str | None = None,
) -> tuple[list[str], list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if project:
        clauses.append("r.project = ?")
        params.append(project)
    if commit:
        clauses.append("(r.commit_name = ? OR r.commit_sha LIKE ? ESCAPE '\\')")
        params.extend([commit, f"{_escape_like(commit)}%"])
    if build:
        bparts = build.split("/")
        if len(bparts) == 3:  # noqa: PLR2004
            clauses.append(
                "e.build_config = ? AND e.build_arch = ? AND e.build_compiler = ?"
            )
            params.extend(bparts)
    if record:
        clauses.append("r.record_name = ?")
        params.append(record)
    if shape:
        clauses.append("e.shape LIKE ? ESCAPE '\\'")
        params.append(f"{_escape_like(shape)}%")
    return clauses, params


def _resolve_target(  # noqa: PLR0913
    conn: sqlite3.Connection,
    *,
    anchor: str | None = None,
    project: str | None = None,
    commit: str | None = None,
    build: str | None = None,
    record: str | None = None,
    shape: str | None = None,
) -> tuple[sqlite3.Row, int | None] | None:
    clauses, params = _scope_clauses(
        project=project, commit=commit, build=build, record=record, shape=shape
    )
    if anchor:
        iclauses = [*clauses, "i.anchor = ?"]
        irow = conn.execute(
            f"""
            SELECT e.id AS entry_id, i.id AS inv_id, i.anchor, e.url_path,
                   r.commit_name, r.record_name, e.status
            FROM invocations i
            JOIN entries e ON e.id = i.entry_id
            JOIN records r ON r.id = e.record_id
            WHERE {' AND '.join(iclauses)}
            ORDER BY i.id DESC LIMIT 1
            """,  # noqa: S608
            [*params, anchor],
        ).fetchone()
        if irow is not None:
            return irow, int(irow["inv_id"])
        eclauses = [*clauses, "e.anchor = ?"]
        erow = conn.execute(
            f"""
            SELECT e.id AS entry_id, e.anchor, e.url_path,
                   r.commit_name, r.record_name, e.status
            FROM entries e
            JOIN records r ON r.id = e.record_id
            WHERE {' AND '.join(eclauses)}
            ORDER BY e.id DESC LIMIT 1
            """,  # noqa: S608
            [*params, anchor],
        ).fetchone()
        if erow is not None:
            return erow, None
        return None
    if not clauses:
        return None
    erow = conn.execute(
        f"""
        SELECT e.id AS entry_id, e.anchor, e.url_path,
               r.commit_name, r.record_name, e.status
        FROM entries e
        JOIN records r ON r.id = e.record_id
        WHERE {' AND '.join(clauses)}
        ORDER BY e.id DESC LIMIT 1
        """,  # noqa: S608
        params,
    ).fetchone()
    return (erow, None) if erow is not None else None


def compare_runs(  # noqa: C901, PLR0912, PLR0913, PLR0915
    records: Path,
    *,
    comparison: str | None = None,
    anchors: Sequence[str] | None = None,
    entry_ids: Sequence[int] | None = None,
    metrics: Sequence[str] | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Compare metrics across a named comparison study or explicit runs."""
    conn = idx.open_readonly(records)
    try:
        title: str | None = None
        summary: str | None = None
        report_md: str | None = None
        baseline_idx = 0
        wanted_metrics: list[str] = list(metrics) if metrics else []
        targets: list[tuple[str, sqlite3.Row, int | None]] = []

        if comparison:
            crow = conn.execute(
                """
                SELECT name, title, summary, baseline, runs_json, report_md
                FROM comparisons WHERE name = ?
                """,
                (comparison,),
            ).fetchone()
            if crow is None:
                msg = f"Comparison {comparison!r} not found."
                raise QueryError(msg)
            title = crow["title"]
            summary = crow["summary"]
            raw_md = crow["report_md"]
            if isinstance(raw_md, str) and len(raw_md) > MAX_REPORT_CHARS:
                report_md = raw_md[:MAX_REPORT_CHARS]
            else:
                report_md = raw_md
            baseline_idx = int(crow["baseline"] or 0)
            raw_runs = cast("list[dict[str, Any]]", json.loads(crow["runs_json"]))
            for item in raw_runs:
                anc = item.get("anchor")
                lbl = item.get("label") or anc or "run"
                found = _resolve_target(
                    conn,
                    anchor=anc if isinstance(anc, str) else None,
                    project=item.get("project"),
                    commit=item.get("commit"),
                    build=item.get("build"),
                    record=item.get("record"),
                    shape=item.get("shape"),
                )
                if found is not None:
                    targets.append((str(lbl), found[0], found[1]))
        elif anchors:
            for anc in anchors:
                found = _resolve_target(conn, anchor=anc)
                if found is not None:
                    targets.append((anc, found[0], found[1]))
        elif entry_ids:
            for eid in entry_ids:
                erow = conn.execute(
                    """
                    SELECT e.id AS entry_id, e.anchor, e.url_path,
                           r.commit_name, r.record_name, e.status
                    FROM entries e
                    JOIN records r ON r.id = e.record_id
                    WHERE e.id = ?
                    """,
                    (eid,),
                ).fetchone()
                if erow is not None:
                    targets.append((str(erow["anchor"]), erow, None))
        else:
            msg = "Provide comparison, anchors, or entry_ids."
            raise QueryError(msg)

        if not targets:
            msg = "No matching runs found for comparison."
            raise QueryError(msg)

        run_list: list[dict[str, Any]] = []
        per_run_metrics: list[dict[str, dict[str, Any]]] = []
        all_metric_names: list[str] = []
        seen_names: set[str] = set()

        for label, erow, inv_id in targets:
            eid = int(erow["entry_id"])
            m = (
                _metrics_for_invocation(conn, inv_id)
                if inv_id is not None
                else _latest_metrics(conn, eid)
            )
            per_run_metrics.append(m)
            for mname in m:
                if mname not in seen_names:
                    seen_names.add(mname)
                    all_metric_names.append(mname)
            url_path = str(erow["url_path"])
            anc = str(erow["anchor"])
            if "#" in url_path:
                url_path = url_path.rsplit("#", 1)[0] + "#" + anc
            run_list.append(
                {
                    "label": label,
                    "entry_id": eid,
                    "anchor": anc,
                    "commit_name": erow["commit_name"],
                    "record_name": erow["record_name"],
                    "status": erow["status"],
                    "url": _full_url(base_url, url_path),
                }
            )

        selected = wanted_metrics or all_metric_names[:40]
        base_idx = min(max(baseline_idx, 0), len(run_list) - 1)
        base_metrics = per_run_metrics[base_idx]

        table: list[dict[str, Any]] = []
        for mname in selected:
            base_entry = base_metrics.get(mname)
            base_val = base_entry["value"] if base_entry else None
            unit = base_entry["unit"] if base_entry else None
            cells: list[dict[str, Any]] = []
            for m in per_run_metrics:
                ent = m.get(mname)
                val = ent["value"] if ent else None
                if unit is None and ent is not None:
                    unit = ent["unit"]
                delta: float | None = None
                pct: float | None = None
                if isinstance(val, (int, float)) and isinstance(base_val, (int, float)):
                    delta = round(float(val) - float(base_val), 6)
                    if base_val != 0:
                        pct = round(
                            (float(val) - float(base_val)) / float(base_val) * 100, 2
                        )
                cells.append({"value": val, "delta": delta, "pct_change": pct})
            table.append({"metric": mname, "unit": unit, "values": cells})

        result: dict[str, Any] = {
            "title": title,
            "summary": summary,
            "baseline_index": base_idx,
            "runs": run_list,
            "metrics": table,
        }
        if comparison:
            result["comparison_url"] = _full_url(
                base_url, f"/comparisons/{comparison}/index.html"
            )
            result["report_md"] = report_md
        return result
    finally:
        conn.close()


def find_regressions(  # noqa: C901, PLR0912, PLR0913
    records: Path,
    *,
    commit: str,
    base_commit: str | None = None,
    project: str | None = None,
    threshold_pct: float = 5.0,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Compare a commit against its base for status failures and metric shifts."""
    conn = idx.open_readonly(records)
    try:
        where_proj = "AND r.project = ?" if project else ""
        params_c: list[object] = [commit, f"{_escape_like(commit)}%"]
        if project:
            params_c.append(project)
        target_rows = conn.execute(
            f"""
            SELECT e.id AS entry_id, e.anchor, e.url_path, r.project,
                   r.commit_name, r.commit_sha, r.record_name,
                   e.status, e.command, e.build_config, e.build_arch,
                   e.build_compiler, e.shape
            FROM entries e
            JOIN records r ON r.id = e.record_id
            WHERE (r.commit_name = ? OR r.commit_sha LIKE ? ESCAPE '\\') {where_proj}
            ORDER BY e.id ASC
            """,  # noqa: S608
            params_c,
        ).fetchall()
        if not target_rows:
            msg = f"No entries found for commit {commit!r}."
            raise QueryError(msg)

        resolved_base = base_commit
        if not resolved_base:
            sha = target_rows[0]["commit_sha"]
            if sha:
                srow = conn.execute(
                    "SELECT base_commit FROM series WHERE commit_sha = ? LIMIT 1",
                    (sha,),
                ).fetchone()
                if srow and srow["base_commit"]:
                    resolved_base = str(srow["base_commit"])
        if not resolved_base:
            msg = f"No base_commit specified or recorded in series.json for {commit!r}."
            raise QueryError(msg)

        params_b: list[object] = [resolved_base, f"{_escape_like(resolved_base)}%"]
        if project:
            params_b.append(project)
        base_rows = conn.execute(
            f"""
            SELECT e.id AS entry_id, e.anchor, e.url_path, r.project,
                   r.record_name, e.status, e.command, e.build_config,
                   e.build_arch, e.build_compiler, e.shape
            FROM entries e
            JOIN records r ON r.id = e.record_id
            WHERE (r.commit_name = ? OR r.commit_sha LIKE ? ESCAPE '\\') {where_proj}
            ORDER BY e.id ASC
            """,  # noqa: S608
            params_b,
        ).fetchall()

        def key_of(row: sqlite3.Row) -> tuple[object, ...]:
            return (
                row["project"],
                row["record_name"],
                row["build_config"],
                row["build_arch"],
                row["build_compiler"],
                row["command"],
                row["shape"],
            )

        base_map = {key_of(r): r for r in base_rows}
        status_regressions: list[dict[str, Any]] = []
        metric_shifts: list[dict[str, Any]] = []
        matched = 0

        for trow in target_rows:
            brow = base_map.get(key_of(trow))
            if brow is None:
                continue
            matched += 1
            if trow["status"] != brow["status"] and trow["status"] in {"fail", "error"}:
                status_regressions.append(
                    {
                        "record_name": trow["record_name"],
                        "base_status": brow["status"],
                        "status": trow["status"],
                        "anchor": trow["anchor"],
                        "url": _full_url(base_url, str(trow["url_path"])),
                    }
                )
            tm = _latest_metrics(conn, int(trow["entry_id"]))
            bm = _latest_metrics(conn, int(brow["entry_id"]))
            for mname, tent in tm.items():
                bent = bm.get(mname)
                if not bent:
                    continue
                tv, bv = tent["value"], bent["value"]
                if (
                    isinstance(tv, (int, float))
                    and isinstance(bv, (int, float))
                    and bv != 0
                ):
                    pct = (float(tv) - float(bv)) / float(bv) * 100.0
                    if abs(pct) >= threshold_pct:
                        metric_shifts.append(
                            {
                                "record_name": trow["record_name"],
                                "metric": mname,
                                "unit": tent["unit"],
                                "base_value": bv,
                                "value": tv,
                                "pct_change": round(pct, 2),
                                "anchor": trow["anchor"],
                                "url": _full_url(base_url, str(trow["url_path"])),
                            }
                        )

        metric_shifts.sort(key=lambda x: abs(float(x["pct_change"])), reverse=True)
        return {
            "commit": commit,
            "base_commit": resolved_base,
            "matched_entries": matched,
            "status_regressions": status_regressions[:100],
            "metric_shifts": metric_shifts[:100],
        }
    finally:
        conn.close()


def _quote_fts_query(raw: str) -> str:
    tokens = [tok for tok in raw.split() if tok]
    return " ".join('"' + tok.replace('"', '""') + '"' for tok in tokens)


def search_output(  # noqa: PLR0913
    records: Path,
    *,
    query: str,
    project: str | None = None,
    commit: str | None = None,
    status: str | None = None,
    limit: int = 25,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Full-text search build/test outputs and series cover letters via FTS5."""
    if not query or not query.strip():
        msg = "Search query must not be empty."
        raise QueryError(msg)
    limit = _clamp_limit(limit, 200)
    conn = idx.open_readonly(records)
    try:
        clauses = ["output_fts MATCH ?"]
        tail_params: list[object] = []
        if project:
            clauses.append("COALESCE(r.project, s.project) = ?")
            tail_params.append(project)
        if commit:
            esc = f"{_escape_like(commit)}%"
            clauses.append(
                "(r.commit_name = ? OR r.commit_sha LIKE ? ESCAPE '\\' "
                "OR s.commit_sha LIKE ? ESCAPE '\\')"
            )
            tail_params.extend([commit, esc, esc])
        if status:
            clauses.append("e.status = ?")
            tail_params.append(status)
        tail_params.append(limit)
        sql = f"""
            SELECT output_fts.kind,
                   output_fts.ref_id,
                   output_fts.title,
                   snippet(output_fts, 3, '>>>', '<<<', '...', 20) AS snippet,
                   e.id AS entry_id,
                   e.anchor,
                   e.url_path,
                   e.status,
                   COALESCE(r.project, s.project) AS project,
                   COALESCE(r.commit_name, s.dir_name) AS commit_name,
                   r.record_name
            FROM output_fts
            LEFT JOIN entries e
                ON output_fts.kind = 'entry'
                AND e.id = CAST(output_fts.ref_id AS INTEGER)
            LEFT JOIN records r ON r.id = e.record_id
            LEFT JOIN series s
                ON output_fts.kind = 'series'
                AND s.file_path = output_fts.ref_id
            WHERE {' AND '.join(clauses)}
            ORDER BY bm25(output_fts)
            LIMIT ?
        """  # noqa: S608
        try:
            rows = conn.execute(sql, [query, *tail_params]).fetchall()
        except sqlite3.OperationalError:
            safe_q = _quote_fts_query(query)
            try:
                rows = conn.execute(sql, [safe_q, *tail_params]).fetchall()
            except sqlite3.Error as exc:
                msg = f"Search error: {exc}"
                raise QueryError(msg) from exc
        except sqlite3.Error as exc:
            msg = f"Search error: {exc}"
            raise QueryError(msg) from exc

        hits: list[dict[str, Any]] = []
        for r in rows:
            d = _row_dict(r)
            url_path = d.pop("url_path", None)
            d["url"] = _full_url(base_url, str(url_path)) if url_path else None
            hits.append(d)
        return {"query": query, "count": len(hits), "hits": hits}
    finally:
        conn.close()


def list_tables(records: Path) -> dict[str, Any]:
    """List tables in the derived SQLite index with row counts."""
    conn = idx.open_readonly(records)
    try:
        rows = conn.execute("""
            SELECT name, type
            FROM sqlite_master
            WHERE type IN ('table', 'view')
              AND name NOT LIKE 'sqlite_%'
              AND name NOT LIKE 'output_fts_%'
            ORDER BY name
            """).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            name = str(r["name"])
            sql = f'SELECT count(*) FROM "{name}"'  # noqa: S608
            cnt = int(conn.execute(sql).fetchone()[0])
            out.append({"name": name, "type": r["type"], "row_count": cnt})
        return {"tables": out}
    finally:
        conn.close()


def describe_table(records: Path, table_name: str) -> dict[str, Any]:
    """Return column names and types for one table in the derived index."""
    if not table_name.replace("_", "").isalnum():
        msg = f"Invalid table name {table_name!r}."
        raise QueryError(msg)
    conn = idx.open_readonly(records)
    try:
        rows = conn.execute(
            """
            SELECT name, type, "notnull", pk
            FROM pragma_table_info(?)
            """,
            (table_name,),
        ).fetchall()
        if not rows:
            msg = f"Table {table_name!r} not found."
            raise QueryError(msg)
        return {"table": table_name, "columns": [_row_dict(r) for r in rows]}
    finally:
        conn.close()


def _trim_cell(value: object) -> object:
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        return value[:MAX_CELL_CHARS] + "...(truncated)"
    return value


def run_sql(
    records: Path,
    sql: str,
    *,
    limit: int = DEFAULT_SQL_ROWS,
) -> dict[str, Any]:
    """Execute a read-only SQL query against the derived index with a row cap."""
    cap = _clamp_limit(limit, MAX_SQL_ROWS)
    conn = idx.open_readonly(records)
    deadline = time.monotonic() + SQL_TIMEOUT_S
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(sql)
        cols = [str(d[0]) for d in (cur.description or [])]
        fetched = cur.fetchmany(cap + 1)
        truncated = len(fetched) > cap
        rows = [[_trim_cell(v) for v in r] for r in fetched[:cap]]
        return {
            "columns": cols,
            "row_count": len(rows),
            "truncated": truncated,
            "rows": rows,
        }
    except sqlite3.Error as exc:
        msg = f"SQL error: {exc}"
        raise QueryError(msg) from exc
    finally:
        conn.close()


def _clean_cell(val: object) -> str:
    if val is None:
        return ""
    return str(val).replace("\r", " ").replace("\n", " ")


def _format_table(data: object) -> str:
    cols: list[str]
    rows: list[list[str]]
    if not isinstance(data, dict):
        return json.dumps(data, indent=2)
    mapping = cast("dict[str, Any]", data)
    if "columns" in mapping and "rows" in mapping:
        raw_cols = cast("list[object]", mapping["columns"])
        raw_rows = cast("list[list[object]]", mapping["rows"])
        cols = [_clean_cell(c) for c in raw_cols]
        rows = [[_clean_cell(v) for v in r[: len(cols)]] for r in raw_rows]
    else:
        for key in ("commits", "runs", "hits", "tables", "columns"):
            val = mapping.get(key)
            if isinstance(val, list) and val and isinstance(val[0], dict):
                dicts = cast("list[dict[str, Any]]", val)
                cols = list(dicts[0].keys())
                rows = [[_clean_cell(r.get(c)) for c in cols] for r in dicts]
                break
        else:
            return json.dumps(mapping, indent=2)

    widths = [len(c) for c in cols]
    for r in rows:
        for i, cell in enumerate(r[: len(widths)]):
            widths[i] = min(max(widths[i], len(cell)), 60)
    sep = "  "
    header = sep.join(c.ljust(widths[i])[: widths[i]] for i, c in enumerate(cols))
    rule = sep.join("-" * widths[i] for i in range(len(cols)))
    body = [
        sep.join(
            cell.ljust(widths[i])[: widths[i]] for i, cell in enumerate(r[: len(cols)])
        )
        for r in rows
    ]
    return "\n".join([header, rule, *body])


def _add_subcommands(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="subcommand", required=True)
    p_sync = sub.add_parser("sync", help="Refresh the derived SQLite index.")
    p_sync.add_argument("--force", action="store_true", help="Rebuild from scratch.")

    p_info = sub.add_parser("info", help="Show corpus overview.")
    p_info.add_argument("--project")

    p_commits = sub.add_parser("commits", help="List commits and patch series.")
    p_commits.add_argument("--project")
    p_commits.add_argument("--limit", type=int, default=30)
    p_commits.add_argument("--series-only", action="store_true")

    p_runs = sub.add_parser("runs", help="Filter runs.")
    for opt in (
        "--project",
        "--commit",
        "--suite",
        "--status",
        "--arch",
        "--compiler",
        "--config",
        "--device",
        "--shape",
        "--command-like",
    ):
        p_runs.add_argument(opt)
    p_runs.add_argument("--limit", type=int, default=50)

    p_run = sub.add_parser("run", help="Inspect one run.")
    p_run.add_argument("--entry-id", type=int)
    p_run.add_argument("--anchor")
    p_run.add_argument("--project")
    p_run.add_argument("--commit")
    p_run.add_argument("--no-output", action="store_true")

    p_cmp = sub.add_parser("compare", help="Compare runs or a named study.")
    p_cmp.add_argument("--comparison")
    p_cmp.add_argument("--anchor", action="append", dest="anchors")
    p_cmp.add_argument("--entry-id", type=int, action="append", dest="entry_ids")
    p_cmp.add_argument("--metric", action="append", dest="metrics")

    p_reg = sub.add_parser("regressions", help="Find regressions vs a base commit.")
    p_reg.add_argument("--commit", required=True)
    p_reg.add_argument("--base-commit")
    p_reg.add_argument("--project")
    p_reg.add_argument("--threshold-pct", type=float, default=5.0)

    p_srch = sub.add_parser(
        "search", help="Full-text search outputs and cover letters."
    )
    p_srch.add_argument("query")
    p_srch.add_argument("--project")
    p_srch.add_argument("--commit")
    p_srch.add_argument("--status")
    p_srch.add_argument("--limit", type=int, default=25)

    sub.add_parser("tables", help="List tables in the derived SQLite index.")
    p_desc = sub.add_parser("describe", help="Describe columns of a table.")
    p_desc.add_argument("table_name")

    p_sql = sub.add_parser("sql", help="Run a read-only SQL query.")
    p_sql.add_argument("sql")
    p_sql.add_argument("--limit", type=int, default=DEFAULT_SQL_ROWS)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="krecord query",
        description="Query a krecords tree via its derived SQLite index.",
    )
    parser.add_argument(
        "--records",
        type=Path,
        default=default_records_dir(),
        help="Path to the krecords directory (default: $KRECORDS or XDG state).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "table"),
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help="Base URL for rendered dashboard links.",
    )
    _add_subcommands(parser)
    return parser


def _dispatch(  # noqa: C901, PLR0911
    args: argparse.Namespace,
) -> dict[str, Any]:
    records: Path = args.records
    match args.subcommand:
        case "sync":
            st = idx.sync(records, force=args.force)
            return {
                "indexed": st.indexed,
                "removed": st.removed,
                "unchanged": st.unchanged,
                "elapsed_s": round(st.elapsed_s, 3),
            }
        case "info":
            return records_info(records, project=args.project)
        case "commits":
            return list_commits(
                records,
                project=args.project,
                limit=args.limit,
                series_only=args.series_only,
            )
        case "runs":
            return find_runs(
                records,
                project=args.project,
                commit=args.commit,
                suite=args.suite,
                status=args.status,
                arch=args.arch,
                compiler=args.compiler,
                config=args.config,
                device=args.device,
                shape=args.shape,
                command_like=args.command_like,
                limit=args.limit,
                base_url=args.base_url,
            )
        case "run":
            return get_run(
                records,
                entry_id=args.entry_id,
                anchor=args.anchor,
                project=args.project,
                commit=args.commit,
                include_output=not args.no_output,
                base_url=args.base_url,
            )
        case "compare":
            return compare_runs(
                records,
                comparison=args.comparison,
                anchors=args.anchors,
                entry_ids=args.entry_ids,
                metrics=args.metrics,
                base_url=args.base_url,
            )
        case "regressions":
            return find_regressions(
                records,
                commit=args.commit,
                base_commit=args.base_commit,
                project=args.project,
                threshold_pct=args.threshold_pct,
                base_url=args.base_url,
            )
        case "search":
            return search_output(
                records,
                query=args.query,
                project=args.project,
                commit=args.commit,
                status=args.status,
                limit=args.limit,
                base_url=args.base_url,
            )
        case "tables":
            return list_tables(records)
        case "describe":
            return describe_table(records, args.table_name)
        case "sql":
            return run_sql(records, args.sql, limit=args.limit)
        case _:
            msg = f"Unknown subcommand {args.subcommand!r}."
            raise QueryError(msg)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = _dispatch(args)
    except QueryError as exc:
        sys.stderr.write(f"krecord query: {exc}\n")
        return 1
    text = (
        _format_table(result)
        if args.format == "table"
        else json.dumps(result, indent=2)
    )
    sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
