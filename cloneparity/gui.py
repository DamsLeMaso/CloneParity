"""Optional local Tk interface; only read-only diagnostics run here."""
from __future__ import annotations

import json
import queue
import threading
from pathlib import Path

from .engine import UsageError
from .report import clean_text
from .workflow import _redact, compare, doctor


def launch(repo="."):
    try:
        import tkinter as tk
        from tkinter import filedialog, ttk
    except ImportError as exc:
        raise UsageError("Tkinter is not installed; use cloneparity doctor or compare") from exc
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise UsageError("Cannot open a graphical display; use cloneparity doctor or compare") from exc

    root.title("CloneParity - guided diagnostics")
    root.geometry("900x650")
    frame = ttk.Frame(root, padding=12)
    frame.pack(fill="both", expand=True)
    left = tk.StringVar(value=str(Path(repo).absolute()))
    right = tk.StringVar()
    status = tk.StringVar(value="Read-only diagnostics. No build or test will run.")
    done = queue.Queue()

    def browse(variable):
        folder = filedialog.askdirectory(parent=root)
        if folder:
            variable.set(folder)

    for row, (label, variable) in enumerate((("Repository", left), ("Compare with", right))):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=variable).grid(row=row, column=1, sticky="ew", padx=8)
        ttk.Button(frame, text="Browse", command=lambda v=variable: browse(v)).grid(row=row, column=2)
    buttons = ttk.Frame(frame)
    buttons.grid(row=2, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Label(frame, textvariable=status, wraplength=800).grid(row=3, column=0, columnspan=3, sticky="w")
    output = tk.Text(frame, wrap="word")
    scroll = ttk.Scrollbar(frame, orient="vertical", command=output.yview)
    output.configure(yscrollcommand=scroll.set)
    output.grid(row=4, column=0, columnspan=2, sticky="nsew", pady=8)
    scroll.grid(row=4, column=2, sticky="ns")
    frame.columnconfigure(1, weight=1)
    frame.rowconfigure(4, weight=1)

    def start(kind):
        a, b = left.get().strip(), right.get().strip()
        if not a or (kind == "compare" and not b):
            status.set("Select the required repository paths.")
            return
        for button in (doctor_button, compare_button):
            button.configure(state="disabled")
        status.set("Reading repository metadata...")
        def worker():
            try:
                result = doctor(a) if kind == "doctor" else compare(a, b)
                done.put((True, json.dumps(_redact(result), indent=2, ensure_ascii=True)))
            except Exception as exc:
                done.put((False, clean_text(f"{type(exc).__name__}: {exc}")))
        threading.Thread(target=worker, daemon=True).start()

    def poll():
        try:
            ok, result = done.get_nowait()
        except queue.Empty:
            pass
        else:
            output.delete("1.0", "end")
            output.insert("1.0", result)
            status.set("Report complete. No project command ran." if ok else "Diagnostic failed.")
            for button in (doctor_button, compare_button):
                button.configure(state="normal")
        root.after(100, poll)

    doctor_button = ttk.Button(buttons, text="Inspect repository", command=lambda: start("doctor"))
    compare_button = ttk.Button(buttons, text="Compare worktrees", command=lambda: start("compare"))
    doctor_button.pack(side="left", padx=(0, 8))
    compare_button.pack(side="left")
    root.after(100, poll)
    root.mainloop()
    return 0
