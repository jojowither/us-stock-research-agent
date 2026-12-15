import subprocess
import sys
from pathlib import Path

MUTATE = Path(__file__).parents[1] / "scripts" / "mutate.py"
ORIGINAL = "def passed(x):\n    return x >= 1\n"


def mutate(target: Path, old: str, new: str, *command: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(MUTATE), str(target), "--old", old, "--new", new, "--", *command],
        capture_output=True,
        text=True,
    )


def exits(code: int) -> list[str]:
    return [sys.executable, "-c", f"import sys; sys.exit({code})"]


def test_a_mutation_the_tests_catch_is_killed_and_the_file_restored(tmp_path):
    target = tmp_path / "code.py"
    target.write_text(ORIGINAL)

    result = mutate(target, ">= 1", "> 1", *exits(1))

    assert result.returncode == 0
    assert "KILLED" in result.stdout
    assert target.read_text() == ORIGINAL


def test_a_mutation_the_tests_miss_survives_and_the_file_is_restored(tmp_path):
    target = tmp_path / "code.py"
    target.write_text(ORIGINAL)

    result = mutate(target, ">= 1", "> 1", *exits(0))

    assert result.returncode == 1
    assert "SURVIVED" in result.stdout
    assert target.read_text() == ORIGINAL


def test_the_command_runs_against_the_mutated_file(tmp_path):
    target = tmp_path / "code.py"
    target.write_text(ORIGINAL)
    check = f"import sys; sys.exit(0 if '> 1' in open({str(target)!r}).read() else 3)"

    result = mutate(target, ">= 1", "> 1", sys.executable, "-c", check)

    assert "SURVIVED" in result.stdout


def test_text_that_is_not_in_the_file_exactly_once_stops_before_running_anything(tmp_path):
    target = tmp_path / "code.py"
    target.write_text(ORIGINAL)
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]

    missing = mutate(target, "> 2", "> 3", *command)
    twice = mutate(target, "x", "y", *command)

    assert missing.returncode == twice.returncode == 2
    assert "found 0 times" in missing.stderr
    assert "found 2 times" in twice.stderr
    assert not marker.exists()
    assert target.read_text() == ORIGINAL
