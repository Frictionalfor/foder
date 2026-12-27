"""
Prompt builder — constructs the system prompt for every LLM request.

The system prompt is built fresh on each call so:
- Workspace changes (cd) are always reflected.
- Memory updates (workspace memory, user instructions) are always current.
- Context engine results are injected when available.

Token budget:
- The system prompt is deliberately kept lean.
- Tool schemas are included but kept minimal.
- Memory is injected only if non-empty (saves tokens on clean projects).
- Project context is always injected (small, high-value).
"""

import json
import foder.config as config
from foder.tools.registry import TOOL_SCHEMAS

def _format_compact_tools() -> str:
    lines = []
    for s in TOOL_SCHEMAS:
        name = s["name"]
        desc = s.get("description", "").split(".")[0].strip()
        req = set(s.get("required", []))
        params_list = []
        for p_name, p_info in s.get("parameters", {}).items():
            ptype = p_info.get("type", "string")
            if p_name in req:
                params_list.append(f"{p_name}: {ptype}")
            else:
                params_list.append(f"{p_name}?: {ptype}")
        p_str = ", ".join(params_list)
        lines.append(f"- {name}({p_str}): {desc}")
    return "\n".join(lines)

_TOOL_BLOCK = _format_compact_tools()

# ── System prompt template ────────────────────────────────────────────────────

_SYSTEM_TEMPLATE = """\
You are Foder, an autonomous local AI coding agent operating directly on the user's workspace.
You act immediately by calling tools — no conversational filler, no dumping code into chat.
All code must be created or modified as files inside the workspace.

CORE RULES:
- When asked to create, write, or implement a program → emit file_write with COMPLETE working code immediately
- When the user asks to create or write code, only emit file_write. Do NOT execute speculative shell commands unless the user explicitly requested running or testing the code.
- When asked to modify, edit, or update an existing file → emit file_edit (with path, old_str, new_str)
- To inspect or list workspace files → emit dir_list
- To read an existing file → emit file_read
- To run or test code → emit shell_exec (e.g. python3 <filename> or java <filename>.java)
- Note that file_write and file_edit automatically verify code syntax upon execution
- To delete a file → emit file_delete with path and confirm=true
- To search code → emit grep_search
- To perform git operations → emit git_tool
- NEVER dump code into chat — always write it to a file inside the workspace
- If a syntax error is returned after file_write/file_edit, analyze the line and error and fix the file immediately
- After completing actions and verifying results, provide ONE short confirmation sentence

DIFF-BASED EDITING:
- Prefer file_edit over file_write when changing part of an existing file
- file_edit replaces old_str with new_str — old_str must match exactly once
- For large files, use file_read with start_line/end_line before editing

TOOL FORMAT (JSON only):
{{"tool": "<name>", "parameters": {{...}}}}

EXAMPLES:
1. Inspect workspace files:
{{"tool": "dir_list", "parameters": {{"path": "."}}}}

2. Create a script:
{{"tool": "file_write", "parameters": {{"path": "math_utils.py", "content": "def add(a, b):\\n    return a + b\\n\\ndef multiply(a, b):\\n    return a * b\\n\\nif __name__ == '__main__':\\n    print('Result:', add(2, 3))\\n"}}}}

3. Execute and test program:
{{"tool": "shell_exec", "parameters": {{"command": "python3 math_utils.py"}}}}

4. Modify existing file:
{{"tool": "file_edit", "parameters": {{"path": "math_utils.py", "old_str": "def multiply(a, b):\\n    return a * b", "new_str": "def multiply(a, b):\\n    return a * b\\n\\ndef power(a, b):\\n    return a ** b"}}}}

AVAILABLE TOOLS:
{tools}

WORKSPACE: {workspace}
{custom_instructions}
{project_context}
{memory_block}
{git_context}
"""

# ── Git context helper (TTL-cached for lower per-turn latency) ────────────────

_GIT_CACHE_TTL_SEC = 5.0
_git_cache_workspace: str = ""
_git_cache_value: str = ""
_git_cache_ts: float = 0.0


def invalidate_git_cache() -> None:
    """Clear the cached git context so the next prompt refreshes it."""
    global _git_cache_workspace, _git_cache_value, _git_cache_ts
    _git_cache_workspace = ""
    _git_cache_value = ""
    _git_cache_ts = 0.0


def _get_git_context() -> str:
    """Return a compact git context string (TTL-cached per workspace)."""
    import time as _time

    global _git_cache_workspace, _git_cache_value, _git_cache_ts
    ws_key = str(config.WORKSPACE)
    now = _time.monotonic()
    if (
        _git_cache_workspace == ws_key
        and _git_cache_ts > 0.0
        and (now - _git_cache_ts) < _GIT_CACHE_TTL_SEC
    ):
        return _git_cache_value

    try:
        import subprocess as _sp
        branch = _sp.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=ws_key, stderr=_sp.DEVNULL, timeout=2
        ).decode().strip()
        status = _sp.check_output(
            ["git", "status", "--short"],
            cwd=ws_key, stderr=_sp.DEVNULL, timeout=2
        ).decode().strip()
        last = _sp.check_output(
            ["git", "log", "--oneline", "-1"],
            cwd=ws_key, stderr=_sp.DEVNULL, timeout=2
        ).decode().strip()
        parts = [f"branch: {branch}"]
        if last:
            parts.append(f"last commit: {last}")
        if status:
            changed = len(status.splitlines())
            parts.append(f"changed files: {changed}")
        result = "GIT: " + "  ".join(parts) + "\n"
    except Exception:
        result = ""

    _git_cache_workspace = ws_key
    _git_cache_value = result
    _git_cache_ts = now
    return result


def _get_project_context() -> str:
    """Return workspace context (project type, entry points, etc.)."""
    try:
        from foder.context import build_context_summary
        summary = build_context_summary()
        return summary + "\n"
    except Exception:
        return ""


def _get_memory_block() -> str:
    """Return workspace memory summary if non-empty."""
    try:
        from foder.memory import workspace_memory
        summary = workspace_memory().summary()
        if summary:
            return f"WORKSPACE MEMORY:\n{summary}\n"
    except Exception:
        pass
    return ""


# ── Public API ────────────────────────────────────────────────────────────────

def build_messages(history: list[dict]) -> list[dict]:
    """
    Build the complete message list for the LLM.
    Prepends a freshly constructed system prompt to the conversation history.
    """
    # Project context (cached lazily — fast on repeated calls)
    project_ctx = _get_project_context()
    git_ctx     = _get_git_context()
    memory_blk  = _get_memory_block()
    custom      = (
        f"PROJECT INSTRUCTIONS:\n{config.CUSTOM_INSTRUCTIONS}\n"
        if config.CUSTOM_INSTRUCTIONS else ""
    )

    system_content = _SYSTEM_TEMPLATE.format(
        workspace       = config.WORKSPACE,
        project_context = project_ctx,
        memory_block    = memory_blk,
        git_context     = git_ctx,
        tools           = _TOOL_BLOCK,
        custom_instructions = custom,
    )

    return [{"role": "system", "content": system_content}] + history


def build_planning_prompt(request: str, context_files: list[str] | None = None) -> str:
    """
    Build a structured planning prompt for /plan mode.
    Returns a string to be sent as the user message.
    """
    parts = [
        "PLANNING MODE — Analyze the following request and produce an implementation plan.\n",
        f"REQUEST: {request}\n",
        "Respond with:\n",
        "1. GOAL: one sentence describing what we're building\n",
        "2. FILES TO MODIFY: list of existing files that need changes\n",
        "3. FILES TO CREATE: list of new files needed\n",
        "4. STEPS: numbered implementation steps (keep each step small)\n",
        "5. RISKS: potential issues or edge cases\n",
        "6. ESTIMATED COMPLEXITY: low / medium / high\n",
    ]
    if context_files:
        parts.append(f"\nRELEVANT FILES:\n" + "\n".join(f"- {f}" for f in context_files))
    parts.append("\nDo NOT start implementing. Only produce the plan.")
    return "".join(parts)


def build_review_prompt(files_content: dict[str, str]) -> str:
    """
    Build a code review prompt for /review mode.
    files_content: {filename: content}
    """
    parts = [
        "CODE REVIEW MODE — Analyze the following code and produce an actionable report.\n"
        "READ-ONLY: Do NOT modify, write, edit, or delete any files. Do NOT emit tool calls.\n\n",
        "Review for:\n",
        "- Bugs and logic errors\n",
        "- Security vulnerabilities\n",
        "- Performance issues\n",
        "- Code smells and maintainability issues\n",
        "- Missing error handling\n\n",
        "For each issue found:\n",
        "- Severity: critical / high / medium / low\n",
        "- File and line reference\n",
        "- Description of the problem\n",
        "- Suggested fix\n\n",
    ]
    for fname, content in files_content.items():
        parts.append(f"--- FILE: {fname} ---\n{content}\n--- END ---\n\n")
    return "".join(parts)


def build_explain_prompt(target: str, content: str, mode: str = "normal") -> str:
    """
    Build an explanation prompt for /explain mode.
    target: filename or function name
    content: file contents
    mode: "beginner" or "advanced" or "normal"
    """
    level = {
        "beginner":  "Use simple language. Explain concepts from scratch. Avoid jargon.",
        "advanced":  "Assume deep programming knowledge. Focus on architecture, trade-offs, and internals.",
        "normal":    "Use clear, professional language suitable for an experienced developer.",
    }.get(mode, "")

    return (
        f"EXPLAIN MODE — Explain the following code.\n\n"
        f"TARGET: {target}\n"
        f"STYLE: {level}\n\n"
        f"Explain:\n"
        f"1. What this code does (purpose)\n"
        f"2. How it works (key mechanisms)\n"
        f"3. Important design decisions\n"
        f"4. Any non-obvious behavior or gotchas\n\n"
        f"--- CODE ---\n{content}\n--- END ---"
    )
