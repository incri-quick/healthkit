"""ruff adapter. Rules are listed explicitly: ruff's defaults change between versions (L-002).

The project's own ruff settings are ignored (`--isolated`): they could switch the gate off
(slice 005). Suppressions are found by running twice, honouring `# noqa` and ignoring it;
what only the second run reports was suppressed. ruff's own noqa rules decide.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import re
import subprocess
from pathlib import Path

from healthkit import config
from healthkit.findings import Finding, ToolError

NAME = "ruff"
COMMAND = ["uvx", "ruff@0.17.2"]
# The gate set from slice 001 (RESULTS.md, ruff verdict).
GATE_RULES = "F821,F401,F811,I001,RUF052,N806,N814,PLC2701,BLE001"
# For every project, advisory (slice 013, D-023): a quality signal, its threshold a judgement.
ADVISORY = {"C901"}
# A name inside a quoted type (`Mapped["Student"]`) is a hint, not a problem (slice 024):
# all 17 in the school project were SQLAlchemy forward references, resolved at runtime.
QUOTED = " (inside a quoted type: often a forward reference resolved at runtime)"
_BATCH = 200  # keep each command line short (Windows limit)
_HUNK = re.compile(r"^@@ -(?P<start>\d+)")  # a diff hunk; its first number is the old line


def run(root: Path, files: list[str]) -> list[Finding]:
    # Plus the checks the project chose in its own config (slice 013).
    rules = ",".join([GATE_RULES, *ADVISORY, *config.load(root).ruff_extra])
    findings: list[Finding] = []
    for start in range(0, len(files), _BATCH):
        batch = files[start : start + _BATCH]
        honoured = set(_check(root, batch, rules))
        everything = _check(root, batch, rules, "--ignore-noqa")
        findings += honoured
        findings += [
            dataclasses.replace(f, suppressed=True) for f in everything if f not in honoured
        ]
    return findings


def _check(root: Path, files: list[str], rules: str, *extra: str) -> list[Finding]:
    args = [
        *COMMAND,
        "check",
        "--isolated",
        "--no-cache",
        "--preview",
        "--select",
        rules,
        "--output-format",
        "json",
        "--exit-zero",
        *extra,
        *files,
    ]
    try:
        result = subprocess.run(args, cwd=root, capture_output=True, check=False)  # noqa: S603
    except FileNotFoundError as exc:
        msg = f"could not run ruff: {COMMAND[0]} not found"
        raise ToolError(msg) from exc
    if result.returncode != 0:
        msg = f"ruff failed (exit {result.returncode}): {result.stderr.decode('utf-8', 'replace')}"
        raise ToolError(msg.strip())
    try:
        raw = json.loads(result.stdout)
    except ValueError as exc:
        msg = "ruff gave unreadable output (not JSON)"
        raise ToolError(msg) from exc
    return [_to_finding(root, item) for item in raw]


def _to_finding(root: Path, item: dict) -> Finding:
    path = Path(item["filename"]).resolve().relative_to(root.resolve()).as_posix()
    line, column = item["location"]["row"], item["location"]["column"]
    quoted = item["code"] == "F821" and in_quotes(root / path, line, column)
    return Finding(
        tool="ruff",
        rule=item["code"] or "syntax",
        path=path,
        line=line,
        message=item["message"] + (QUOTED if quoted else ""),
        advisory=quoted or item["code"] in ADVISORY,
        end_line=_end_line(root / path, item),
    )


def _end_line(file: Path, item: dict) -> int:
    """A finding about a whole thing covers the whole thing, so an edit anywhere inside it
    shows it: a function (C901, slice 013), an import block (I001, slice 029: a branch that
    unsorted a block below its first line was never told; ruff gives the block's end)."""
    if item["code"] in ADVISORY:
        return _function_end(file, item["location"]["row"])
    return item["end_location"]["row"] if item["code"] == "I001" else 0


def untouched_fixes(root: Path, files: list[str], changed: dict[str, set[int]]) -> int:
    """How many lines the style fix command would change that the branch did not (slice
    029). Measured: ruff fixes whole files, and its own `--diff` names exactly the lines it
    would change (none in an `__init__.py`, whose unused imports it keeps). Counting
    findings instead was wrong three ways (a fresh agent's log, 2026-12-04)."""
    args = [*COMMAND, "check", "--isolated", "--no-cache", "--select", "I001,F401"]
    try:
        result = subprocess.run(  # noqa: S603 - argument list, no shell
            [*args, "--fix", "--diff", *files], cwd=root, capture_output=True, check=False
        )
    except FileNotFoundError:
        return 0  # a hint only: the review itself already ran ruff
    if result.returncode not in (0, 1):
        return 0
    count, path, line = 0, "", 0
    for text in result.stdout.decode("utf-8", "replace").splitlines():
        if text.startswith("--- "):  # the file, as named on the command line
            path = text[4:].strip().replace("\\", "/")
        elif text.startswith("+++ "):
            continue
        elif hunk := _HUNK.match(text):
            line = int(hunk["start"])
        elif text.startswith("-"):  # a line of the file as it is now, changed by the fix
            count += line not in changed.get(path, set())
            line += 1
        elif text.startswith(" "):
            line += 1
    return count


def in_quotes(file: Path, line: int, column: int) -> bool:
    """Is (line, column) inside a string literal? Measured: ruff puts F821 on the name,
    inside the quotes. The parser, not a text search: in an f-string, `{Missing}` is code
    (it crashes at runtime) while the text around it is a string (Python 3.12 parser)."""
    try:
        source = file.read_bytes()
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError):
        return False  # cannot tell: the finding stays a problem
    # ruff counts characters from 1; ast counts UTF-8 bytes from 0 (`ééé` is 6 bytes).
    text = source.decode("utf-8", "replace").splitlines()
    before = text[line - 1][: column - 1] if line <= len(text) else ""
    where = (line, len(before.encode("utf-8")))
    return any(
        (node.lineno, node.col_offset) <= where < (node.end_lineno or 0, node.end_col_offset or 0)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )


def _function_end(file: Path, line: int) -> int:
    try:
        tree = ast.parse(file.read_bytes())
    except (OSError, SyntaxError, ValueError):
        return 0
    ends = [
        node.end_lineno or line
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno == line
    ]
    return max(ends, default=0)
