#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
"""MCP server exposing read-only krecords queries over stdio or Streamable HTTP.

    krecord mcp [--records DIR] [--site DIR]
                [--transport stdio|streamable-http]
                [--host 127.0.0.1] [--port 8088]
                [--base-url http://127.0.0.1:8088]

Every tool delegates to format/query.py, which reads the derived SQLite index
at ``<records>/.krecords.sqlite`` with a strict read-only authorizer.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import query as q
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

if TYPE_CHECKING:
    from collections.abc import Sequence

SERVER_INSTRUCTIONS = """\
krecords-mcp: Query and analyze krecords test, build, and benchmark archives.

# Recommended workflow
1. Start with records_info to see projects, suites, comparisons, and table sizes.
2. Use list_commits, find_runs, get_run, compare_runs, find_regressions, or
   search_output for common tasks.
3. Use list_tables, describe_table, and query (read-only SQL) for ad-hoc analysis.

# Key tables in the derived SQLite index
- series: commit_sha, message_id, subject, base_commit, cover_letter.
- records: project, commit_sha, commit_name, suite, record_name, subject_file,
  subject_test.
- entries: record_id, anchor, url_path, command, status, exit_code, build_config,
  build_arch, build_compiler, shape, device_model, device_max_hw_sectors_kb,
  output_text.
- entry_tools: entry_id, name, build, url, version.
- invocations: entry_id, anchor, run_id, started, duration_s, cpu_user_s,
  cpu_sys_s, mem_peak_bytes.
- metrics: invocation_id, name, value (REAL), value_text, unit.
- comparisons: name, title, summary, baseline, runs_json, report_md.
- output_fts: FTS5 virtual table over entries.output_text and series.cover_letter.
"""

_READONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def _parse_int(val: int | str | None, default: int, name: str) -> int:
    if val is None:
        return default
    if isinstance(val, bool):
        msg = f"{name} must be an integer, not bool."
        raise q.QueryError(msg)
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        msg = f"{name} must be an integer: {val!r}."
        raise q.QueryError(msg) from exc


def _parse_opt_int(val: int | str | None, name: str) -> int | None:
    if val is None:
        return None
    return _parse_int(val, 0, name)


def _parse_float(val: float | str | None, default: float, name: str) -> float:
    if val is None:
        return default
    if isinstance(val, bool):
        msg = f"{name} must be a number, not bool."
        raise q.QueryError(msg)
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        msg = f"{name} must be a number: {val!r}."
        raise q.QueryError(msg) from exc
    if not math.isfinite(num):
        msg = f"{name} must be finite: {val!r}."
        raise q.QueryError(msg)
    return num


def _register_domain_tools(server: MCPServer, bound: Path, base_url: str) -> None:
    @server.tool(
        name="records_info",
        description=(
            "Return corpus overview: projects, table row counts, top suites, "
            "named comparisons, and index size. Start here."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def records_info(project: str | None = None) -> dict[str, Any]:
        return q.records_info(bound, project=project)

    @server.tool(
        name="list_commits",
        description=(
            "List tested commits and patch series with pass/fail/error/skip "
            "counts, base_commit, subject, and latest timestamp."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def list_commits(
        project: str | None = None,
        limit: int | str = 30,
        series_only: bool = False,  # noqa: FBT001, FBT002
    ) -> dict[str, Any]:
        lim = _parse_int(limit, 30, "limit")
        return q.list_commits(
            bound, project=project, limit=lim, series_only=series_only
        )

    @server.tool(
        name="find_runs",
        description=(
            "Filter runs by project, commit, suite, status, arch, compiler, "
            "config, device, machine shape, or command substring. Returns "
            "anchors and dashboard URLs."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def find_runs(  # noqa: PLR0913, PLR0917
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
        limit: int | str = 50,
    ) -> dict[str, Any]:
        lim = _parse_int(limit, 50, "limit")
        return q.find_runs(
            bound,
            project=project,
            commit=commit,
            suite=suite,
            status=status,
            arch=arch,
            compiler=compiler,
            config=config,
            device=device,
            shape=shape,
            command_like=command_like,
            limit=lim,
            base_url=base_url,
        )

    @server.tool(
        name="get_run",
        description=(
            "Get full details for one run by anchor or entry_id: tools, "
            "machine and device facts, invocations, metrics, output tail, "
            "and dashboard URL."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def get_run(  # noqa: PLR0913, PLR0917
        entry_id: int | str | None = None,
        anchor: str | None = None,
        project: str | None = None,
        commit: str | None = None,
        include_output: bool = True,  # noqa: FBT001, FBT002
        output_max_chars: int | str = 8000,
    ) -> dict[str, Any]:
        eid = _parse_opt_int(entry_id, "entry_id")
        max_chars = _parse_int(output_max_chars, 8000, "output_max_chars")
        return q.get_run(
            bound,
            entry_id=eid,
            anchor=anchor,
            project=project,
            commit=commit,
            include_output=include_output,
            output_max_chars=max_chars,
            base_url=base_url,
        )

    @server.tool(
        name="compare_runs",
        description=(
            "Compare metrics (with deltas and percent change vs baseline) "
            "across a named comparisons/*.json study or a list of anchors "
            "or entry_ids."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def compare_runs(
        comparison: str | None = None,
        anchors: list[str] | None = None,
        entry_ids: list[int | str] | None = None,
        metrics: list[str] | None = None,
    ) -> dict[str, Any]:
        parsed_ids = (
            [_parse_int(eid, 0, "entry_ids") for eid in entry_ids]
            if entry_ids is not None
            else None
        )
        return q.compare_runs(
            bound,
            comparison=comparison,
            anchors=anchors,
            entry_ids=parsed_ids,
            metrics=metrics,
            base_url=base_url,
        )


def _register_analysis_tools(server: MCPServer, bound: Path, base_url: str) -> None:
    @server.tool(
        name="find_regressions",
        description=(
            "Compare a commit against its base commit (or series.base_commit) "
            "to surface status regressions and metric shifts above threshold_pct."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def find_regressions(
        commit: str,
        base_commit: str | None = None,
        project: str | None = None,
        threshold_pct: float | str = 5.0,
    ) -> dict[str, Any]:
        thresh = _parse_float(threshold_pct, 5.0, "threshold_pct")
        return q.find_regressions(
            bound,
            commit=commit,
            base_commit=base_commit,
            project=project,
            threshold_pct=thresh,
            base_url=base_url,
        )

    @server.tool(
        name="search_output",
        description=(
            "Full-text search (FTS5) across build/test outputs and series "
            "cover letters. Returns matching snippets, anchors, and URLs."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def search_output(
        query: str,
        project: str | None = None,
        commit: str | None = None,
        status: str | None = None,
        limit: int | str = 25,
    ) -> dict[str, Any]:
        lim = _parse_int(limit, 25, "limit")
        return q.search_output(
            bound,
            query=query,
            project=project,
            commit=commit,
            status=status,
            limit=lim,
            base_url=base_url,
        )

    @server.tool(
        name="list_tables",
        description="List tables in the derived SQLite index with row counts.",
        annotations=_READONLY_ANNOTATIONS,
    )
    def list_tables() -> dict[str, Any]:
        return q.list_tables(bound)

    @server.tool(
        name="describe_table",
        description="Get column names and types for one table in the derived index.",
        annotations=_READONLY_ANNOTATIONS,
    )
    def describe_table(table_name: str) -> dict[str, Any]:
        return q.describe_table(bound, table_name)

    @server.tool(
        name="query",
        description=(
            "Run a read-only SQL query against the derived SQLite index. "
            "Writes and mutating pragmas are blocked; results cap at limit "
            "(default 500, max 1000)."
        ),
        annotations=_READONLY_ANNOTATIONS,
    )
    def query_sql(sql: str, limit: int | str = q.DEFAULT_SQL_ROWS) -> dict[str, Any]:
        lim = _parse_int(limit, q.DEFAULT_SQL_ROWS, "limit")
        return q.run_sql(bound, sql, limit=lim)


def build_server(
    records: Path,
    *,
    base_url: str = q.DEFAULT_BASE_URL,
) -> MCPServer:
    """Create a configured krecords-mcp MCPServer bound to one records tree."""
    bound = records.resolve()
    server = MCPServer(
        "krecords-mcp",
        title="krecords MCP",
        description="Read-only SQLite and domain query tools for krecords archives.",
        instructions=SERVER_INSTRUCTIONS,
    )
    _register_domain_tools(server, bound, base_url)
    _register_analysis_tools(server, bound, base_url)
    return server


def build_http_app(
    server: MCPServer,
    *,
    host: str = "127.0.0.1",
    site: Path | None = None,
) -> Starlette:
    """Build the Starlette ASGI app serving /mcp and optional gzipped static HTML."""
    security = (
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=[
                "http://127.0.0.1:*",
                "http://localhost:*",
                "http://[::1]:*",
            ],
        )
        if host in {"127.0.0.1", "localhost", "::1"}
        else None
    )
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=security,
        host=host,
    )
    if site is not None:
        # Keep GZipMiddleware on the static sub-app only so /mcp SSE streams stay
        # unbuffered.
        static_app = Starlette(
            routes=[
                Mount(
                    "/",
                    app=StaticFiles(
                        directory=str(site.resolve()), html=True, check_dir=False
                    ),
                )
            ],
            middleware=[Middleware(GZipMiddleware, minimum_size=1024)],
        )
        app.mount("/", static_app)
    return app


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="krecord mcp",
        description="Serve krecords queries over MCP (stdio or Streamable HTTP).",
    )
    parser.add_argument(
        "--records",
        type=Path,
        default=q.default_records_dir(),
        help="Path to the krecords directory.",
    )
    parser.add_argument(
        "--site",
        type=Path,
        default=None,
        help="Optional rendered kresults HTML directory to serve on / alongside /mcp.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http transport (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8088,
        help="Bind port for streamable-http transport (default: 8088).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Base URL for rendered dashboard links (default: http://HOST:PORT).",
    )
    args = parser.parse_args(argv)
    base_url = args.base_url or f"http://{args.host}:{args.port}"
    server = build_server(args.records, base_url=base_url)
    if args.transport == "streamable-http":
        app = build_http_app(server, host=args.host, site=args.site)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    else:
        server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
