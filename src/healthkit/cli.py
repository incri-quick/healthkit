"""`healthkit review --base <ref>`: findings on the lines this branch changed.
`healthkit scan <folder>`: every line of a folder. `healthkit baseline`: remember today's.

Exit codes: 0 no known problems, 1 findings, 2 could not check (never reported as a
pass), 3 only a `.healthkit/` change that a person must approve (D-018).
Priority when several apply: 2, then 1, then 3.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

from healthkit import apicheck, baseline, checks, config, gitdiff, report, routes, scorecard
from healthkit.findings import Finding, ToolError, ToolSkipped
from healthkit.tools import codespell, copies, django, importlinter, opengrep, options, ruff

GATE_TOOLS = (ruff, opengrep, importlinter, django, copies, codespell, options)  # D-014
BASELINE = "remember today's findings in these folders, so only new ones show"
FORMAT = "text (default), json (AI, scripts), markdown (a PR comment), github (Actions)"
WORKING_TREE = "also check uncommitted work: staged, unstaged and new files (before a commit)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="healthkit")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="check the lines this branch changed")
    review.add_argument("--base", required=True, help="branch or commit to compare against")
    review.add_argument("--format", choices=report.FORMATS, default="text", help=FORMAT)
    review.add_argument("--working-tree", action="store_true", help=WORKING_TREE)
    for name, text in (("scan", "check every line of these folders"), ("baseline", BASELINE)):
        command = commands.add_parser(name, help=text)
        command.add_argument("folders", nargs="*", default=["."], help="default: the repo")
        command.add_argument("--format", choices=report.FORMATS, default="text", help=FORMAT)
    card = commands.add_parser("scorecard", help="facts per module, worst first")
    card.add_argument("folders", nargs="*", default=["."], help="default: the repo")
    card.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    apicheck.add_parser(commands)
    routes.add_parser(commands)
    args = parser.parse_args(argv)
    if args.command == "api":
        return apicheck.run(args)
    if args.command == "routes":
        return routes.run(args)
    if args.command == "scorecard":
        return _scorecard(Path.cwd(), args.folders, args.format)
    if args.command in {"scan", "baseline"}:
        return _scan(Path.cwd(), args.folders, write=args.command == "baseline", fmt=args.format)
    return _review(Path.cwd(), args.base, args.format, working_tree=args.working_tree)


@dataclass
class _Run:
    findings: set[Finding] = field(default_factory=set)
    ran: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: bool = False


def _review(cwd: Path, base: str, fmt: str = "text", *, working_tree: bool = False) -> int:
    try:
        root = gitdiff.repo_root(cwd)
        changed = gitdiff.changed_lines(root, base, working_tree=working_tree)
        uncommitted = gitdiff.uncommitted(root)
        referee_changes = gitdiff.files_touched_under(root, base, config.HOME.as_posix())
        settings = config.load(root)
        # Commands from the BASE branch only: a branch's new command must not run before a
        # person approves it (slice 008, D-018).
        approved = config.parse(gitdiff.file_at(root, base, config.CONFIG.as_posix()))
        known = baseline.load(root)
    except (gitdiff.GitError, config.ConfigError) as exc:
        print(f"healthkit: {exc}", file=sys.stderr)
        return 2
    python_files = sorted(path for path in changed if path.endswith((".py", ".pyi")))
    reviewed = [path for path in python_files if not settings.is_excluded(path)]
    dirty = [p for p in uncommitted if p.endswith((".py", ".pyi")) and not settings.is_excluded(p)]
    if not working_tree and (refusal := _uncommitted_refusal(reviewed, dirty)):
        print(f"healthkit: {refusal}", file=sys.stderr)
        return 2
    run = _run_tools(root, reviewed) if reviewed else _Run()
    project = checks.run(root, approved.checks, sorted(changed))

    on_changed_lines = [
        f
        for f in run.findings
        if f.touches(changed.get(f.path, set())) and not settings.is_excluded(f.path)
    ]
    not_allowed = sorted(
        (f for f in on_changed_lines if not settings.allows(f)),
        key=lambda f: (f.path, f.line, f.tool, f.rule),
    )
    suppressed = [f for f in not_allowed if f.suppressed]
    shown, remembered = _against_baseline(root, run, changed, settings, known)
    problems = [f for f in shown if not f.advisory]
    advisory = [f for f in shown if f.advisory]
    failed_checks = _merge_checks(project, run)
    new = problems + failed_checks
    # D-018: the referee changed, or a check was switched off inline. A person decides.
    approvals = [f"{path}" for path in referee_changes] + [
        f"{f.path}:{f.line} suppresses {f.tool} {f.rule}" for f in suppressed
    ]

    if not reviewed and not new:
        summary = "healthkit: nothing to review (no changed Python files)"
    elif new:
        summary = f"healthkit: {len(new)} finding(s) in {len(reviewed)} changed file(s) and checks"
    else:
        summary = f"healthkit: no known problems on changed lines in {len(reviewed)} file(s)"
    parts = [summary]
    parts += ["working tree (uncommitted changes included)"] if working_tree else []
    if reviewed or run.ran:
        parts.append(f"ran: {', '.join(run.ran) or 'nothing'}")
    parts += [f"skipped: {'; '.join(run.skipped)}"] if run.skipped else []
    excluded = len(python_files) - len(reviewed)
    parts += [f"excluded: {excluded} file(s)"] if excluded else []
    allowed = len(on_changed_lines) - len(not_allowed)
    parts += [f"allowed: {allowed}"] if allowed else []
    parts += [f"worth a look: {len(advisory)}"] if advisory else []
    parts += [f"baselined: {len(remembered)}"] if remembered else []
    parts += [f"needs human approval: {len(approvals)} item(s)"] if approvals else []
    if others := [p for p in dirty if p not in reviewed and not working_tree]:
        parts += [f"not reviewed (uncommitted): {len(others)} file(s): {', '.join(others)}"]
    code = 2 if run.failed else 1 if new else 3 if approvals else 0
    result = report.Report("review", code, parts, problems, advisory, failed_checks)
    result.tails, result.approvals = project.tails, approvals
    result.hidden, result.fix_reach = (
        _hidden(settings, on_changed_lines, remembered),
        _fix_reach(root, problems, changed),
    )
    return report.emit(result, fmt)


def _against_baseline(
    root: Path,
    run: _Run,
    changed: dict[str, set[int]],
    settings: config.Settings,
    known: baseline.Counter[baseline.Key],
) -> tuple[list[Finding], list[Finding]]:
    """The new and the remembered findings on the changed lines (slice 026).

    Matched against every finding in the reviewed files, the copies on unchanged lines
    first: measured, matching the changed lines alone let a third copy of a twice-
    remembered line take an old copy's slot ("baselined", exit 0).
    """
    pool = [
        f
        for f in run.findings
        if not f.suppressed and not settings.is_excluded(f.path) and not settings.allows(f)
    ]
    mine = {f for f in pool if f.touches(changed.get(f.path, set()))}
    pool.sort(key=lambda f: (f in mine, *_place(f)))
    new, remembered, _ = baseline.split(root, pool, known)
    # By changed lines, not by `mine`: a "one more copy" finding comes back with a note.
    return (
        sorted((f for f in new if f.touches(changed.get(f.path, set()))), key=_place),
        sorted((f for f in remembered if f in mine), key=_place),
    )


def _place(finding: Finding) -> tuple[str, int, str, str]:
    return finding.path, finding.line, finding.tool, finding.rule


def _fix_reach(root: Path, problems: list[Finding], changed: dict[str, set[int]]) -> int:
    """Lines the printed fix command would change off your lines (slice 029): ruff fixes
    whole files, so ruff's own preview of the files it names is counted, exactly."""
    named = sorted({f.path for f in problems if f.tool == "ruff" and f.rule in report.STYLE})
    return ruff.untouched_fixes(root, named, changed) if named else 0


def _hidden(
    settings: config.Settings, on_changed_lines: list[Finding], remembered: list[Finding]
) -> list[tuple[str, Finding, str]]:
    """What review hid on your lines, by name (slice 025): a teammate could not tell whether
    "allowed: 1" was theirs, and a baseline written after a change hid its own findings."""
    accepted = [(f, settings.allowed_by(f)) for f in on_changed_lines]
    hidden = [("allowed", f, a.reason) for f, a in accepted if a]
    return hidden + [("baselined", f, "") for f in remembered]


def _uncommitted_refusal(reviewed: list[str], dirty: list[str]) -> str | None:
    """Committed-only review must never pass silently over uncommitted work (slice 023).
    Measured: an uncommitted edit in a reviewed file moved a committed problem off the
    committed line numbers (missed, exit 0); with nothing committed it said "nothing to
    review", exit 0, while the work sat uncommitted."""
    if stale := [p for p in reviewed if p in dirty]:
        return (
            f"{len(stale)} changed file(s) also have uncommitted changes, so their "
            f"committed lines cannot be checked: {', '.join(stale)}. Commit or stash them, "
            f"or use --working-tree."
        )
    if dirty and not reviewed:
        return (
            f"nothing committed to review, but {len(dirty)} uncommitted Python file(s): "
            f"{', '.join(dirty)}. Use --working-tree to check them."
        )
    return None


def _scan(cwd: Path, folders: list[str], *, write: bool, fmt: str = "text") -> int:
    """Every line of the Python files in `folders`. Never runs project commands: there is
    no base branch to take them from (slice 012)."""
    try:
        root = gitdiff.repo_root(cwd)
        settings = config.load(root)
        known = baseline.load(root)
        files = _python_files(root, cwd, folders, settings)
    except (gitdiff.GitError, config.ConfigError) as exc:
        print(f"healthkit: {exc}", file=sys.stderr)
        return 2
    if not files:
        nothing = f"healthkit scan: 0 Python files in {', '.join(folders)}"
        return report.emit(report.Report("scan", 0, [nothing]), fmt)
    run = _run_tools(root, sorted(files))
    found = sorted(
        (f for f in run.findings if f.path in files and not settings.allows(f)),
        key=lambda f: (f.path, f.line, f.tool, f.rule),
    )
    suppressed = sum(f.suppressed for f in found)
    kept = [f for f in found if not f.suppressed]
    if write:
        if run.failed:  # an incomplete run must not become "how things are"
            print("healthkit baseline: not written, a tool could not run", file=sys.stderr)
            return 2
        baseline.save(root, kept, files)
        print(f"healthkit: baseline written: {len(kept)} finding(s) in {len(files)} file(s)")
        return 0
    shown, remembered, gone = baseline.split(root, kept, known, files)
    new = [f for f in shown if not f.advisory]
    advisory = [f for f in shown if f.advisory]
    verdict = f"{len(new)} finding(s)" if new else "no known problems"
    parts = [f"healthkit scan: {verdict} in {len(files)} file(s)", f"ran: {', '.join(run.ran)}"]
    parts += [f"skipped: {'; '.join(run.skipped)}"] if run.skipped else []
    if settings.checks:  # named, and only when the project has some (slice 025)
        names = ", ".join(check.name for check in settings.checks)
        parts += [f"project checks are not run by scan: {names} (run healthkit review)"]
    parts += [f"worth a look: {len(advisory)}"] if advisory else []
    parts += [f"suppressed: {suppressed}"] if suppressed else []
    parts += [f"baselined: {len(remembered)}"] if remembered else []
    parts += [f"fixed since the baseline: {gone}"] if gone else []
    code = 2 if run.failed else (1 if new else 0)
    result = report.Report("scan", code, parts, new, advisory, fix_targets=folders)
    return report.emit(result, fmt)


def _scorecard(cwd: Path, folders: list[str], fmt: str) -> int:
    """One row of facts per module (slice 018). A tool that cannot run means no card: a
    partial card would look whole."""
    try:
        root = gitdiff.repo_root(cwd)
        settings = config.load(root)
        files = scorecard.app_files(_python_files(root, cwd, folders, settings))
    except (gitdiff.GitError, config.ConfigError) as exc:
        print(f"healthkit: {exc}", file=sys.stderr)
        return 2
    if not files:
        print(f"healthkit scorecard: 0 Python files in {', '.join(folders)}")
        return 0
    run = _run_tools(root, sorted(files))
    found = [f for f in run.findings if f.path in files and not settings.allows(f)]
    targets = [(cwd / f).resolve().relative_to(root.resolve()).as_posix() for f in folders]
    try:
        card = scorecard.build(root, targets, files, found)
    except ToolError as exc:
        print(f"healthkit: pyscn: {exc}", file=sys.stderr)
        return 2
    if run.failed:
        return 2
    scorecard.emit(card, fmt)
    return 0


def _python_files(root: Path, cwd: Path, folders: list[str], settings: config.Settings) -> set[str]:
    tracked = [p for p in gitdiff.project_files(root) if p.endswith((".py", ".pyi"))]
    files: set[str] = set()
    for folder in folders:
        target = (cwd / folder).resolve()
        if not target.exists():
            msg = f"no such folder: {folder}"
            raise config.ConfigError(msg)
        prefix = target.relative_to(root.resolve()).as_posix().strip(".")
        files |= {
            p
            for p in tracked
            if (not prefix or p == prefix or p.startswith(prefix.rstrip("/") + "/"))
            and not settings.is_excluded(p)
        }
    return files


def _merge_checks(project: checks.CheckRun, run: _Run) -> list[Finding]:
    """Fold the project checks into the run; return the failed ones (whole-project, not
    tied to a changed line). Errors go to stderr in every format."""
    run.ran += project.ran
    run.skipped += project.skipped
    for error in project.errors:
        print(f"healthkit: {error}", file=sys.stderr)
    run.failed = run.failed or bool(project.errors)
    return project.findings


def _run_tools(root: Path, files: list[str]) -> _Run:
    run = _Run()
    # One try per tool on purpose: a failing tool must not hide the others' findings.
    for tool in GATE_TOOLS:
        try:
            # A set: tools can emit the same finding twice (ruff PLC2701, one per name).
            run.findings |= set(tool.run(root, files))
            run.ran.append(tool.NAME)
            run.skipped += tool.notes(root) if hasattr(tool, "notes") else []
        except ToolSkipped as exc:
            run.skipped.append(f"{tool.NAME} ({exc})")
        except ToolError as exc:
            print(f"healthkit: {tool.NAME}: {exc}", file=sys.stderr)
            run.failed = True
    return run


if __name__ == "__main__":
    sys.exit(main())
