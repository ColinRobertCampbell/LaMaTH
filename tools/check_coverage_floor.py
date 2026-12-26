"""Coverage ratchet: the floor in .coverage-floor may only rise.

Usage:  python tools/check_coverage_floor.py coverage.xml          # check
        python tools/check_coverage_floor.py coverage.xml --set    # write the floor

Fails when:
  * measured line coverage is below .coverage-floor, or
  * (on a pull request) .coverage-floor is lower than on the base branch.

To raise the floor, run `pytest --cov=calcbook --cov-report=xml`, then run this tool
with --set: it writes the measured percentage, rounded DOWN to one decimal place,
into .coverage-floor (refusing to lower an existing valid floor).
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FLOOR_FILE = Path(".coverage-floor")


def measured(xml_path: str) -> float:
    return float(ET.parse(xml_path).getroot().attrib["line-rate"]) * 100.0


def read_floor(text: str) -> float:
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return float(line)
    raise ValueError("no numeric floor found")


def base_floor(base_ref: str) -> float | None:
    if not base_ref:
        return None
    out = subprocess.run(
        ["git", "show", f"origin/{base_ref}:{FLOOR_FILE.as_posix()}"],
        capture_output=True,
        text=True,
    )
    return read_floor(out.stdout) if out.returncode == 0 else None


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if a != "--set"]
    do_set = "--set" in argv[1:]
    if len(args) != 1:
        print(__doc__)
        return 2
    cov = measured(args[0])
    suggested = math.floor(cov * 10) / 10
    print(f"coverage {cov:.2f}%")
    try:
        floor = read_floor(FLOOR_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        floor = None
    if do_set:
        if floor is not None and suggested < floor:
            print(f"REFUSED: {suggested:.1f}% would lower the floor from {floor:.1f}%")
            return 1
        FLOOR_FILE.write_text(
            "# Line coverage floor (percent). May only rise; see tools/check_coverage_floor.py.\n"
            f"{suggested:.1f}\n",
            encoding="utf-8",
        )
        print(f"floor set to {suggested:.1f}%")
        return 0
    if floor is None:
        print(f"FAIL: {FLOOR_FILE} is missing or has no number. Run with --set to write {suggested:.1f}")
        return 1
    print(f"floor {floor:.1f}%")
    ok = True
    if floor == 0.0:
        print("WARNING: floor is 0 (bootstrap). Run with --set to write", f"{suggested:.1f}")
    if cov + 1e-9 < floor:
        print(f"FAIL: coverage {cov:.2f}% is below the floor {floor:.1f}%")
        ok = False
    prev = base_floor(os.environ.get("BASE_REF", ""))
    if prev is not None and floor + 1e-9 < prev:
        print(f"FAIL: floor lowered from {prev:.1f}% to {floor:.1f}% (it may only rise)")
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
