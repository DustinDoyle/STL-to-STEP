#!/usr/bin/env python3
"""Local multi-tier tests for the STL-to-STEP pipeline (stdlib only).

  .venv/bin/python run_local_tests.py --tier smoke
  .venv/bin/python run_local_tests.py --tier medium --dry-run
  .venv/bin/python run_local_tests.py --list

Edit local_test_tiers.json to change tiers or promote real-world parts.
"""
import argparse
import csv
import fnmatch
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "local_test_tiers.json"
THREAD_ENV = {k: "1" for k in (
    "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS")}
EXCLUDED = {"fixtures/3mf/tetris_T__fine.3mf"}
FAIL_STATES = {"FAIL", "TIMEOUT", "ERROR"}
NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
RESULT_RE = re.compile(
    r"^RESULT: (?:OK|FIDELITY_FAILED|APPROXIMATED) exit=(\d+) .*?solids=(" +
    r"\d+) volume=(" +
    NUM + r")", re.M)
DEV_RE = re.compile(r"deviation max=(" + NUM + r")")
CORE_RE = re.compile(
    r"^(\S+__(?:coarse|medium|fine))\s+(OK|FAIL)\s+([\d.]+)s", re.M)
CSV_FIELDS = ["run_id", "input", "exit", "verdict", "gt_volume_mm3",
              "out_volume_mm3", "rel_err_pct", "max_dev_mm", "secs"]


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def default_workers():
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    # Leave one CPU for Windows/WSL and cap memory-heavy CAD processes.
    workers = min(6, max(1, cpus - 1))
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    available_kib = int(line.split()[1])
                    workers = min(workers, max(
                        1, available_kib // int(1.5 * 1024 * 1024)))
                    break
    except (OSError, ValueError):
        pass
    return workers


def positive_int(value):
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer")
    if n < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return n


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Run local multi-tier STL-to-STEP tests.",
        epilog="Registry: local_test_tiers.json. Logs and summary.json are "
               "saved under out/local_tests/.")
    p.add_argument("--tier", choices=("smoke", "medium", "full"),
                   default=None, help="test tier (default: smoke)")
    view = p.add_mutually_exclusive_group()
    view.add_argument("--list", action="store_true",
                      help="list tiers and the real-part registry; with "
                           "--tier or selection flags, show that selection")
    view.add_argument("--dry-run", action="store_true",
                      help="print the selected cases and exact commands")
    p.add_argument("--workers", type=positive_int, default=None,
                   help="parallel worker processes (default: CPU count - 1, "
                        "capped at 6 and by available memory)")
    p.add_argument("--real-set", choices=("none", "passing", "stabilizing", "all"),
                   help="override the tier's real-part selection with the "
                        "entire requested registry set")
    p.add_argument("--real-filter", action="append", default=[], metavar="PATTERN",
                   help="restrict real parts by case-insensitive substring or "
                        "glob; repeat or separate patterns with commas")
    p.add_argument("--include-stabilizing", action="store_true",
                   help="also run stabilizing real parts in smoke or medium")
    p.add_argument("--skip-pytest", action="store_true", help="skip unit tests")
    p.add_argument("--serial-pytest", action="store_true",
                   help="run pytest as one serial tests/ command before other jobs")
    only = p.add_mutually_exclusive_group()
    only.add_argument("--only-real", action="store_true",
                      help="run only the selected real-world parts")
    only.add_argument("--only-fixtures", action="store_true",
                      help="run only core and synthetic fixtures")
    p.add_argument("--strict", action="store_true",
                   help="treat stabilizing-part failures as test failures")
    p.add_argument("--timeout", type=positive_int, default=900, metavar="SEC",
                   help="timeout per individual command in seconds "
                        "(default: 900; full fixture harness gets more)")
    p.add_argument("--output-dir", type=Path, default=None,
                   help="parent directory for run logs (default: out/local_tests)")
    p.add_argument("--keep-output", action="store_true",
                   help="keep successful STEP outputs too; failed outputs are "
                        "always retained")
    p.add_argument("--log-run", action="store_true",
                   help="append end-to-end results to work/runs.csv "
                        "(same columns as work/track_runs.py)")
    args = p.parse_args(argv)
    if args.only_fixtures and (args.real_set not in (None, "none")
                               or args.real_filter or args.include_stabilizing):
        p.error("--only-fixtures cannot be combined with real-part selection")
    if args.real_set is not None and args.include_stabilizing:
        p.error("use either --real-set or --include-stabilizing, not both")
    args.explicit_tier = args.tier is not None
    args.tier = args.tier or "smoke"
    args.workers = args.workers or default_workers()
    return args


def normalize(text):
    return re.sub(r"[\s_-]+", "_", text.lower())


def matches(part, patterns):
    fields = [normalize(part["path"]), normalize(part.get("family", ""))]
    for pattern in patterns:
        pat = normalize(pattern)
        for field in fields:
            if any(c in pat for c in "*?["):
                if fnmatch.fnmatchcase(field, pat) or fnmatch.fnmatchcase(
                        normalize(Path(field).name), pat):
                    return True
            elif pat in field:
                return True
    return False


def history():
    """Latest recorded main.py timing per input; optional historical data."""
    result = {}
    path = ROOT / "work" / "runs.csv"
    if path.exists():
        try:
            with open(path, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    try:
                        result[row["input"]] = float(row["secs"])
                    except (KeyError, TypeError, ValueError):
                        continue
        except OSError:
            pass
    return result


def real_registry(config, manifest):
    parts = [dict(p) for p in config["real_parts"]]
    seen = set()
    for p in parts:
        if p.get("status") not in ("passing", "stabilizing"):
            raise ValueError("invalid real-part status: %r" % p)
        if p["path"] in seen:
            raise ValueError("duplicate real part: " + p["path"])
        if p["path"] in EXCLUDED:
            raise ValueError("excluded input in registry: " + p["path"])
        seen.add(p["path"])

    # Newly added committed mesh inputs are picked up by full runs without
    # requiring an immediate registry edit. Never scan the private inbox.
    core_files = {
        "fixtures/stl/" + m["file"]
        for levels in manifest["stl_exports"].values()
        for m in levels.values()}
    for directory, pattern in (("fixtures/stl", "*.stl"),
                               ("fixtures/3mf", "*.3mf")):
        for path in sorted((ROOT / directory).glob(pattern)):
            rel = path.relative_to(ROOT).as_posix()
            if rel not in seen and rel not in core_files and rel not in EXCLUDED:
                parts.append({"path": rel, "family": "unregistered",
                              "status": "stabilizing", "smoke": False,
                              "note": "Unregistered input; add it to the registry"})
                seen.add(rel)
    return parts


def ground_truth(manifest, path):
    base = Path(path).name
    for family in manifest.get("user_stl", {}).values():
        for info in family.get("files", {}).values():
            if info.get("file") == base and path.startswith("fixtures/stl/"):
                return info.get("volume_dustin")
    return None


def select_names(selection, available, label):
    names = list(available) if selection == "all" else list(selection)
    unknown = [n for n in names if n not in available]
    if unknown:
        raise ValueError("unknown %s in registry: %s" % (label, ", ".join(unknown)))
    return names


def build_plan(args, config, manifest):
    tier = config["tiers"][args.tier]
    py = sys.executable
    jobs = []
    hist = history()

    def add(stage, name, command, **kw):
        idx = len(jobs) + 1
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_")
        job = dict(stage=stage, name=name, command=command,
                   slug="%03d_%s" % (idx, slug), status="passing",
                   estimate=None, **kw)
        jobs.append(job)
        return job

    if not args.skip_pytest and not args.only_real and not args.only_fixtures:
        deselected = list(tier.get("pytest_deselect", []))
        for node in deselected:
            if not (ROOT / node.split("::", 1)[0]).is_file():
                raise ValueError("unknown pytest file in pytest_deselect: " + node)

        def deselect_args(rel=None):
            result = []
            for node in deselected:
                if rel is None and "::" not in node:
                    result.append("--ignore=" + node)
                elif rel is None or node.split("::", 1)[0] == rel:
                    result.append("--deselect=" + node)
            return result

        if args.serial_pytest or args.workers == 1:
            add("pytest", "pytest",
                [py, "-m", "pytest", "tests/", "-q", "--durations=10",
                 *deselect_args(),
                 "--junitxml={run}/pytest.xml"],
                xml="pytest.xml", serial=True)
        else:
            files = sorted(set((ROOT / "tests").rglob("test_*.py")) |
                           set((ROOT / "tests").rglob("*_test.py")))
            if not files:
                raise ValueError("no pytest files found under tests/")
            # Prioritize files containing slower regression tests.
            priority = {
                "test_chair_tray_fixes.py": 135,
                "test_funnel_cake_hard_fixes.py": 200,
                "test_part_holder_fixes.py": 86,
                "test_extruded_profile.py": 88,
                "test_pipeline.py": 56,
                "test_revolved.py": 120,
                "test_cavities.py": 60,
                "test_units.py": 100,
                "test_segmentation_cleanup.py": 29,
                "test_filename_robustness.py": 25,
                "test_3mf.py": 12,
                "test_planar_polyhedra.py": 9,
                "test_unfilled_volume.py": 8,
            }
            if args.tier == "smoke":
                priority["test_part_holder_fixes.py"] = 3
                priority["test_units.py"] = 45
            for path in files:
                rel = path.relative_to(ROOT).as_posix()
                xml = "pytest/" + rel[len("tests/"):].replace("/", "__") + ".xml"
                if rel in deselected:
                    continue
                job = add("pytest", rel,
                          [py, "-m", "pytest", rel, "-q",
                           *deselect_args(rel),
                           "--junitxml={run}/" + xml],
                          xml=xml, serial=False)
                job["estimate"] = priority.get(path.name, 15)

    if not args.only_real:
        core = tier["core"]
        shapes = select_names(core["shapes"], manifest["stl_exports"], "core shapes")
        levels = core["levels"]
        if core["mode"] == "full":
            expected = ["%s__%s" % (s, lv) for s in shapes for lv in levels]
            job = add("core", "test_fixtures (full)",
                      [py, "test_fixtures.py", "--workers", str(args.workers)],
                      expected=expected, internal_workers=args.workers)
            job["timeout"] = args.timeout * max(
                1, math.ceil(len(expected) / args.workers))
        else:
            for shape in shapes:
                expected = ["%s__%s" % (shape, lv) for lv in levels]
                job = add("core", shape,
                          [py, "test_fixtures.py", "--workers", "1",
                           "--levels", ",".join(levels), "--filter", shape],
                          expected=expected)
                job["timeout"] = args.timeout * max(1, len(levels))
                times = [hist.get("fixtures/stl/%s.stl" % e) for e in expected]
                if all(t is not None for t in times):
                    job["estimate"] = sum(times)

        for section, label in (("synthetic_plates", "plates"),
                               ("synthetic_revolved", "revolved")):
            data = manifest.get(section, {})
            exports = data.get("stl_exports", {})
            for name in select_names(tier[section], exports, section):
                shape = data["shapes"][name]
                for level, mesh in exports[name].items():
                    path = mesh["file"]
                    job = add(label, "%s__%s" % (name, level),
                              [py, "main.py", path, "{run}/steps/{slug}.step"],
                              input=path,
                              gt=shape.get("expected_volume",
                                           shape.get("measured_volume")),
                              solids=shape.get("solids"))
                    job["status"] = config.get("synthetic_status", {}).get(
                        path, "passing")
                    if job["status"] not in ("passing", "stabilizing"):
                        raise ValueError("invalid synthetic status for " + path)
                    job["estimate"] = hist.get(path)

    parts = real_registry(config, manifest)
    selected = []
    if not args.only_fixtures:
        choice = args.real_set or tier["real"]
        for part in parts:
            status = part["status"]
            include = (
                choice == "all"
                or (choice == "passing" and status == "passing")
                or (choice == "stabilizing" and status == "stabilizing")
                or (choice == "smoke" and status == "passing"
                    and part.get("smoke", False)))
            if args.include_stabilizing and status == "stabilizing":
                include = True
            if include:
                selected.append(part)
        patterns = [x.strip() for value in args.real_filter
                    for x in value.split(",") if x.strip()]
        if args.real_filter and not patterns:
            raise ValueError("--real-filter requires a non-empty pattern")
        if patterns:
            selected = [p for p in selected if matches(p, patterns)]
            if not selected:
                raise ValueError(
                    "no selected real parts match --real-filter %s; "
                    "add --real-set all to search every real part"
                    % ",".join(patterns))
        for part in selected:
            path = part["path"]
            gt = part.get("volume")
            if gt is None:
                gt = ground_truth(manifest, path)
            job = add("real", path[len("fixtures/"):] if path.startswith("fixtures/") else path,
                      [py, "main.py", path, "{run}/steps/{slug}.step"],
                      input=path, gt=gt, solids=part.get("solids"),
                      family=part.get("family", ""))
            job["status"] = part["status"]
            job["estimate"] = hist.get(path)
            if part.get("estimated_seconds") is not None:
                job["estimate"] = max(job["estimate"] or 0,
                                      part["estimated_seconds"])

    if not jobs:
        raise ValueError("the selected options produce an empty test run")
    return jobs


def render(job, run_dir):
    run = str(run_dir)
    return [arg.replace("{run}", run).replace("{slug}", job["slug"])
            for arg in job["command"]]


def display_command(command):
    cmd = list(command)
    try:
        if Path(cmd[0]) == ROOT / ".venv" / "bin" / "python":
            cmd[0] = ".venv/bin/python"
    except (IndexError, TypeError):
        pass
    return shlex.join(cmd)


def print_plan(args, config, jobs, commands=False):
    tier = config["tiers"][args.tier]
    print("Tier: %s — %s (target: %s)" % (
        args.tier, tier["description"], tier["target"]))
    print("Workers: %d; environment: %s" % (
        args.workers, " ".join("%s=%s" % kv for kv in THREAD_ENV.items())))
    counts = Counter(j["stage"] for j in jobs)
    core_count = sum(len(j.get("expected", [])) for j in jobs)
    print("Scope: %s; core STL cases: %d" % (
        ", ".join("%s=%d" % (k, counts[k]) for k in
                  ("pytest", "core", "plates", "revolved", "real") if counts[k]),
        core_count))
    known = [j["estimate"] for j in jobs if j["stage"] != "pytest" and j.get("estimate") is not None]
    if known:
        print("Historical main.py time for %d/%d jobs: %.0f s total "
              "(rough parallel share %.0f s; pytest and other jobs excluded)" % (
                  len(known), sum(j["stage"] != "pytest" for j in jobs), sum(known),
                  max(max(known), sum(known) / args.workers)))
    serial = any(j["stage"] == "pytest" and j.get("serial") for j in jobs)
    if args.tier == "full":
        schedule = ("pytest first; then full core harness, followed by parallel end-to-end cases."
                    if serial else
                    "parallel pytest files; then full core harness, followed by parallel end-to-end cases.")
    elif serial:
        schedule = "pytest first; then core fixtures, synthetic fixtures and real parts share one parallel pool."
    else:
        schedule = "pytest files, core fixtures, synthetic fixtures and real parts share one parallel pool."
    print("Schedule: " + schedule)
    if any(j["stage"] == "pytest" for j in jobs):
        for node in tier.get("pytest_deselect", []):
            print("  Deferred pytest test: " + node)
    for job in jobs:
        missing = ""
        if job.get("input") and not (ROOT / job["input"]).is_file():
            missing = " [MISSING]"
        detail = ""
        if job["stage"] == "core":
            detail = " -> " + ", ".join(job["expected"])
        print("  %-9s %-12s %s%s%s" % (
            job["stage"], job["status"], job["name"], detail, missing))
        if commands:
            print("    " + display_command(render(job, "<run-dir>")))
    if args.log_run:
        print("End-to-end results will be appended to work/runs.csv.")


def print_overview(config, manifest):
    print("Local test tiers (default: smoke)\n")
    for name, tier in config["tiers"].items():
        a = parse_args(["--tier", name])
        jobs = build_plan(a, config, manifest)
        c = Counter(j["stage"] for j in jobs)
        core = sum(len(j.get("expected", [])) for j in jobs)
        real = Counter(j["status"] for j in jobs if j["stage"] == "real")
        print("  %-6s %-20s pytest + %2d core STL + %d plates + %2d revolved"
              " + %d real (%d passing, %d stabilizing)" % (
                  name, tier["target"], core, c["plates"], c["revolved"],
                  c["real"], real["passing"], real["stabilizing"]))
    print("\nReal-world registry: local_test_tiers.json")
    print("  %-12s %-5s %-20s %s" % ("STATUS", "SMOKE", "FAMILY", "INPUT"))
    for p in real_registry(config, manifest):
        print("  %-12s %-5s %-20s %s%s" % (
            p["status"], "yes" if p.get("smoke") and p["status"] == "passing"
            else "-", p.get("family", ""), p["path"],
            "" if (ROOT / p["path"]).is_file() else " [MISSING]"))
    print("\nUse --tier <tier> --dry-run to see commands and exact selections.")


class Processes:
    def __init__(self):
        import threading
        self.lock = threading.Lock()
        self.active = set()
        self.cancelled = False

    @staticmethod
    def kill(proc):
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass

    def cancel(self):
        with self.lock:
            self.cancelled = True
            for proc in list(self.active):
                self.kill(proc)

    def run(self, command, log_path, timeout, env, stream=False):
        start = time.monotonic()
        timed_out = False
        with open(log_path, "w", encoding="utf-8") as log:
            with self.lock:
                if self.cancelled:
                    return -1, 0.0, False
                proc = subprocess.Popen(
                    command, cwd=ROOT, env=env, stdout=subprocess.PIPE if stream
                    else log, stderr=subprocess.STDOUT if stream else subprocess.STDOUT,
                    text=True, errors="replace",
                    start_new_session=(os.name == "posix"))
                self.active.add(proc)
            try:
                if stream:
                    import threading

                    def copy_output():
                        for line in proc.stdout:
                            log.write(line)
                            log.flush()
                            print(line, end="", flush=True)

                    reader = threading.Thread(target=copy_output, daemon=True)
                    reader.start()
                try:
                    rc = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    self.kill(proc)
                    proc.wait()
                    rc = -1
                if stream:
                    reader.join(timeout=5)
                    if not reader.is_alive():
                        proc.stdout.close()
            except BaseException:
                self.kill(proc)
                proc.wait()
                raise
            finally:
                with self.lock:
                    self.active.discard(proc)
        return rc, time.monotonic() - start, timed_out


def case_result(stage, name, status, secs, detail="", log="", **kw):
    return dict(stage=stage, name=name, status=status,
                secs=round(secs, 3), detail=detail, log=log, **kw)


def execute_job(job, args, run_dir, env, processes):
    command = render(job, run_dir)
    log_path = run_dir / "logs" / (job["slug"] + ".log")
    log_rel = str(log_path.relative_to(run_dir))
    stage, name = job["stage"], job["name"]
    is_e2e = "input" in job

    if is_e2e and not (ROOT / job["input"]).is_file():
        log_path.write_text("Missing input: %s\n" % job["input"], encoding="utf-8")
        return [case_result(stage, name, "FAIL", 0, "missing input", log_rel,
                            input=job["input"], exit=1, gt=job.get("gt"))]

    try:
        rc, secs, timed_out = processes.run(
            command, log_path, job.get("timeout", args.timeout), env,
            stream=(stage == "pytest" and job.get("serial", False)))
    except OSError as exc:
        log_path.write_text(str(exc) + "\n", encoding="utf-8")
        return [case_result(stage, name, "ERROR", 0, str(exc), log_rel)]

    output = log_path.read_text(encoding="utf-8", errors="replace")
    if timed_out:
        extra = dict(input=job["input"], exit=-1, gt=job.get("gt")) if is_e2e else {}
        return [case_result(stage, name, "TIMEOUT", secs, "command timed out",
                            log_rel, **extra)]

    if stage == "pytest":
        results = []
        xml_path = run_dir / job.get("xml", "pytest.xml")
        try:
            tree = ET.parse(xml_path)
            for tc in tree.iter("testcase"):
                status = "PASS"
                detail = ""
                if tc.find("failure") is not None or tc.find("error") is not None:
                    status = "FAIL"
                elif tc.find("skipped") is not None:
                    status = "SKIP"
                test_name = "%s::%s" % (tc.get("classname", ""), tc.get("name", ""))
                results.append(case_result(
                    "pytest", test_name, status, float(tc.get("time", "0") or 0),
                    detail, log_rel))
        except (OSError, ET.ParseError, ValueError):
            results = []
        if rc != 0 and not any(r["status"] == "FAIL" for r in results):
            results.append(case_result("pytest", "pytest", "FAIL", secs,
                                       "pytest exit %d" % rc, log_rel))
        elif rc == 0 and not results:
            results.append(case_result("pytest", "pytest", "FAIL", secs,
                                       "no pytest results recorded", log_rel))
        return results

    if stage == "core":
        results = []
        for match in CORE_RE.finditer(output):
            tag, verdict, duration = match.groups()
            results.append(case_result(
                "core", tag, "PASS" if verdict == "OK" else "FAIL",
                float(duration), "", log_rel))
        seen = {r["name"] for r in results}
        missing = [e for e in job["expected"] if e not in seen]
        failures = re.findall(r"^FAILURES: (.+)$", output, re.M)
        extra_failures = []
        if failures:
            failed = {r["name"] for r in results if r["status"] == "FAIL"}
            extra_failures = [f.strip() for f in failures[-1].split(",")
                              if f.strip() not in failed]
        for failure in extra_failures:
            results.append(case_result("core", failure, "FAIL", 0,
                                       "fixture harness check failed", log_rel))
        if missing:
            results.append(case_result(
                "core", name, "FAIL", secs,
                "missing fixture results: " + ", ".join(missing), log_rel))
        elif rc != 0 and not any(r["status"] in FAIL_STATES for r in results):
            results.append(case_result("core", name, "FAIL", secs,
                                       "fixture harness exit %d" % rc, log_rel))
        elif rc == 0 and "ALL FIXTURE TESTS PASSED" not in output:
            results.append(case_result("core", name, "FAIL", secs,
                                       "fixture harness completion marker missing",
                                       log_rel))
        return results

    matches_result = list(RESULT_RE.finditer(output))
    volume = solids = None
    if matches_result:
        last = matches_result[-1]
        solids = int(last.group(2))
        volume = float(last.group(3))
    # Earlier fidelity checks may describe rejected attempts before a fallback.
    fidelity_starts = list(re.finditer(r"^fidelity: input bodies=", output, re.M))
    final_check = output[fidelity_starts[-1].start():] if fidelity_starts else output
    deviations = [float(x) for x in DEV_RE.findall(final_check)]
    deviations = [x for x in deviations if math.isfinite(x)]
    max_dev = max(deviations) if deviations else None
    gt = job.get("gt")
    rel = None
    if gt and volume is not None and math.isfinite(volume):
        rel = (volume - gt) / gt * 100.0

    step = Path(command[3])
    problems = []
    if rc == 0:
        if not matches_result or int(matches_result[-1].group(1)) != 0:
            problems.append("missing successful RESULT line")
        if not step.is_file() or step.stat().st_size == 0:
            problems.append("missing or empty STEP output")
        if volume is not None and (not math.isfinite(volume) or volume <= 0):
            problems.append("invalid output volume")
        if gt and rel is not None and abs(rel) > 1.0:
            problems.append("volume error %+.3f%% exceeds 1%%" % rel)
        if job.get("solids") is not None and solids != job["solids"]:
            problems.append("solids %s, expected %s" % (solids, job["solids"]))
    else:
        problems.append({
            1: "pipeline error", 2: "declined", 3: "usage error",
            4: "fidelity gate rejected",
            5: "approximation applied (--recovery)"}.get(rc, "exit %d" % rc))

    if not problems:
        status = "PASS" if job["status"] == "passing" else "XPASS"
    elif (job["status"] == "stabilizing" and rc in (2, 4, 5)
          # Dustin 2026-12-29: exit 5 (approximation applied via
          # --recovery) is the same class of expected non-pass as
          # declined (2) / fidelity-reject (4).
          and not args.strict):
        status = "XFAIL"
    else:
        status = "FAIL"

    details = list(problems)
    if rel is not None:
        details.append("volume %+.4f%%" % rel)
    if max_dev is not None:
        details.append("max dev %.4f mm" % max_dev)
    if status == "XPASS":
        details.append("now passes; consider promoting to passing")
    if status in ("PASS", "XPASS") and not args.keep_output:
        try:
            step.unlink()
        except FileNotFoundError:
            pass
    return [case_result(stage, name, status, secs, "; ".join(details), log_rel,
                        input=job["input"], exit=rc, gt=gt, volume=volume,
                        rel_err_pct=rel, max_dev=max_dev,
                        registry_status=job["status"])]


def append_tracking(results, tier):
    rows = []
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
            capture_output=True, text=True, check=False).stdout.strip()
    except OSError:
        commit = ""
    run_id = "%s@%s-local-%s" % (
        datetime.now().strftime("%Y%m%d-%H%M%S"), commit or "unknown", tier)

    def fmt(value):
        return "" if value is None else "%.4f" % value

    verdicts = {0: "OK", 1: "ERROR", 2: "DECLINED", 3: "USAGE",
                4: "FIDELITY-REJECT", 5: "APPROXIMATED", -1: "TIMEOUT"}
    for r in sorted(results, key=lambda x: x.get("input", "")):
        if "input" not in r:
            continue
        rc = r.get("exit", 1)
        rows.append({
            "run_id": run_id, "input": r["input"], "exit": rc,
            "verdict": verdicts.get(rc, "?"),
            "gt_volume_mm3": fmt(r.get("gt")),
            "out_volume_mm3": fmt(r.get("volume")),
            "rel_err_pct": fmt(r.get("rel_err_pct")),
            "max_dev_mm": fmt(r.get("max_dev")), "secs": "%.1f" % r["secs"]})
    if not rows:
        print("No end-to-end results to append to work/runs.csv.")
        return
    path = ROOT / "work" / "runs.csv"
    with open(path, "a+", newline="", encoding="utf-8") as fh:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except ImportError:
            pass
        fh.seek(0, os.SEEK_END)
        empty = fh.tell() == 0
        if not empty:
            fh.seek(0)
            header = next(csv.reader(fh), [])
            if header != CSV_FIELDS:
                raise ValueError("unexpected work/runs.csv header; not appending")
            fh.seek(0, os.SEEK_END)
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, lineterminator="\n")
        if empty:
            writer.writeheader()
        writer.writerows(rows)
    print("Appended %d end-to-end results to work/runs.csv (%s)." % (
        len(rows), run_id))


def print_summary(results, stages, total, run_dir, interrupted, job_report=()):
    print("\n=== Stage timings ===")
    for name, secs in stages.items():
        print("  %-24s %8.1f s" % (name, secs))
    print("  %-24s %8.1f s" % ("total wall time", total))

    print("\n=== Case timings (slowest first) ===")
    print("  %-8s %-9s %8s  %s" % ("STATUS", "STAGE", "TIME", "CASE"))
    unit = [r for r in results if r["stage"] == "pytest"]
    other = [r for r in results if r["stage"] != "pytest"]
    for r in sorted(other, key=lambda x: -x["secs"]):
        print("  %-8s %-9s %7.1fs  %s%s" % (
            r["status"], r["stage"], r["secs"], r["name"],
            ("  — " + r["detail"]) if r["detail"] else ""))
    if unit:
        pytest_jobs = [j for j in job_report if j["stage"] == "pytest"]
        if pytest_jobs:
            print("\n  Pytest files (process wall time, including startup)")
            for j in sorted(pytest_jobs, key=lambda x: -x["seconds"]):
                print("  %17.1fs  %s" % (j["seconds"], j["name"]))
        print("\n  Pytest: slowest 10 tests (all tests are in summary.json)")
        for r in sorted(unit, key=lambda x: -x["secs"])[:10]:
            print("  %-8s %-9s %7.1fs  %s" % (
                r["status"], r["stage"], r["secs"], r["name"]))
    counts = Counter(r["status"] for r in results)
    print("\nResults: " + ", ".join(
        "%d %s" % (counts[k], k) for k in
        ("PASS", "FAIL", "ERROR", "TIMEOUT", "XFAIL", "XPASS", "SKIP")
        if counts[k]))
    failures = [r for r in results if r["status"] in FAIL_STATES]
    for r in failures:
        print("  FAILED: %s — %s; log: %s" % (
            r["name"], r["detail"] or "see log", run_dir / r["log"]))
    print("Artifacts: %s" % run_dir)
    if interrupted:
        print("INTERRUPTED: results are partial.")
    else:
        print("LOCAL TESTS FAILED" if failures else "LOCAL TESTS PASSED")


def run(args, config, jobs):
    parent = args.output_dir
    if parent is None:
        parent = ROOT / "out" / "local_tests"
    else:
        parent = parent.expanduser().resolve()
    parent.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(
        prefix=datetime.now().strftime("%Y%m%d-%H%M%S-") + args.tier + "-",
        dir=parent))
    (run_dir / "logs").mkdir()
    (run_dir / "pytest").mkdir()
    (run_dir / "steps").mkdir()
    env = dict(os.environ, **THREAD_ENV)
    env["PYTHONUNBUFFERED"] = "1"
    processes = Processes()
    results = []
    job_times = []
    job_report = []
    stages = OrderedDict()
    start = time.monotonic()
    interrupted = False

    print("Tier %s | workers %d | %d jobs | artifacts %s" % (
        args.tier, args.workers, len(jobs), run_dir), flush=True)

    def timed(job):
        t0 = time.monotonic()
        try:
            return execute_job(job, args, run_dir, env, processes)
        finally:
            t1 = time.monotonic()
            job_times.append((job["stage"], t0, t1))
            job_report.append({
                "stage": job["stage"], "name": job["name"],
                "start_seconds": round(t0 - start, 3),
                "seconds": round(t1 - t0, 3)})

    def record(job, job_results):
        results.extend(job_results)
        if job["stage"] == "pytest":
            if not job.get("serial", False):
                counts = Counter(r["status"] for r in job_results)
                print("  [pytest] %s: %s" % (
                    job["name"], ", ".join("%d %s" % (count, status) for status, count in sorted(counts.items()))),
                    flush=True)
            return
        for r in job_results:
            print("  [%s] %s: %s (%.1fs)%s" % (
                r["status"], r["stage"], r["name"], r["secs"],
                " — " + r["detail"] if r["detail"] else ""), flush=True)

    def phase(label, selected, parallel=True):
        if not selected:
            return
        print("\n=== %s (%d jobs) ===" % (label, len(selected)), flush=True)
        t0 = time.monotonic()
        try:
            if not parallel:
                for job in selected:
                    record(job, timed(job))
                return
            # Start historically slower jobs first to reduce the tail.
            ordered = sorted(selected, key=lambda j: -(
                j["estimate"] if j.get("estimate") is not None else 20.0))
            pool = ThreadPoolExecutor(max_workers=min(args.workers, len(ordered)))
            futures = {}
            try:
                for job in ordered:
                    futures[pool.submit(timed, job)] = job
                for future in as_completed(futures):
                    job = futures[future]
                    try:
                        job_results = future.result()
                    except Exception as exc:
                        job_results = [case_result(
                            job["stage"], job["name"], "ERROR", 0,
                            repr(exc), "logs/" + job["slug"] + ".log")]
                    record(job, job_results)
            except BaseException:
                processes.cancel()
                for future in futures:
                    future.cancel()
                raise
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        finally:
            stages[label] = time.monotonic() - t0

    old_handler = None

    def terminate(signum, frame):
        raise KeyboardInterrupt

    try:
        import threading
        if threading.current_thread() is threading.main_thread():
            old_handler = signal.signal(signal.SIGTERM, terminate)
        unit = [j for j in jobs if j["stage"] == "pytest"]
        rest = [j for j in jobs if j["stage"] != "pytest"]
        serial = any(j.get("serial") for j in unit)
        if args.tier == "full" or serial:
            phase("pytest", unit, parallel=not serial)
            if args.tier == "full":
                phase("core fixtures", [j for j in rest if j["stage"] == "core"], False)
                phase("end-to-end", [j for j in rest if j["stage"] != "core"])
            else:
                phase("fixtures and real parts", rest)
        else:
            phase("unit tests, fixtures and real parts", jobs)
    except KeyboardInterrupt:
        interrupted = True
        processes.cancel()
    finally:
        if old_handler is not None:
            signal.signal(signal.SIGTERM, old_handler)

    if "unit tests, fixtures and real parts" in stages:
        for stage in ("pytest", "core", "plates", "revolved", "real"):
            spans = [(a, b) for st, a, b in job_times if st == stage]
            if spans:
                stages[stage + " (overlap)"] = max(b for _, b in spans) - min(a for a, _ in spans)

    total = time.monotonic() - start
    failed = any(r["status"] in FAIL_STATES for r in results)
    exit_code = 130 if interrupted else (1 if failed else 0)
    summary = {
        "tier": args.tier, "workers": args.workers,
        "complete": not interrupted, "exit_code": exit_code,
        "wall_seconds": round(total, 3),
        "stages": {k: round(v, 3) for k, v in stages.items()},
        "counts": dict(Counter(r["status"] for r in results)),
        "commands": [render(j, run_dir) for j in jobs],
        "jobs": sorted(job_report, key=lambda j: j["start_seconds"]),
        "results": results,
    }
    with open(run_dir / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
        fh.write("\n")
    print_summary(results, stages, total, run_dir, interrupted, job_report)
    if args.log_run:
        try:
            append_tracking(results, args.tier)
        except (OSError, ValueError) as exc:
            print("ERROR: could not append tracking results: %s" % exc,
                  file=sys.stderr)
            return 1
    return exit_code


def main(argv=None):
    args = parse_args(argv)
    try:
        config = load_json(CONFIG)
        manifest = load_json(ROOT / "fixtures" / "manifest.json")
        if (args.list and not args.explicit_tier and not args.real_set
                and not args.real_filter and not args.include_stabilizing
                and not args.only_real and not args.only_fixtures
                and not args.skip_pytest):
            print_overview(config, manifest)
            return 0
        jobs = build_plan(args, config, manifest)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    if args.list or args.dry_run:
        print_plan(args, config, jobs, commands=args.dry_run)
        return 0
    return run(args, config, jobs)


if __name__ == "__main__":
    sys.exit(main())
