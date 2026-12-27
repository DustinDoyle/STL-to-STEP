import csv
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# Optional native Windows drag-and-drop support
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except ImportError:
    HAS_DND = False
    DND_FILES = None


# -----------------------------------------------------------------------------
# DEFAULT CLI CONFIGURATION (Update to match your repo's exact entry point)
# Placeholders available: {input}, {output}, {units}, {tolerance}, {schema}, {extra}
# -----------------------------------------------------------------------------
DEFAULT_CMD_TEMPLATE = 'python main.py "{input}" "{output}"'


def unique_output_path(dest_dir: Path, stem: str, suffix: str = ".step") -> Path:
    candidate = dest_dir / f"{stem}{suffix}"
    counter = 1
    while candidate.exists():
        candidate = dest_dir / f"{stem}_{counter:03d}{suffix}"
        counter += 1
    return candidate


def parse_dnd_paths(raw: str) -> list[str]:
    """Parse TkinterDnD file drop string (handles spaces wrapped in braces)."""
    if not raw:
        return []
    result = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == "{":
            j = raw.find("}", i + 1)
            if j == -1:
                result.append(raw[i + 1:])
                break
            result.append(raw[i + 1:j])
            i = j + 1
        elif raw[i].isspace():
            i += 1
        else:
            j = i
            while j < n and not raw[j].isspace():
                j += 1
            result.append(raw[i:j])
            i = j
    return result


class STLToSTEPGui:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("STL-to-STEP Batch Test Harness (Windows 11)")
        self.root.geometry("980x700")
        self.root.minsize(820, 580)

        self.files: list[Path] = []
        self.stop_event = threading.Event()
        self.active_proc: subprocess.Popen | None = None
        self.worker_thread: threading.Thread | None = None

        self._build_ui()

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # --- CLI Configuration ---
        cfg_frame = ttk.LabelFrame(self.root, text="CLI Command Configuration")
        cfg_frame.pack(fill="x", **pad)

        ttk.Label(cfg_frame, text="Command template:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.cmd_var = tk.StringVar(value=DEFAULT_CMD_TEMPLATE)
        ttk.Entry(cfg_frame, textvariable=self.cmd_var).grid(row=0, column=1, columnspan=5, sticky="ew", padx=6, pady=4)

        ttk.Label(cfg_frame, text="Working dir:").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        self.cwd_var = tk.StringVar(value=str(Path.cwd()))
        ttk.Entry(cfg_frame, textvariable=self.cwd_var).grid(row=1, column=1, columnspan=4, sticky="ew", padx=6, pady=4)
        ttk.Button(cfg_frame, text="Browse…", command=self._browse_cwd).grid(row=1, column=5, padx=6, pady=4)

        # Optional flags
        ttk.Label(cfg_frame, text="Units:").grid(row=2, column=0, sticky="w", padx=6, pady=4)
        self.units_var = tk.StringVar(value="")
        ttk.Entry(cfg_frame, textvariable=self.units_var, width=10).grid(row=2, column=1, sticky="w", padx=6, pady=4)

        ttk.Label(cfg_frame, text="Tolerance:").grid(row=2, column=2, sticky="e", padx=6, pady=4)
        self.tol_var = tk.StringVar(value="")
        ttk.Entry(cfg_frame, textvariable=self.tol_var, width=10).grid(row=2, column=3, sticky="w", padx=6, pady=4)

        ttk.Label(cfg_frame, text="STEP Schema:").grid(row=2, column=4, sticky="e", padx=6, pady=4)
        self.schema_var = tk.StringVar(value="")
        ttk.Combobox(cfg_frame, textvariable=self.schema_var, values=["", "AP203", "AP214", "AP242"], width=10).grid(
            row=2, column=5, sticky="w", padx=6, pady=4
        )

        ttk.Label(cfg_frame, text="Extra args:").grid(row=3, column=0, sticky="w", padx=6, pady=4)
        self.extra_var = tk.StringVar(value="")
        ttk.Entry(cfg_frame, textvariable=self.extra_var).grid(row=3, column=1, columnspan=5, sticky="ew", padx=6, pady=4)

        cfg_frame.columnconfigure(1, weight=1)
        cfg_frame.columnconfigure(3, weight=1)

        # --- Output & Collision Options ---
        out_frame = ttk.LabelFrame(self.root, text="Output & Collision Handling")
        out_frame.pack(fill="x", **pad)

        ttk.Label(out_frame, text="Destination folder:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.dest_var = tk.StringVar(value=str(Path.cwd() / "output_step"))
        ttk.Entry(out_frame, textvariable=self.dest_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(out_frame, text="Browse…", command=self._browse_dest).grid(row=0, column=2, padx=6, pady=4)

        ttk.Label(out_frame, text="If file exists:").grid(row=0, column=3, sticky="e", padx=6, pady=4)
        self.collision_var = tk.StringVar(value="Ask")
        ttk.Combobox(
            out_frame,
            textvariable=self.collision_var,
            values=["Ask", "Auto-increment", "Overwrite", "Skip"],
            state="readonly",
            width=15,
        ).grid(row=0, column=4, padx=6, pady=4)

        out_frame.columnconfigure(1, weight=1)

        # --- Drop Zone & Queue Controls ---
        drop_text = (
            "Drag and drop .stl / .step / .3mf files here\n(or use 'Add Files…' below)"
            if HAS_DND
            else "Install 'tkinterdnd2' for drag-and-drop\n(Use 'Add Files…' below for standard Windows file selection)"
        )
        self.drop_label = ttk.Label(
            self.root,
            text=drop_text,
            anchor="center",
            relief="groove",
            padding=14,
        )
        self.drop_label.pack(fill="x", **pad)

        if HAS_DND:
            self.drop_label.drop_target_register(DND_FILES)
            self.drop_label.dnd_bind("<<Drop>>", self._on_drop)

        btn_bar = ttk.Frame(self.root)
        btn_bar.pack(fill="x", padx=8, pady=2)
        ttk.Button(btn_bar, text="Add Files…", command=self._add_files).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="Remove Selected", command=self._remove_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btn_bar, text="Clear All", command=self._clear_files).pack(side="left")

        self.cancel_btn = ttk.Button(btn_bar, text="Cancel", command=self._cancel_batch, state="disabled")
        self.cancel_btn.pack(side="right", padx=(6, 0))
        self.run_btn = ttk.Button(btn_bar, text="Run Batch & Generate Reports", command=self._start_batch)
        self.run_btn.pack(side="right")

        # --- Progress Bar ---
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress = ttk.Progressbar(self.root, variable=self.progress_var, maximum=100)
        self.progress.pack(fill="x", padx=8, pady=4)

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self.root, textvariable=self.status_var).pack(anchor="w", padx=10)

        # --- Queue / Results Table ---
        table_frame = ttk.Frame(self.root)
        table_frame.pack(fill="both", expand=True, **pad)

        cols = ("file", "status", "time_s", "in_kb", "out_kb", "exit", "note")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="extended")
        headings = {
            "file": ("Input File", 230),
            "status": ("Status", 95),
            "time_s": ("Time (s)", 75),
            "in_kb": ("In (KB)", 75),
            "out_kb": ("Out (KB)", 75),
            "exit": ("Exit", 55),
            "note": ("Output / Error Snippet", 320),
        }
        for col, (label, width) in headings.items():
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w" if col in ("file", "note") else "center")

        y_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=y_scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        y_scroll.pack(side="right", fill="y")

    # -------------------------------------------------------------------------
    # UI Handlers
    # -------------------------------------------------------------------------
    def _browse_cwd(self):
        d = filedialog.askdirectory(title="Select Working Directory (STL-to-STEP repo)")
        if d:
            self.cwd_var.set(d)

    def _browse_dest(self):
        d = filedialog.askdirectory(title="Select Output Destination Folder")
        if d:
            self.dest_var.set(d)

    def _on_drop(self, event):
        paths = parse_dnd_paths(event.data)
        self._enqueue_paths(paths)

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select Input File(s)",
            filetypes=[("Mesh/CAD inputs", "*.stl *.step *.stp *.3mf"),
                       ("STL files", "*.stl"),
                       ("STEP files", "*.step *.stp"),
                       ("3MF files", "*.3mf"),
                       ("All files", "*.*")],
        )
        self._enqueue_paths(list(paths))

    def _enqueue_paths(self, raw_paths: list[str]):
        existing = {p.resolve() for p in self.files}
        added = 0
        for rp in raw_paths:
            p = Path(rp)
            if p.is_file() and p.resolve() not in existing:
                self.files.append(p)
                existing.add(p.resolve())
                size_kb = round(p.stat().st_size / 1024, 1)
                self.tree.insert("", "end", iid=str(p.resolve()), values=(p.name, "Queued", "-", size_kb, "-", "-", ""))
                added += 1
        self.status_var.set(f"Queued {len(self.files)} file(s) ({added} added).")

    def _remove_selected(self):
        selected = set(self.tree.selection())
        if not selected:
            return
        self.files = [p for p in self.files if str(p.resolve()) not in selected]
        for iid in selected:
            self.tree.delete(iid)
        self.status_var.set(f"Queued {len(self.files)} file(s).")

    def _clear_files(self):
        self.files.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.progress_var.set(0.0)
        self.status_var.set("Queue cleared.")

    def _ask_collision(self, target: Path) -> str:
        """Thread-safe prompt for overwrite / increment / skip."""
        result = {"action": "increment"}
        evt = threading.Event()

        def prompt():
            ans = messagebox.askyesnocancel(
                "Output File Exists",
                f"'{target.name}' already exists.\n\n"
                "Yes = Overwrite\n"
                "No = Auto-increment name\n"
                "Cancel = Skip file",
            )
            if ans is True:
                result["action"] = "overwrite"
            elif ans is False:
                result["action"] = "increment"
            else:
                result["action"] = "skip"
            evt.set()

        self.root.after(0, prompt)
        evt.wait()
        return result["action"]

    # -------------------------------------------------------------------------
    # Batch Runner
    # -------------------------------------------------------------------------
    def _start_batch(self):
        if not self.files:
            messagebox.showinfo("No Files", "Add or drop at least one file first.")
            return
        dest = Path(self.dest_var.get().strip())
        if not dest:
            messagebox.showwarning("Missing Destination", "Please select a destination folder.")
            return
        dest.mkdir(parents=True, exist_ok=True)

        self.stop_event.clear()
        self.run_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.progress_var.set(0.0)

        self.worker_thread = threading.Thread(target=self._run_worker, args=(dest,), daemon=True)
        self.worker_thread.start()

    def _cancel_batch(self):
        self.stop_event.set()
        if self.active_proc and self.active_proc.poll() is None:
            try:
                self.active_proc.terminate()
            except OSError:
                pass
        self.status_var.set("Cancelling...")

    def _build_command(self, in_path: Path, out_path: Path) -> str:
        tmpl = self.cmd_var.get().strip()
        cmd = tmpl.format(
            input=str(in_path),
            output=str(out_path),
            units=self.units_var.get().strip(),
            tolerance=self.tol_var.get().strip(),
            schema=self.schema_var.get().strip(),
            extra=self.extra_var.get().strip(),
        )
        # If placeholders weren't used in the template, append extra args cleanly
        extra = self.extra_var.get().strip()
        if extra and "{extra}" not in tmpl:
            cmd = f"{cmd} {extra}"
        return cmd

    def _run_worker(self, dest: Path):
        results = []
        total = len(self.files)
        cwd = self.cwd_var.get().strip() or None
        collision_mode = self.collision_var.get()
        batch_start = time.perf_counter()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        for idx, in_path in enumerate(list(self.files), start=1):
            if self.stop_event.is_set():
                break

            iid = str(in_path.resolve())
            out_path = dest / f"{in_path.stem}.step"

            if out_path.exists():
                action = collision_mode.lower()
                if action == "ask":
                    action = self._ask_collision(out_path)
                if action == "skip":
                    rec = {
                        "input_file": str(in_path),
                        "output_file": str(out_path),
                        "status": "SKIPPED",
                        "duration_s": 0.0,
                        "input_bytes": in_path.stat().st_size,
                        "output_bytes": 0,
                        "exit_code": None,
                        "stderr_snippet": "Skipped due to existing file",
                    }
                    results.append(rec)
                    self._update_row(iid, "Skipped", "0.00", "-", "-", "File exists")
                    self._update_progress(idx, total)
                    continue
                elif action in ("auto-increment", "increment"):
                    out_path = unique_output_path(dest, in_path.stem, ".step")

            self._update_row(iid, "Running…", "-", "-", "-", "")
            cmd_str = self._build_command(in_path, out_path)
            t0 = time.perf_counter()
            exit_code = None
            stderr_text = ""

            try:
                # posix=True on every platform: the command template quotes
                # the paths, and posix-mode shlex strips those quotes (Windows
                # backslash paths survive inside double quotes).  posix=False
                # would keep the quote characters in argv, which Windows'
                # subprocess list2cmdline then double-escapes.
                args = shlex.split(cmd_str, posix=True)
                self.active_proc = subprocess.Popen(
                    args,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                _, stderr_text = self.active_proc.communicate()
                exit_code = self.active_proc.returncode
            except Exception as exc:
                stderr_text = str(exc)
                exit_code = -1
            finally:
                self.active_proc = None

            elapsed = round(time.perf_counter() - t0, 3)
            in_bytes = in_path.stat().st_size if in_path.exists() else 0
            out_bytes = out_path.stat().st_size if out_path.exists() else 0
            stderr_snippet = " ".join(stderr_text.strip().split())[:240]

            if self.stop_event.is_set():
                status = "CANCELLED"
            elif exit_code == 0:
                status = "OK"
            else:
                status = "ERROR"

            results.append({
                "input_file": str(in_path),
                "output_file": str(out_path),
                "status": status,
                "duration_s": elapsed,
                "input_bytes": in_bytes,
                "output_bytes": out_bytes,
                "exit_code": exit_code,
                "stderr_snippet": stderr_snippet,
            })

            note = out_path.name if status == "OK" else stderr_snippet
            self._update_row(
                iid,
                status,
                f"{elapsed:.2f}",
                f"{round(out_bytes / 1024, 1)}" if out_bytes else "-",
                str(exit_code),
                note,
            )
            self._update_progress(idx, total)

        total_elapsed = round(time.perf_counter() - batch_start, 3)
        report_paths = self._write_reports(dest, stamp, results, total_elapsed)

        def finish():
            self.run_btn.config(state="normal")
            self.cancel_btn.config(state="disabled")
            ok_count = sum(1 for r in results if r["status"] == "OK")
            err_count = sum(1 for r in results if r["status"] == "ERROR")
            self.status_var.set(
                f"Done in {total_elapsed:.2f}s — OK: {ok_count}, Error: {err_count}. Reports saved to {dest}"
            )
            messagebox.showinfo(
                "Batch Complete",
                f"Processed {len(results)} file(s) in {total_elapsed:.2f}s.\n\n"
                f"Reports saved:\n" + "\n".join(str(p.name) for p in report_paths),
            )

        self.root.after(0, finish)

    def _update_row(self, iid: str, status: str, time_s: str, out_kb: str, exit_code: str, note: str):
        def _do():
            if self.tree.exists(iid):
                vals = list(self.tree.item(iid, "values"))
                vals[1] = status
                vals[2] = time_s
                vals[4] = out_kb
                vals[5] = exit_code
                vals[6] = note
                self.tree.item(iid, values=vals)
        self.root.after(0, _do)

    def _update_progress(self, done: int, total: int):
        pct = (done / total) * 100 if total else 0
        self.root.after(0, lambda: self.progress_var.set(pct))

    def _write_reports(self, dest: Path, stamp: str, results: list[dict], total_elapsed: float) -> list[Path]:
        base = dest / f"conversion_report_{stamp}"
        csv_path = base.with_suffix(".csv")
        json_path = base.with_suffix(".json")
        md_path = base.with_suffix(".md")

        # CSV
        fields = [
            "input_file", "output_file", "status", "duration_s",
            "input_bytes", "output_bytes", "exit_code", "stderr_snippet",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(results)

        # JSON
        payload = {
            "timestamp": stamp,
            "total_files": len(results),
            "total_duration_s": total_elapsed,
            "command_template": self.cmd_var.get().strip(),
            "results": results,
        }
        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

        # Markdown
        lines = [
            f"# STL-to-STEP Conversion Report ({stamp})",
            "",
            f"- **Command:** `{self.cmd_var.get().strip()}`",
            f"- **Total Files:** {len(results)}",
            f"- **Total Time:** {total_elapsed:.3f}s",
            "",
            "| File | Status | Time (s) | In (B) | Out (B) | Exit | Note |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :--- |",
        ]
        for r in results:
            name = Path(r["input_file"]).name
            note = (r["stderr_snippet"] or Path(r["output_file"]).name).replace("|", "/")
            lines.append(
                f"| {name} | {r['status']} | {r['duration_s']} | {r['input_bytes']} | "
                f"{r['output_bytes']} | {r['exit_code']} | {note} |"
            )
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return [csv_path, json_path, md_path]


def main():
    root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
    STLToSTEPGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
