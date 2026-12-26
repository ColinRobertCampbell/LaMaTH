"""Release gate: fails while THIRD_PARTY_NOTICES is incomplete or absent from the built zip.

    python tools/check_notices.py [dist/release.zip]
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def problems(text: str) -> list[str]:
    out = []
    if "<<UNFILLED" in text:
        out.append("the pyHANEU copyright line has not been filled in")
    if "Redistribution and use in source and binary forms" not in text:
        out.append("the BSD-3-Clause text is missing")
    return out


def main(argv: list[str]) -> int:
    if argv:
        with zipfile.ZipFile(argv[0]) as zf:
            names = [n for n in zf.namelist() if Path(n).name == "THIRD_PARTY_NOTICES"]
            found = ["THIRD_PARTY_NOTICES is not in the archive"] if not names else \
                problems(zf.read(names[0]).decode("utf-8"))
    else:
        found = problems((Path(__file__).parent.parent / "THIRD_PARTY_NOTICES").read_text("utf-8"))
    for item in found:
        print("NOTICES:", item)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
