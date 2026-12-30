"""Phase 08.2 — pre-existing failure probe (F-08-009, out of scope).

Runs the single pre-existing test that Phase 08 / Phase 08.1 both reported as
a pre-existing refusal outside the candidate scope, and records the exact
outcome.  Read-only with respect to the candidate.
"""
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
PY = r"D:\py_pro\trad_bot_research\.venv\Scripts\python.exe"
TARGET = "tests/test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2"

proc = subprocess.run(
    [PY, "-m", "pytest", TARGET, "-q", "--tb=long"],
    cwd=ROOT,
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
)
out = proc.stdout + "\n--- STDERR ---\n" + proc.stderr
(HERE / "p082_preexisting_h2_probe.txt").write_text(
    f"exit_code={proc.returncode}\n{out}", encoding="utf-8"
)
print(out[-3000:])
print("EXIT:", proc.returncode)
