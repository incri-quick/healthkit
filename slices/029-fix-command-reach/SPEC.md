# Slice 029: the fix command says how far it reaches

Status: **approved** (2026-12-04, "can you solve it"). An urgent fix ahead of phase 2,
which moves to slices 030 and 031.

## Why (`FEEDBACK.md` 2g, QuickRPA, a bug in slice 024)

"The `Fix:` line after style findings (`uvx ruff check --fix --select I001,F401 <file>`)
fixes **every** import block in the file, not the flagged ones. On the workflow engine it
produced a 154-line diff in code nobody touched (and 14 lines in the bot generator).
Reverted by hand."

## Measured first (healthkit 3380f08, a throwaway repo, 2026-12-04)

- The base has `import json` and `import os` unused on lines 1-2; the branch adds an
  unused `import sys` inside a new function (line 10).
- `review` reports one finding, `engine.py:10: [ruff F401]`, and prints
  `Fix: uvx ruff@0.17.2 check --isolated --fix --select I001,F401 engine.py`.
- `ruff check ... --diff` on that command shows it would also delete `import json` and
  `import os`: lines the branch never touched.
- ruff cannot fix a range of lines: the command works on whole files. `scan` names the
  folders it scanned, so there the whole-file reach is what was asked for.

## Design

1. In `review`, count the style findings (ruff I001, F401) the command would also change:
   in the files it names, on lines the branch did not change. Findings suppressed with
   `# noqa` are not counted (ruff's fix leaves them alone). Allowed and baselined ones are
   counted, because the command rewrites them all the same.
2. When that count is not zero, the same line says so:
   `... Fix: <command> engine.py (careful: it fixes whole files, so it also changes 2
   import problem(s) on lines you did not change; preview with --diff first)`.
3. When the count is zero, the line is unchanged. `scan` is unchanged.
4. README: the warning, and the preview.

## Changed while building (the fresh agent's log, 2026-12-04)

Design point 1 counted *findings*. The fresh agent compared that count with ruff's own
`--diff` and refuted it three ways:
- **A:** an old unsorted-block finding whose fix only removes the branch's own line was
  counted;
- **B:** a blank line inside an old block counted the block finding on top of its two
  unused imports (3, where the diff changes 2 lines);
- **C:** unused imports in an `__init__.py`, which ruff's fix keeps, raised a false alarm.

So design points 1-2 now count **lines**: healthkit runs the same command with `--diff`
and counts the lines it would change that the branch did not (measured: the diff names
them exactly, and changes nothing in an `__init__.py`). The warning says
`... also changes N line(s) you did not change ...`.

The agent also found an older miss in the same place, now fixed here too: ruff puts the
unsorted-block finding (I001) on the block's first line, so a branch that unsorted a
block below that line was never told. ruff reports where the block ends, so the finding
now covers the whole block, as C901 covers its function (slice 013).

## Failure modes, each with a test

- old style findings on untouched lines in the same file: counted and said;
- only your own: no warning;
- an old one suppressed with `# noqa`: not counted;
- an old one remembered by the baseline: counted;
- an old one in another changed file that the command does not name: not counted;
- `scan`: no warning.

## Acceptance

Tests failing first; mutants; full suite; the repro above re-run; line count (budget asked
again, D-028); a fresh-agent check with its log read.
