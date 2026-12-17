from __future__ import annotations

import re
import shutil
from collections import Counter, defaultdict
from typing import Any

from graphify.auto.models import estimate_tokens

_LINE_RE = re.compile(r"^L(\d+)")


def parse_line_number(source_location: str | None) -> int:
    if not source_location:
        return 0
    m = _LINE_RE.match(str(source_location).strip())
    return int(m.group(1)) if m else 0


def graphify_cli_prefix() -> str:
    if shutil.which("graphify"):
        return "graphify"
    return "python -m graphify"


def _is_meaningful_symbol(node: dict[str, Any]) -> bool:
    src = str(node.get("source_file") or "").strip()
    label = str(node.get("label") or "").strip()
    if not src or not label:
        return False
    if node.get("_callable") or node.get("_callable_class"):
        return True
    if parse_line_number(node.get("source_location")) > 0:
        return True
    return False


def render_seed(
    graph_data: dict[str, Any],
    *,
    repo_name: str,
    revision: int,
    code_files: int,
    commit_sha: str = "",
    token_budget: int = 1400,
    hard_cap: int = 1500,
    cli_prefix: str | None = None,
) -> tuple[str, int]:
    """Render a deterministic compact structural map strictly bounded by hard_cap tokens."""
    nodes = graph_data.get("nodes") or []
    links = graph_data.get("links") or graph_data.get("edges") or []
    prefix = cli_prefix or graphify_cli_prefix()

    id_to_node: dict[str, dict[str, Any]] = {}
    degree: Counter[str] = Counter()
    comm_nodes: dict[int, list[dict[str, Any]]] = defaultdict(list)
    comm_names: dict[int, Counter[str]] = defaultdict(Counter)
    file_symbols: dict[str, list[tuple[int, str, int]]] = defaultdict(list)

    for node in nodes:
        nid = str(node.get("id") or "")
        if not nid:
            continue
        id_to_node[nid] = node
        cid = node.get("community")
        if isinstance(cid, int):
            comm_nodes[cid].append(node)
            cname = str(node.get("community_name") or "").strip()
            if cname and not cname.startswith("Community "):
                comm_names[cid][cname] += 1

    for link in links:
        src = str(link.get("source") or "")
        tgt = str(link.get("target") or "")
        if src:
            degree[src] += 1
        if tgt:
            degree[tgt] += 1

    for nid, node in id_to_node.items():
        if not _is_meaningful_symbol(node):
            continue
        src_file = str(node.get("source_file") or "").replace("\\", "/")
        label = str(node.get("label") or "")
        line = parse_line_number(node.get("source_location"))
        file_symbols[src_file].append((degree.get(nid, 0), label, line))

    commit_tag = f" | commit={commit_sha[:7]}" if commit_sha else ""
    header_lines = [
        f"[Auto-Graphify Map | repo={repo_name} | rev={revision} | files={code_files} nodes={len(nodes)} edges={len(links)}{commit_tag}]",
        f"Graph-First Policy: Consult this map and terse CLI before Read/Grep/Find. Only read_file targeted line ranges.",
        f"Commands: `{prefix} def NAME` | `{prefix} callers NAME` | `{prefix} callees NAME` | `{prefix} outline FILE` | `{prefix} importers FILE` | `{prefix} query \"Q\"`",
    ]

    # Top communities ranked by node count
    comm_lines: list[str] = []
    ranked_comms = sorted(comm_nodes.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    for cid, cnodes in ranked_comms[:12]:
        if comm_names[cid]:
            cname = comm_names[cid].most_common(1)[0][0]
        else:
            files_in_c = Counter(
                str(n.get("source_file") or "").replace("\\", "/")
                for n in cnodes
                if n.get("source_file")
            )
            cname = files_in_c.most_common(1)[0][0] if files_in_c else f"C{cid}"
        top_files = [
            f
            for f, _ in Counter(
                str(n.get("source_file") or "").replace("\\", "/")
                for n in cnodes
                if n.get("source_file")
            ).most_common(3)
        ]
        file_str = ", ".join(top_files) if top_files else "n/a"
        comm_lines.append(f"- C{cid} {cname} ({len(cnodes)}n): {file_str}")

    # Top god nodes (meaningful symbols ranked by degree)
    god_lines: list[str] = []
    ranked_gods = sorted(
        (
            (degree.get(nid, 0), str(n.get("label") or ""), str(n.get("source_file") or "").replace("\\", "/"), parse_line_number(n.get("source_location")))
            for nid, n in id_to_node.items()
            if _is_meaningful_symbol(n)
        ),
        key=lambda row: (-row[0], row[2], row[3], row[1]),
    )
    seen_gods: set[tuple[str, str, int]] = set()
    for deg, label, src_file, line in ranked_gods:
        key = (label, src_file, line)
        if key in seen_gods:
            continue
        seen_gods.add(key)
        loc = f"{src_file}:{line}" if line else src_file
        god_lines.append(f"- {label} ({loc}, deg={deg})")
        if len(god_lines) >= 16:
            break

    # Top file hotspots by symbol count
    hotspot_lines: list[str] = []
    ranked_files = sorted(file_symbols.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    for src_file, syms in ranked_files[:20]:
        top_syms = sorted(syms, key=lambda r: (-r[0], r[2], r[1]))[:5]
        sym_preview = ", ".join(f"{lbl}:{ln}" if ln else lbl for _, lbl, ln in top_syms)
        hotspot_lines.append(f"- {src_file} ({len(syms)}): {sym_preview}")

    target = min(token_budget, hard_cap)
    out_lines: list[str] = list(header_lines)

    def _try_append_section(title: str, items: list[str]) -> None:
        if not items:
            return
        cand_title = out_lines + ["", title]
        if estimate_tokens("\n".join(cand_title + [items[0]])) > target:
            return
        out_lines.append("")
        out_lines.append(title)
        for item in items:
            candidate = "\n".join(out_lines + [item])
            if estimate_tokens(candidate) > target:
                break
            out_lines.append(item)

    _try_append_section("Communities:", comm_lines)
    _try_append_section("God Nodes:", god_lines)
    _try_append_section("File Hotspots:", hotspot_lines)

    text = "\n".join(out_lines)
    tokens = estimate_tokens(text)
    while tokens > hard_cap and len(out_lines) > len(header_lines):
        out_lines.pop()
        text = "\n".join(out_lines)
        tokens = estimate_tokens(text)
    if tokens > hard_cap:
        max_chars = max(120, hard_cap * 3)
        text = text[:max_chars].rstrip()
        tokens = estimate_tokens(text)
    return text, tokens
