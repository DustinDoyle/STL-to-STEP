# Per-part before/after comparison -- Dustin's latest change

* **before:** tree `011ed61` (pipeline == `6e56659`, last verified green baseline), live run 2026-12-29
* **after:** tree `e1d2411` (== Dustin's `2d7dd49`), live run 2026-12-29
* **method:** `work/gen_golden.py --only <all 63 ledger fixtures>` in isolated git worktrees, identical inputs (untracked `inbox/` copied into both), identical tooling; geometry_hash = SHA256 of the volume/area/faces/types/solids/manifold fingerprint
* **fixtures compared:** 63
* **identical (exit + geometry hash):** 62/63
* **changed:** 1: inbox/Shoulder_Pad.stl
* **live 'after' vs Dustin's committed ledger mismatches:** 0 (captures reproduce his regen)
* **live 'before' vs the `011ed61` committed ledger mismatches (input drift check):** 0 (no input drift since the old ledger)

## Changed parts

### inbox/Shoulder_Pad.stl

* exit 4 -> 4
* volume 28737.263087 -> 27352.461372 mm3
* area 6984.135067 -> 7111.438332 mm2
* faces 30 -> 68
* types: CYLINDER:14,PLANE:8,TORUS:8 -> CYLINDER:35,PLANE:25,TORUS:8
* manifold: True -> True
* hash: eb85b79e933d9e5e -> d4541f7f3cacb742
* secs: 20.6 -> 25.9
