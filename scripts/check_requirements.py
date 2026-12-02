#!/usr/bin/env python3
"""Checks that every third-party module the code really imports is declared in requirements.txt / requirements-optional.txt /
pyproject.toml (and that those files agree). Standard library only. Exit 1 when something is missing."""
from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {".git", "__pycache__", "selftest_work", ".backup", "runtime", "temp", "logs", "recordings", "models", "node_modules"}
DIST = {"websocket": "websocket-client", "yt_dlp": "yt-dlp", "PIL": "pillow", "cv2": "opencv-python", "tkinterdnd2": "tkinterdnd2"}


def norm(n: str) -> str:
    return re.sub(r"[-_.]+", "-", n.lower())


def parse_req(path: Path) -> set[str]:
    out = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                out.add(norm(re.split(r"[\[<>=!~; ]", line, 1)[0]))
    return out


def parse_pyproject() -> set[str]:
    p = ROOT / "pyproject.toml"
    out = set()
    if p.exists():
        for m in re.finditer(r'"([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*(?:[<>=!~][^"]*)?"', p.read_text(encoding="utf-8")):
            out.add(norm(m.group(1)))
    return out


def main() -> int:
    std = set(sys.stdlib_module_names)
    local = {p.name for p in ROOT.iterdir() if p.is_dir()} | {p.stem for p in ROOT.glob("*.py")}
    used: dict[str, list[str]] = {}
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in SKIP and not d.startswith(".venv")]
        for fn in fns:
            if not fn.endswith(".py"):
                continue
            f = Path(dp, fn)
            try:
                tree = ast.parse(f.read_text(encoding="utf-8"))
            except SyntaxError as e:
                print(f"SYNTAX ERROR in {f.relative_to(ROOT)}: {e}")
                return 1
            for n in ast.walk(tree):
                names = []
                if isinstance(n, ast.Import):
                    names = [a.name.split(".")[0] for a in n.names]
                elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                    names = [n.module.split(".")[0]]
                for m in names:
                    if m not in std and m not in local:
                        used.setdefault(m, []).append(f"{f.relative_to(ROOT).as_posix()}:{n.lineno}")
    req, opt, pyp = parse_req(ROOT / "requirements.txt"), parse_req(ROOT / "requirements-optional.txt"), parse_pyproject()
    declared = req | opt | pyp
    bad = 0
    print("Third-party modules imported by the code:")
    for m, where in sorted(used.items()):
        d = norm(DIST.get(m, m))
        ok = d in declared
        bad += 0 if ok else 1
        print(f"  {'OK     ' if ok else 'MISSING'} {m:<14} -> {d:<18} e.g. {where[0]}")
    for extra in ("yt-dlp", "streamlink"):
        if extra not in declared:
            print(f"  MISSING {extra} (used as a program, not imported)")
            bad += 1
    if pyp and ((req | opt) - pyp):
        print(f"  NOTE: in the requirements files but not in pyproject.toml: {sorted((req | opt) - pyp)}")
    print("\nOK: every import is declared." if not bad else f"\n{bad} problem(s): add the missing packages to requirements.txt and pyproject.toml.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
