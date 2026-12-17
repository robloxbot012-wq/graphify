from __future__ import annotations

import json
import os
from typing import Any

from graphify.auto.models import AutoConfig, EventKind, HookDecision, HostKind, NormalizedHookEvent

_EDIT_TOOL_NAMES = {
    "write_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "write",
    "strreplace",
    "edit",
    "editnotebook",
}

_LOCAL_EXECUTE_EDIT_MODES = {"write_file", "edit_file", "apply_patch"}


def _safe_json_loads(raw_stdin: str) -> dict[str, Any]:
    if not raw_stdin or not raw_stdin.strip():
        return {}
    try:
        parsed = json.loads(raw_stdin)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, json.JSONDecodeError):
        return {}


def _extract_paths_from_tool_args(tool_name: str, args: dict[str, Any], base_dir: str | None) -> tuple[str, ...]:
    paths: list[str] = []
    tool_low = tool_name.strip().lower()

    if "local_execute" in tool_low:
        mode = str(args.get("mode") or "").strip().lower()
        if mode not in _LOCAL_EXECUTE_EDIT_MODES:
            return ()
        if isinstance(args.get("path"), str) and args["path"].strip():
            paths.append(args["path"].strip())
        if isinstance(args.get("files"), list):
            paths.extend(str(x).strip() for x in args["files"] if isinstance(x, str) and x.strip())
        if isinstance(args.get("edits"), list):
            for ed in args["edits"]:
                if isinstance(ed, dict):
                    p = ed.get("path") or ed.get("file")
                    if isinstance(p, str) and p.strip():
                        paths.append(p.strip())
    else:
        for key in ("Path", "TargetFile", "AbsolutePath", "path", "file_path", "target_file"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                paths.append(val.strip())
        if isinstance(args.get("paths"), list):
            paths.extend(str(x).strip() for x in args["paths"] if isinstance(x, str) and x.strip())

    out: list[str] = []
    seen: set[str] = set()
    for p in paths:
        full = p if os.path.isabs(p) or not base_dir else os.path.join(base_dir, p)
        if full not in seen:
            seen.add(full)
            out.append(full)
    return tuple(out)


def _first_nonempty(values: list[Any]) -> str | None:
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def parse_antigravity_input(raw_stdin: str, raw_event: str) -> NormalizedHookEvent:
    payload = _safe_json_loads(raw_stdin)
    ws_list = payload.get("workspacePaths")
    first_ws = _first_nonempty(ws_list) if isinstance(ws_list, list) else None
    cwd = _first_nonempty([payload.get("cwd")])
    conv_id = _first_nonempty([payload.get("conversationId")]) or "default"
    inv_num = int(payload.get("invocationNum") or 0)
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or "")
    tool_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    tool_error = str(payload.get("error") or "")
    raw_prompt = str(payload.get("lastUserInput") or "")

    ev_norm = raw_event.strip().lower()
    kind: EventKind = "noop"
    edited: tuple[str, ...] = ()
    if ev_norm in ("sessionstart", "session_start"):
        kind = "session_start"
    elif ev_norm in ("preinvocation", "turn_start"):
        kind = "turn_start"
    elif ev_norm in ("pretooluse", "tool_guard"):
        kind = "tool_guard"
    elif ev_norm in ("posttooluse", "file_edit"):
        tlow = tool_name.strip().lower()
        if tlow in _EDIT_TOOL_NAMES or "local_execute" in tlow:
            kind = "file_edit"
            edited = _extract_paths_from_tool_args(tool_name, tool_args, cwd or first_ws)
        else:
            kind = "tool_observe"

    return NormalizedHookEvent(
        host="antigravity",
        kind=kind,
        raw_event=raw_event,
        conversation_id=conv_id,
        workspace_root=first_ws or cwd,
        cwd=cwd or first_ws,
        invocation_num=inv_num,
        tool_name=tool_name,
        tool_args=tool_args,
        edited_paths=edited,
        tool_error=tool_error,
        raw_prompt=raw_prompt,
    )


def encode_antigravity_output(
    event: NormalizedHookEvent,
    decision: HookDecision,
) -> dict[str, Any]:
    if event.kind == "tool_guard":
        if decision.kind == "deny" and decision.reason:
            return {"decision": "deny", "reason": decision.reason}
        return {"decision": "allow"}

    if event.kind in ("session_start", "turn_start"):
        if decision.kind in ("inject_seed", "inject_delta") and decision.text:
            return {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": decision.text,
                        }
                    }
                ]
            }
        return {}

    return {}


def parse_cursor_input(raw_stdin: str, raw_event: str) -> NormalizedHookEvent:
    payload = _safe_json_loads(raw_stdin)
    ws_list = payload.get("workspace_roots")
    first_ws = _first_nonempty(ws_list) if isinstance(ws_list, list) else None
    cwd = _first_nonempty([payload.get("cwd")])
    conv_id = _first_nonempty([
        payload.get("conversation_id"),
        payload.get("session_id"),
        payload.get("conversationId"),
    ]) or "default"
    tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
    tool_args_raw = payload.get("tool_input") or payload.get("input") or {}
    tool_args = tool_args_raw if isinstance(tool_args_raw, dict) else {}
    tool_error = str(payload.get("error") or "")
    raw_prompt = str(payload.get("prompt") or "")

    ev_norm = raw_event.strip().lower()
    kind: EventKind = "noop"
    edited: tuple[str, ...] = ()
    if ev_norm in ("sessionstart", "session_start"):
        kind = "session_start"
    elif ev_norm in ("beforesubmitprompt", "turn_start"):
        kind = "turn_start"
    elif ev_norm in ("pretooluse", "tool_guard"):
        kind = "tool_guard"
    elif ev_norm in ("afterfileedit", "file_edit"):
        kind = "file_edit"
        merged_args = dict(tool_args)
        for k in ("file_path", "path", "target_file"):
            if k in payload and k not in merged_args:
                merged_args[k] = payload[k]
        edited = _extract_paths_from_tool_args(tool_name or "edit", merged_args, cwd or first_ws)
    elif ev_norm == "posttooluse":
        tlow = tool_name.strip().lower()
        if tlow in _EDIT_TOOL_NAMES or "local_execute" in tlow:
            kind = "file_edit"
            edited = _extract_paths_from_tool_args(tool_name, tool_args, cwd or first_ws)
        else:
            kind = "tool_observe"

    return NormalizedHookEvent(
        host="cursor",
        kind=kind,
        raw_event=raw_event,
        conversation_id=conv_id,
        workspace_root=first_ws or cwd,
        cwd=cwd or first_ws,
        invocation_num=0,
        tool_name=tool_name,
        tool_args=tool_args,
        edited_paths=edited,
        tool_error=tool_error,
        raw_prompt=raw_prompt,
    )


def encode_cursor_output(
    event: NormalizedHookEvent,
    decision: HookDecision,
    config: AutoConfig,
) -> dict[str, Any]:
    if event.kind == "tool_guard":
        if decision.kind == "deny" and decision.reason:
            return {
                "permission": "deny",
                "agent_message": decision.reason,
                "user_message": decision.reason,
            }
        return {"permission": "allow"}

    if event.kind == "session_start":
        if decision.kind == "inject_seed" and decision.text:
            return {"additional_context": decision.text}
        return {}

    if event.kind == "turn_start":
        if (
            config.cursor_prompt_context_injection
            and decision.kind in ("inject_seed", "inject_delta")
            and decision.text
        ):
            return {"continue": True, "additional_context": decision.text}
        return {"continue": True}

    return {}


def parse_input(host: HostKind, raw_stdin: str, raw_event: str) -> NormalizedHookEvent:
    if host == "cursor":
        return parse_cursor_input(raw_stdin, raw_event)
    return parse_antigravity_input(raw_stdin, raw_event)


def encode_output(
    host: HostKind,
    event: NormalizedHookEvent,
    decision: HookDecision,
    config: AutoConfig,
) -> dict[str, Any]:
    if host == "cursor":
        return encode_cursor_output(event, decision, config)
    return encode_antigravity_output(event, decision)


def fail_open_payload(host: HostKind, raw_event: str) -> dict[str, Any]:
    ev_norm = raw_event.strip().lower()
    if ev_norm in ("pretooluse", "tool_guard"):
        return {"permission": "allow"} if host == "cursor" else {"decision": "allow"}
    if host == "cursor" and ev_norm in ("beforesubmitprompt", "turn_start"):
        return {"continue": True}
    return {}
