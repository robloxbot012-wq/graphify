# Auto-Graphify (Always-On Token Optimization)

Every code repository keeps one shared, auto-updating knowledge graph at `graphify-out/graph.json` across all conversations (AST-only, zero LLM cost).

Mandatory graph-first workflow for this agent and every subagent:

1. Use the injected `[Auto-Graphify Map]` and `[Auto-Graphify Delta]` first. If this conversation has not received the map yet, run `{CLI_PREFIX} auto seed`.
2. Before broad `read_file` or `grep_search` loops, run a terse `file:line` lookup:
   - `{CLI_PREFIX} def NAME` / `{CLI_PREFIX} callers NAME` / `{CLI_PREFIX} callees NAME`
   - `{CLI_PREFIX} outline FILE` / `{CLI_PREFIX} importers FILE` / `{CLI_PREFIX} tests NAME` / `{CLI_PREFIX} chain FROM TO`
   - `{CLI_PREFIX} query "QUESTION"` / `{CLI_PREFIX} path "A" "B"` / `{CLI_PREFIX} section "HEADING"`
   - Or `local_analyze(mode="investigate")` when `local-aide` is available.
3. Call `read_file` with targeted `StartLine` and `EndLine` ranges returned by Graphify. Do not read multiple full source files to explore a graphed repo.
4. Code edits automatically refresh `graphify-out/` in the background. Do not run full `/graphify` rebuilds unless you explicitly need LLM semantic extraction on docs, PDFs, or images.
