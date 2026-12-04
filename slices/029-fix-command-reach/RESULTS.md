# Slice 029 results: the fix command says how far it reaches

An urgent fix of a slice 024 bug, ahead of phase 2 (which moves to slices 030 and 031).

## What changed

- **`review` counts exactly the lines the printed fix command would change that the
  branch did not**, using ruff's own preview (`--fix --diff`) of the files it names. When
  there are some, the same line says so:
  `Fix: uvx ruff@0.17.2 check --isolated --fix --select I001,F401 engine.py (careful: it
  fixes whole files, so it also changes 2 line(s) you did not change; preview with --diff
  first)`.
- Because the count comes from ruff's diff, it is right where a count of findings went
  wrong:
  - a block whose only fix is on your line: nothing said;
  - an old block with an unsorted-block finding plus two unused imports: 2 lines, not 3;
  - an `__init__.py`, whose unused imports ruff keeps: nothing said;
  - `# noqa` lines: left alone by ruff, so never counted;
  - allowed and baselined lines: counted, because they are rewritten all the same.
- No warning when only your own lines change. `scan` is unchanged: it names the folders
  scanned, so the whole-folder reach is what was asked for.
- **An older miss, fixed in the same place:** the unsorted-import-block finding (ruff
  I001) now covers the whole block, not just its first line. A branch that unsorted a block
  below its first line used to get "no known problems".
- Code: `ruff.untouched_fixes()`, `ruff._end_line()`, `cli._fix_reach()`,
  `report.Report.fix_reach`. README: the warning and `--diff`.

## Measured first

On healthkit 3380f08, in a throwaway repo:
- the base had unused `import json` and `import os` (lines 1-2); the branch added an
  unused `import sys` (line 10);
- `review` reported one finding and printed the fix command with no warning;
- `ruff ... --diff` showed the command would also delete lines 1-2;
- QuickRPA's report (`FEEDBACK.md` 2g) had the same on the workflow engine: a 154-line
  diff.

Later, for the redesign:
- ruff's `--diff` is a unified diff naming each changed line of the file as it is now,
  and nothing for an `__init__.py`'s unused imports;
- I001's `end_location` is the block's last line.

**After this slice**, the repro prints the `careful ... 2 line(s)` warning.

## The first design was wrong, and the fresh agent proved it

The first version counted findings. Told to log every command and compare each count with
`--diff`, the fresh agent found three counter-examples (A, B, C above) and the older I001
miss. Its log was read before anything was believed; the redesign counts lines from the
diff, and each counter-example is now a test.

One of my own new tests was also wrong: with two blank lines after an import block,
ruff's fix also drops one, an untouched line, and the count of 1 was right. The test was
corrected, not the code.

## Tests

`tests/test_fix_reach.py`, 11 tests:
- the original 7 (wording updated to "line(s)");
- the agent's counter-examples A, B, C;
- the I001 block span.

Before the code: 3 of the first 7 failed (3 passed, being the "no warning" cases), and
each new test was written against the behaviour the agent logged.

## Mutants: 9 of 9 killed

Warning never shown · count not said · reach never computed · your own lines counted ·
context lines not followed · removed lines not followed · file name ignored · hunk start
ignored · unsorted block on its first line only.

## Full suite

288 passed (14 min), with `HEALTHKIT_OPENGREP` set.

## Checklist (L-026)

- **Line count:** 2741 non-blank lines in `src/` (was 2,689). Over the 2,500 budget (D-028); the 3,000 proposal is still
  unanswered, so it is asked again.
- **D-/L- entries:** none new.
- **Fresh-agent check:** done; it refuted the first design (above), stayed read-only, and
  left only its log, removed afterwards.

## Not done, on purpose

Fixing only the flagged import blocks, as QuickRPA asked first: ruff has no line-range
fix, and healthkit rewriting Python files itself would be a new, risky job. The exact count
plus `--diff` makes the reach visible instead.
