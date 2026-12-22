"""QA report helpers: write the JSON report and run epubcheck when it is available."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import Dict, Optional


def write_report(path: str, qa: Dict) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(qa, fh, indent=2, ensure_ascii=False, sort_keys=False)
        fh.write("\n")


def run_epubcheck(epub_path: str) -> Optional[Dict]:
    """Run epubcheck if it is installed (``epubcheck`` on PATH or ``EPUBCHECK_JAR``).

    Returns None when epubcheck is not available, so callers can report that.
    """
    cmd = None
    if shutil.which("epubcheck"):
        cmd = ["epubcheck"]
    else:
        jar = os.environ.get("EPUBCHECK_JAR")
        if jar and os.path.exists(jar) and shutil.which("java"):
            cmd = ["java", "-jar", jar]
    if cmd is None:
        return None
    proc = subprocess.run(
        cmd + [epub_path], capture_output=True, text=True, timeout=600
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    lines = [ln for ln in output.splitlines() if ln.strip()]
    return {
        "exit_code": proc.returncode,
        "errors": sum(1 for ln in lines if "ERROR" in ln),
        "warnings": sum(1 for ln in lines if "WARNING" in ln),
        "tail": lines[-15:],
    }
