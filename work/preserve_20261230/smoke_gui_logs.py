"""Functional smoke test: _write_reports log-behavior modes (no Tk needed)."""
import sys
import types
from pathlib import Path

sys.path.insert(0, '/home/dustin/cadrev')
import stl_to_step_gui as G

TMP = Path('/tmp/opencode/gui_log_smoke')
import shutil
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)


class FakeVar:
    def __init__(self, v):
        self._v = v

    def get(self):
        return self._v


FIELDS = ["input_file", "output_file", "status", "duration_s",
          "input_bytes", "output_bytes", "exit_code", "stderr_snippet",
          "fidelity_summary", "fidelity_lines"]


def rec(name):
    return {k: "" for k in FIELDS} | {"input_file": name}


def write(mode, reports_on, stamp, names):
    fake = types.SimpleNamespace(
        write_reports_var=FakeVar(reports_on),
        log_mode_var=FakeVar(mode),
    )
    return G.STLToSTEPGui._write_reports(fake, TMP, stamp, [rec(n) for n in names])


def rows(p):
    import csv
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


# --- per-run: new file per stamp, same stamp overwrites -----------------
write("per-run", True, "20261230_101112", ["a.stl"])
write("per-run", True, "20261230_101113", ["b.stl"])
p1 = TMP / "conversion_report_20261230_101112.csv"
p2 = TMP / "conversion_report_20261230_101113.csv"
assert p1.exists() and p2.exists()
assert len(rows(p1)) == 2 and rows(p1)[1][0] == "a.stl"
write("per-run", True, "20261230_101112", ["c.stl"])  # same stamp -> overwrite
assert len(rows(p1)) == 2 and rows(p1)[1][0] == "c.stl"
print("per-run OK")

# --- daily: one file per day, appends, header once ----------------------
d1 = TMP / "conversion_report_20261230.csv"
write("daily", True, "20261230_120000", ["d1.stl"])
write("daily", True, "20261230_180000", ["d2.stl"])
assert d1.exists()
r = rows(d1)
assert len(r) == 3 and r[0] == FIELDS, r
assert r[1][0] == "d1.stl" and r[2][0] == "d2.stl"
# a different day -> different file
write("daily", True, "20261231_090000", ["e1.stl"])
d2 = TMP / "conversion_report_20261231.csv"
assert d2.exists() and len(rows(d2)) == 2
print("daily OK")

# --- append: single continuous file, header once ------------------------
ap = TMP / "conversion_report.csv"
write("append", True, "20261230_200000", ["f1.stl"])
write("append", True, "20261230_210000", ["f2.stl"])
r = rows(ap)
assert len(r) == 3 and r[0] == FIELDS
assert r[1][0] == "f1.stl" and r[2][0] == "f2.stl"
print("append OK")

# --- append roll at size cap --------------------------------------------
with open(ap, "a", encoding="utf-8") as f:
    f.write("x" * (G.LOG_MAX_BYTES + 10))
write("append", True, "20261230_220000", ["g1.stl"])
roll = TMP / "conversion_report.1.csv"
assert roll.exists(), "roll file missing"
assert roll.stat().st_size >= G.LOG_MAX_BYTES
r = rows(ap)
assert len(r) == 2 and r[0] == FIELDS and r[1][0] == "g1.stl", r
# second roll replaces the first roll file
with open(ap, "a", encoding="utf-8") as f:
    f.write("y" * (G.LOG_MAX_BYTES + 10))
write("append", True, "20261230_230000", ["g2.stl"])
r = rows(ap)
assert len(r) == 2 and r[1][0] == "g2.stl"
print("append roll OK")

# --- disabled -> nothing written ----------------------------------------
before = sorted(p.name for p in TMP.iterdir())
out = write("append", False, "20261231_990000", ["nope.stl"])
assert out == []
assert sorted(p.name for p in TMP.iterdir()) == before
print("disabled OK")

# --- unknown mode falls back to per-run shape ----------------------------
write("bogus", True, "20261230_235900", ["h1.stl"])
assert (TMP / "conversion_report_20261230_235900.csv").exists()
print("fallback OK")

print("ALL SMOKE TESTS PASSED")