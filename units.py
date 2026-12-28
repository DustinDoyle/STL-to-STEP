"""Unit handling for unitless STL input (Dustin, 2026-12-28).

STL carries NO unit metadata — it is unitless by specification.  Every
consumer gets to declare what the numbers mean; this project's internal
working unit is the millimetre (STL convention: slicers export mm, and
the whole fidelity-gate ladder is calibrated in mm^3).

What each input format provides:

* ``.stl``  — unitless.  The user declares the unit with ``--units``
  (default ``mm``); main.py scales the mesh to mm before segmentation.
* ``.3mf``  — self-describing: the archive root carries ``unit="..."``
  and convert_3mf/io3mf scale to mm with the exact factors below.  An
  explicit ``--units`` does NOT override the file (the file wins; a note
  is printed).
* ``.step`` — the schema declares the length unit (AP214 convention:
  millimetre); OCCT reads it.  ``--units`` is not applied.

Output: ``--out-units`` scales the reconstructed solid AFTER the
fidelity gate (verdicts stay mm-based, relative errors are scale-
invariant), so the written STEP file's numbers are in the requested
unit.  This OCCT build has no ``write.stepunit`` parameter (verified
2026-12-28: Interface_Static.SetCVal_s returns False), so the conversion
is a true geometry scale — a CAD app reading the file will interpret the
numbers as its own default unit (mm).  That is the honest semantic of
"give me the numbers in cm/inch".

Factors match convert_3mf.UNIT_TO_MM exactly (single source of truth
would require touching convert_3mf.py; the tables are kept identical
and pinned by tests/test_units.py).
"""

# canonical name -> multiplier that converts a quantity expressed in the
# named unit to millimetres.
UNIT_TO_MM = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}

# friendly aliases (case-insensitive, applied before the table lookup)
ALIASES = {
    "mm": "millimeter",
    "um": "micron",
    "µm": "micron",
    "cm": "centimeter",
    "in": "inch",
    "ft": "foot",
    "m": "meter",
}

# display order for GUI comboboxes / help text (short, unambiguous)
KNOWN_UNITS = ("mm", "cm", "inch", "ft", "m", "micron")


def canonical(name):
    """Map a user-supplied unit name to its canonical table key.

    Raises ValueError for unknown names; callers (main.py's argparse
    layer) turn that into a clean USAGE exit 3.
    """
    if name is None:
        raise ValueError("unit name is None")
    key = str(name).strip().lower()
    if not key:
        raise ValueError("empty unit name")
    key = ALIASES.get(key, key)
    if key not in UNIT_TO_MM:
        raise ValueError(
            f"unknown unit {name!r} (known: {', '.join(sorted(UNIT_TO_MM))}"
            f" + aliases {', '.join(sorted(set(ALIASES)))})")
    return key


def to_mm_factor(name):
    """Multiplier: value-in-<name> * factor = value-in-mm."""
    return UNIT_TO_MM[canonical(name)]


def from_mm_factor(name):
    """Multiplier: value-in-mm * factor = value-in-<name>."""
    return 1.0 / to_mm_factor(name)


def describe():
    """One-line summary of the known units, for help dialogs."""
    return ", ".join(
        f"{u} (x{UNIT_TO_MM[ALIASES.get(u, u)]:g} -> mm)"
        for u in KNOWN_UNITS)
