"""Filename / path robustness contract (Dustin directive 2026-12-28).

"Make sure our program can handle file names with spaces as well as other
foreseeable formatting or naming issues."

What the pipeline guarantees, pinned here:

* Input names containing spaces, unicode, shell metacharacters,
  apostrophes, case-variant extensions, or a space before the extension
  behave EXACTLY like plain names: exit 0 and identical reconstructed
  volume.  Nothing in the pipeline ever touches a shell (subprocess list
  args, os.path only), so the OS treats these names as opaque bytes.
* Leading-dash names are argparse's domain: they need the POSIX ``--``
  separator; without it the run is a clean USAGE (3), never a traceback.
* Empty / extension-less / unknown-extension inputs: clean USAGE (3)
  with ``usage error`` on stderr and no traceback.
* Output-path guards (added 2026-12-28): a missing output directory or
  an output path that is a directory is USAGE (3) -- not the misleading
  DECLINED (2) the old "pipeline wrote no output" guard used to return
  for a typo'd destination.

Exit-code contract: 0=OK, 1=ERROR, 2=DECLINED, 3=USAGE, 4=FIDELITY.
"""

import os
import re
import shutil
import subprocess
import sys

import pytest
import trimesh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
MAIN = os.path.join(ROOT, "main.py")

VOL_RE = re.compile(r"volume=([0-9.eE+-]+)")

# Name shapes Dustin's routing can produce: spaces (family names like
# "Chair Tray.stl"), case-variant extensions (Windows uploads), shell
# metacharacters, unicode, and a space before the extension.
NAME_VARIANTS = [
    "plain.stl",
    "my part.stl",
    "MY PART.STL",
    "PaRt.StL",
    "chair tray .stl",
    "Bob's tray & (v2) #1, x.stl",
    "cairá — 椅子.stl",
]


@pytest.fixture(scope="module")
def srcdir(tmp_path_factory):
    """One 10 mm cube copy per naming variant (plus a leading-dash one)."""
    d = tmp_path_factory.mktemp("filenames")
    trimesh.creation.box(extents=(10.0, 10.0, 10.0)).export(
        str(d / "plain.stl"))
    for name in NAME_VARIANTS:
        if name != "plain.stl":
            shutil.copyfile(str(d / "plain.stl"), str(d / name))
    shutil.copyfile(str(d / "plain.stl"), str(d / "-weird.stl"))
    return d


def run_main(in_arg, out_arg, cwd=None, pre=()):
    return subprocess.run([PY, MAIN, *pre, in_arg, out_arg],
                          capture_output=True, text=True, timeout=300, cwd=cwd)


@pytest.fixture(scope="module")
def base_vol(srcdir):
    p = run_main(str(srcdir / "plain.stl"), str(srcdir / "o.step"))
    assert p.returncode == 0, p.stderr[-400:]
    m = VOL_RE.search(p.stdout)
    assert m, p.stdout[-400:]
    return float(m.group(1))


@pytest.mark.parametrize("name", NAME_VARIANTS)
def test_input_name_variant_e2e(name, srcdir, base_vol):
    p = run_main(str(srcdir / name), str(srcdir / "o.step"))
    assert p.returncode == 0, p.stderr[-400:]
    m = VOL_RE.search(p.stdout)
    assert m and abs(float(m.group(1)) - base_vol) < 1e-6, p.stdout[-400:]


def test_leading_dash_needs_separator(srcdir):
    # Bare "-weird.stl" is argparse's problem: clean USAGE, no traceback.
    p = run_main("-weird.stl", "o_dash.step", cwd=str(srcdir))
    assert p.returncode == 3
    assert "usage error" in p.stderr and "Traceback" not in p.stderr
    # With the POSIX separator it is just another name.
    p = run_main("-weird.stl", "o_dash.step", cwd=str(srcdir), pre=("--",))
    assert p.returncode == 0, p.stderr[-400:]


@pytest.mark.parametrize("bad", ["", "part.obj", "no_extension",
                                 "mesh.stl.bak"])
def test_bad_input_names_are_usage(bad, srcdir):
    p = run_main(bad, "o.step", cwd=str(srcdir))
    assert p.returncode == 3
    assert "usage error" in p.stderr and "Traceback" not in p.stderr


def test_output_dir_missing_is_usage(srcdir):
    p = run_main(str(srcdir / "plain.stl"),
                 str(srcdir / "nodir" / "o.step"))
    assert p.returncode == 3
    assert "output directory does not exist" in p.stderr


def test_output_is_directory_is_usage(srcdir):
    os.makedirs(srcdir / "as_dir", exist_ok=True)
    p = run_main(str(srcdir / "plain.stl"), str(srcdir / "as_dir"))
    assert p.returncode == 3
    assert "existing directory" in p.stderr


def test_output_path_with_spaces(srcdir, base_vol):
    (srcdir / "out dir").mkdir(exist_ok=True)
    p = run_main(str(srcdir / "plain.stl"),
                 str(srcdir / "out dir" / "my out.step"))
    assert p.returncode == 0, p.stderr[-400:]
    m = VOL_RE.search(p.stdout)
    assert m and abs(float(m.group(1)) - base_vol) < 1e-6
