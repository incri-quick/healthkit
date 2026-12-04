"""The fix command says how far it reaches (slice 029). From QuickRPA: the `Fix:` line
under a review rewrote every import block in the file it named, a 154-line diff in code
nobody touched, because ruff fixes whole files."""

from healthkit import cli

OLD = "import json\nimport os\n\n\ndef old():\n    return 1\n"  # two unused imports, lines 1-2
NEW = "\n\ndef new():\n    import sys\n    return 2\n"  # one more, on a changed line
WARNING = "careful: it fixes whole files, so it also changes {n} line(s) you did not change"


def review(base: str) -> int:
    return cli.main(["review", "--base", base])


def fix_line(capsys) -> str:
    return next(line for line in capsys.readouterr().out.splitlines() if "Fix:" in line)


def test_the_old_problems_the_command_would_change_are_counted(repo, capsys):
    repo.write("engine.py", OLD)
    base = repo.commit("base")
    repo.write("engine.py", OLD + NEW)
    repo.commit()

    review(base)

    line = fix_line(capsys)
    assert WARNING.format(n=2) in line
    assert "preview with --diff first" in line


def test_no_warning_when_the_file_has_only_your_problems(repo, capsys):
    repo.write("engine.py", "def old():\n    return 1\n")
    base = repo.commit("base")
    repo.write("engine.py", "def old():\n    return 1\n" + NEW)
    repo.commit()

    review(base)

    assert "careful" not in fix_line(capsys)


def test_an_old_problem_silenced_with_noqa_is_not_counted(repo, capsys):
    old = "import json  # noqa: F401\nimport os\n\n\ndef old():\n    return 1\n"
    repo.write("engine.py", old)
    base = repo.commit("base")
    repo.write("engine.py", old + NEW)
    repo.commit()

    review(base)

    assert WARNING.format(n=1) in fix_line(capsys)  # `os` only: ruff leaves noqa alone


def test_an_old_problem_the_baseline_remembers_is_still_counted(repo, capsys):
    repo.write("engine.py", OLD)
    repo.commit("code")
    cli.main(["baseline", "."])
    base = repo.commit("baseline")
    repo.write("engine.py", OLD + NEW)
    repo.commit()
    capsys.readouterr()

    review(base)

    assert WARNING.format(n=2) in fix_line(capsys)  # remembered, but rewritten all the same


def test_only_what_the_command_fixes_is_counted(repo, capsys):
    # An old blind `except` is a problem too, but the command only touches imports.
    old = (
        "import json\n\n\ndef old():\n"
        "    try:\n        return 1\n    except Exception:\n        return 0\n"
    )
    repo.write("engine.py", old)
    base = repo.commit("base")
    repo.write("engine.py", old + NEW)
    repo.commit()

    review(base)

    assert WARNING.format(n=1) in fix_line(capsys)  # `json` only, not the BLE001


def test_a_file_the_command_does_not_name_is_not_counted(repo, capsys):
    repo.write("engine.py", "def old():\n    return 1\n")
    repo.write("other.py", OLD)
    base = repo.commit("base")
    repo.write("engine.py", "def old():\n    return 1\n" + NEW)
    repo.write("other.py", OLD + "\n\ndef more():\n    return 3\n")  # changed, no new problem
    repo.commit()

    review(base)

    line = fix_line(capsys)
    assert "other.py" not in line
    assert "careful" not in line


def test_scan_says_nothing_extra(repo, capsys):
    repo.write("engine.py", OLD + NEW)
    repo.commit("base")

    cli.main(["scan", "."])

    assert "careful" not in fix_line(capsys)


# The fresh agent's three counter-examples to counting findings (its log, 2026-12-04).


def test_an_old_block_whose_only_fix_is_on_your_line_changes_nothing_else(repo, capsys):
    # A: the unsorted-block finding sits on untouched line 1, but the fix removes only
    # the branch's own line 2. (With two blank lines after the block, ruff would also
    # drop one: an untouched line, rightly counted.)
    repo.write("engine.py", "import os\nimport sys\n\nprint(sys, os)\n")
    base = repo.commit("base")
    repo.write("engine.py", "import os\nimport json\nimport sys\n\nprint(sys, os)\n")
    repo.commit()

    review(base)

    assert "careful" not in fix_line(capsys)


def test_lines_are_counted_not_findings(repo, capsys):
    # B: a blank line added inside an old block: an unsorted-block finding plus two unused
    # imports, but the fix changes 2 untouched lines, not 3.
    repo.write("engine.py", "import json\nimport os\n\nprint(1)\n")
    base = repo.commit("base")
    repo.write("engine.py", "import json\n\nimport os\n\nprint(1)\n" + NEW)
    repo.commit()

    review(base)

    assert WARNING.format(n=2) in fix_line(capsys)


def test_an_init_file_whose_imports_ruff_keeps_raises_no_alarm(repo, capsys):
    # C: ruff's fix never removes unused imports from an `__init__.py`.
    repo.write("pkg/__init__.py", "import json\nimport os\n")
    base = repo.commit("base")
    repo.write("pkg/__init__.py", "import json\nimport os\n" + NEW)
    repo.commit()

    review(base)

    assert "careful" not in fix_line(capsys)


def test_unsorting_a_block_below_its_first_line_is_reported(repo, capsys):
    # The agent's other find, older than this slice: the unsorted-block finding sat on the
    # block's first line only, so an edit below it was never reported.
    tail = "\n\nprint(json, os, sys)\n"
    repo.write("engine.py", "import json\nimport os\nimport sys\n" + tail)
    base = repo.commit("base")
    repo.write("engine.py", "import json\nimport sys\nimport os\n" + tail)  # lines 2-3 swapped
    repo.commit()

    assert review(base) == 1
    assert "engine.py:1: [ruff I001]" in capsys.readouterr().out
