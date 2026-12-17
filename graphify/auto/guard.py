from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from graphify.auto.config import graphify_out_dir, read_json_resilient, to_posix_rel
from graphify.auto.cursor_store import load_cursor, save_cursor
from graphify.auto.delta import lookup_symbol_locations, render_file_outline
from graphify.auto.guardrails import is_code_extension
from graphify.auto.seed import graphify_cli_prefix
from graphify.auto.models import AutoConfig, HookDecision, NormalizedHookEvent

_ALLOW_PATH_RX = re.compile(
    r"(^|/)(?:users|home|root)/[^/]+/(\.?local-aide|\.gemini|\.cursor|\.agents)/"
    r"|(^|/)(skills|rules|agents|brain|artifacts|docs|references|notes|\.github)/"
    r"|(^|/)(skill|agents|claude|readme|changelog|contributing|plan|walkthrough|task)\.md$"
    r"|\.(mdc|md|txt|json|toml|yaml|yml|ini|cfg|env|lock)$",
    re.IGNORECASE,
)

_IDENT_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{2,64}$")
_READ_TOOLS = {"read_file", "view_file", "read"}
_GREP_TOOLS = {"grep_search", "grep"}
_MAX_NARROW_RANGE = 250
_MIN_GUARD_LINES = 80


def _extract_read_path(args: dict[str, Any], base_dir: str) -> str | None:
    for key in ("Path", "AbsolutePath", "path", "file_path", "target_file"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            p = val.strip()
            if not os.path.isabs(p):
                p = os.path.join(base_dir, p)
            return p
    return None


def _is_narrow_read(args: dict[str, Any]) -> bool:
    start = int(args.get("StartLine") or args.get("offset") or args.get("start_line_one_indexed") or 0)
    end = int(args.get("EndLine") or args.get("end_line_one_indexed") or 0)
    limit = int(args.get("limit") or 0)
    if start > 0 and end >= start and (end - start + 1) <= _MAX_NARROW_RANGE:
        return True
    if limit > 0 and limit <= _MAX_NARROW_RANGE:
        return True
    return False


def _count_lines_fast(path: Path, cap: int = 500) -> int:
    count = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in fh:
                count += 1
                if count > cap:
                    return count
    except OSError:
        return 0
    return count


def _extract_grep_query(args: dict[str, Any]) -> str:
    for key in ("Query", "pattern", "query", "regex"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def evaluate_tool_guard(
    event: NormalizedHookEvent,
    repo_root: str,
    project_id: str,
    config: AutoConfig,
) -> HookDecision:
    """Polished zero-LLM graph-first exploration guard.

    Never blocks narrow line-range reads, docs/configs, small files (<80L), or the same
    (tool, target) twice in a row. When intercepting a repeated untargeted code read or
    blind symbol grep on an indexed repo, returns exact symbol:line locations directly
    from .auto_symbol_index.json so the agent immediately switches to targeted ranges.
    """
    if not config.enforce_graph_first_guard:
        return HookDecision(kind="noop", reason="guard_disabled")

    out_dir = graphify_out_dir(repo_root)
    if not (out_dir / "graph.json").is_file():
        return HookDecision(kind="noop", reason="no_graph")

    tool_low = event.tool_name.strip().lower()
    if tool_low not in _READ_TOOLS and tool_low not in _GREP_TOOLS:
        return HookDecision(kind="noop", reason="unmonitored_tool")

    cursor = load_cursor(event.host, project_id, event.conversation_id, repo_root)
    prefix = graphify_cli_prefix()

    if tool_low in _READ_TOOLS:
        if _is_narrow_read(event.tool_args):
            return HookDecision(kind="noop", reason="narrow_read")
        base_dir = event.cwd or event.workspace_root or repo_root
        abs_path = _extract_read_path(event.tool_args, base_dir)
        if not abs_path:
            return HookDecision(kind="noop", reason="no_path")
        norm = abs_path.replace("\\", "/")
        if _ALLOW_PATH_RX.search(norm):
            return HookDecision(kind="noop", reason="allowed_path")
        if not is_code_extension(abs_path):
            return HookDecision(kind="noop", reason="non_code")
        rel = to_posix_rel(abs_path, repo_root)
        if not rel:
            return HookDecision(kind="noop", reason="outside_repo")

        fpath = Path(abs_path)
        if not fpath.is_file():
            return HookDecision(kind="noop", reason="missing_file")
        line_count = _count_lines_fast(fpath, cap=400)
        if line_count <= _MIN_GUARD_LINES:
            return HookDecision(kind="noop", reason="small_file")

        deny_key = f"read:{rel}"
        if cursor.last_denied_key == deny_key:
            # Anti-loop guarantee: never block the exact same untargeted read twice consecutively
            save_cursor(replace(cursor, last_denied_key=""))
            return HookDecision(kind="noop", reason="antiloop_allow")

        new_count = cursor.turn_full_code_reads + 1
        if cursor.turn_graph_queried or new_count <= config.free_untargeted_reads_per_turn:
            save_cursor(replace(cursor, turn_full_code_reads=new_count, last_denied_key=""))
            return HookDecision(kind="noop", reason="within_free_budget")

        sym_index = read_json_resilient(out_dir / ".auto_symbol_index.json")
        outline = render_file_outline(sym_index, rel, max_symbols=18)
        if not outline:
            save_cursor(replace(cursor, turn_full_code_reads=new_count))
            return HookDecision(kind="noop", reason="file_not_indexed")

        save_cursor(replace(cursor, turn_full_code_reads=new_count, last_denied_key=deny_key))
        line_note = f"{line_count}+" if line_count > 400 else str(line_count)
        reason = (
            f"Graph-first token guard: '{rel}' ({line_note} lines) is already indexed in graphify-out/. "
            f"Symbols: {outline}. "
            f"Re-call {event.tool_name} with a narrow StartLine/EndLine range for the exact symbol you need, "
            f"or run `{prefix} outline {rel}` / `{prefix} callers <NAME>`."
        )
        return HookDecision(kind="deny", reason=reason)

    # Blind symbol grep guard
    if cursor.turn_graph_queried:
        return HookDecision(kind="noop", reason="graph_already_queried")

    query = _extract_grep_query(event.tool_args)
    if not query or not _IDENT_RX.match(query):
        return HookDecision(kind="noop", reason="non_symbol_grep")

    deny_key = f"grep:{query}"
    if cursor.last_denied_key == deny_key:
        save_cursor(replace(cursor, last_denied_key=""))
        return HookDecision(kind="noop", reason="antiloop_allow")

    sym_index = read_json_resilient(out_dir / ".auto_symbol_index.json")
    hits = lookup_symbol_locations(sym_index, query, max_hits=8)
    if not hits:
        return HookDecision(kind="noop", reason="symbol_not_in_index")

    save_cursor(replace(cursor, last_denied_key=deny_key))
    hits_str = ", ".join(hits)
    reason = (
        f"Graph-first token guard: symbol '{query}' is already indexed in graphify-out/. "
        f"Matches: {hits_str}. "
        f"Run `{prefix} def {query}` or `{prefix} callers {query}`, or read_file the exact line range directly."
    )
    return HookDecision(kind="deny", reason=reason)


def observe_tool_usage(
    event: NormalizedHookEvent,
    repo_root: str,
    project_id: str,
) -> None:
    """Record when the agent runs a graphify CLI lookup or local_analyze so the guard stays frictionless."""
    tool_low = event.tool_name.strip().lower()
    queried = False
    if "local_analyze" in tool_low:
        queried = True
    elif tool_low in ("run_command", "shell", "bash"):
        cmd = str(
            event.tool_args.get("CommandLine")
            or event.tool_args.get("command")
            or event.tool_args.get("cmd")
            or ""
        ).lower()
        if "graphify" in cmd and any(
            sub in cmd
            for sub in (" def ", " callers ", " callees ", " outline ", " importers ", " chain ", " tests ", " query ", " path ", " explain ", " section ", " auto ")
        ):
            queried = True
    if not queried:
        return
    cursor = load_cursor(event.host, project_id, event.conversation_id, repo_root)
    if not cursor.turn_graph_queried:
        save_cursor(replace(cursor, turn_graph_queried=True, last_denied_key=""))
