#!/usr/bin/env python3
"""
Secret & personal-data scanner for this project (standard library only).

  python scripts/check_secrets.py            check what Git would PUBLISH (tracked + new, not ignored). Exit 1 when something is found.
  python scripts/check_secrets.py --all      report on EVERY file in the folder (ignored files are marked), nothing is blocked
  python scripts/check_secrets.py --report F also write the full report (file + line number) to F

Severity
  HIGH    real-looking API keys / tokens / private keys / passwords, forbidden files (.env, *.key, cookies, settings.json, logs, media,
          model weights, files > 50 MB) that are about to be published
  MEDIUM  personal absolute paths (C:\\Users\\<you>\\..., E:\\Media\\...), private network addresses, e-mail addresses, personal terms
          from scripts/personal_terms.local.txt (that file itself is git-ignored)
  INFO    harmless install-location examples such as D:\\Tools\\YouTubeRecorder (never blocks)
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".uv_cache", ".uv_python", ".backup", ".tmp"}
# private / heavy folders: never opened file by file (a browser profile alone can hold tens of thousands of files); reported as one line instead
HEAVY_DIRS = {"browser_profile", "runtime", "recordings", "ScreenShots", "screenshots", "models", "selftest_work", "temp", "output", "outputs"}
PROFILE_DIR_NAMES = {"browser_profile", "User Data", "Local Storage", "Session Storage", "IndexedDB", "GPUCache", "Code Cache"}
PROFILE_FILE_NAMES = {"Cookies", "Cookies-journal", "Login Data", "Login Data-journal", "Web Data", "Local State", "Secure Preferences"}
SKIP_PREFIX = (".venv", "venv")
TEXT_MAX = 3_000_000
BIG_FILE = 50 * 1024 * 1024

KEY_RULES = [  # (name, regex)
    ("Google / Gemini API key", r"AIza[0-9A-Za-z_\-]{30,}"),
    ("OpenAI-style secret key", r"\bsk-[A-Za-z0-9_\-]{20,}"),
    ("GitHub token", r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"),
    ("Hugging Face token", r"\bhf_[A-Za-z0-9]{30,}"),
    ("Slack token", r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    ("AWS access key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("Private key block", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("Bearer token", r"(?i)\bauthorization\s*[:=]\s*['\"]?bearer\s+[A-Za-z0-9._\-]{20,}"),
    ("Credentials inside a URL", r"[a-z]+://[^/\s:@]+:[^/\s:@]{3,}@[^/\s]+"),
]
ASSIGN = re.compile(r"""(?ix)\b([A-Za-z0-9_]*(?:api[_-]?key|secret|token|passw(?:or)?d|pwd|credential)[A-Za-z0-9_]*)\s*[:=]\s*(['"])([^'"\n]{8,})\2""")
PLACEHOLDER = re.compile(r"(?i)^(your|<|\$\{|xxx|change|example|placeholder|none|null|true|false|\*+|todo|fake|dummy|test)|your[-_ ]|here>?$")
WIN_PATH = re.compile(r"\b([A-Za-z]):\\{1,2}([A-Za-z0-9_ .\-]+)(?:\\{1,2}[A-Za-z0-9_ .\-]+)*")
SAFE_ROOTS = re.compile(r"(?i)^(Tools|Apps|Program Files|Program Files \(x86\)|ProgramData|Windows|Temp|path)\b")
PRIVATE_IP = re.compile(r"\b(10\.(?:\d{1,3}\.){2}\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b")
SAFE_IPS = {"10.255.255.255"}
EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
SAFE_EMAIL = re.compile(r"(?i)(noreply|no-reply|example\.(com|org)|users\.noreply\.github\.com)")

FORBIDDEN_NAMES = [".env", ".env.*", "*.key", "*.pem", "*.pfx", "*.p12", "credentials.json", "client_secret*.json", "token.json",
                   "cookies*.txt", "*cookies*.json", "id_rsa*", "id_ed25519*", "secrets.*", "config.local.json", "*.local.json",
                   "settings.json", "hw_cache.json", "browser_cache.json", "*.local.txt", "PRIVATE_*"]
ALLOWED_NAMES = {".env.example"}
FORBIDDEN_DIRS = ("logs/", "recordings/", "models/", "selftest_work/", "temp/", "output/", "outputs/", "screenshots/", ".backup/", "runtime/", "_work/")
KEEP_FILES = {".gitkeep"}
BAD_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4a", ".m4s", ".mp3", ".wav", ".flac", ".ogg", ".opus", ".aac", ".flv",
           ".safetensors", ".pt", ".pth", ".onnx", ".ckpt", ".bin", ".gguf", ".h5", ".pb", ".task", ".tflite", ".zip", ".7z", ".rar", ".log"}
BINARY_EXT = BAD_EXT | {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pyc", ".exe", ".dll", ".pdf", ".woff", ".woff2", ".ttf"}


def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")


def have_repo() -> bool:
    try:
        return git("rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
    except FileNotFoundError:
        return False


def publishable_files() -> list[str]:
    """Everything `git add -A` would put into the next commit: tracked files + untracked files that are not ignored."""
    out = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout
    return sorted({f for f in out.split("\0") if f and (ROOT / f).is_file()})


def all_files() -> tuple[list[str], list[str]]:
    """(files, heavy folders that were not opened)"""
    res, heavy = [], []
    for dp, dns, fns in os.walk(ROOT):
        keep = []
        for d in dns:
            if d in SKIP_DIRS or d.startswith(SKIP_PREFIX):
                continue
            if d in HEAVY_DIRS and Path(dp) == ROOT:
                heavy.append(d + "/")
                continue
            keep.append(d)
        dns[:] = keep
        for fn in fns:
            res.append(Path(dp, fn).relative_to(ROOT).as_posix())
    return sorted(res), sorted(heavy)


def ignored_set(paths: list[str]) -> set[str]:
    """ONE git process for all files (a process per file took minutes on Windows)."""
    if not paths or not have_repo():
        return set()
    r = subprocess.run(["git", "check-ignore", "--no-index", "--stdin", "-z"], cwd=ROOT, input="\0".join(paths) + "\0",
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return {x for x in r.stdout.split("\0") if x}


def personal_terms() -> list[str]:
    f = ROOT / "scripts" / "personal_terms.local.txt"
    if not f.exists():
        return []
    return [l.strip() for l in f.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip() and not l.startswith("#")]


def mask(s: str) -> str:
    s = s.strip()
    return s[:4] + "*" * min(12, max(0, len(s) - 4)) if len(s) > 8 else "****"


def scan_name(path: str) -> list[tuple]:
    f = []
    name = path.rsplit("/", 1)[-1]
    if name in KEEP_FILES or name in ALLOWED_NAMES:
        return f
    parts = path.split("/")
    if any(x in PROFILE_DIR_NAMES for x in parts[:-1]) or name in PROFILE_FILE_NAMES:
        f.append(("HIGH", "browser profile data (sign-in cookies!) would be published", path, 0, name))
        return f
    if any(path.startswith(d) or ("/" + d) in path for d in FORBIDDEN_DIRS):
        f.append(("HIGH", "private / runtime folder would be published", path, 0, "this folder must stay local"))
    for pat in FORBIDDEN_NAMES:
        if fnmatch.fnmatch(name, pat):
            f.append(("HIGH", "private file name would be published", path, 0, name))
            break
    ext = os.path.splitext(name)[1].lower()
    if ext in BAD_EXT and not f:
        f.append(("HIGH", "media / model weight / archive / log file would be published", path, 0, name))
    try:
        if (ROOT / path).stat().st_size > BIG_FILE:
            f.append(("HIGH", "file larger than 50 MB (GitHub limit is 100 MB)", path, 0, f"{(ROOT / path).stat().st_size // 1048576} MB"))
    except OSError:
        pass
    return f


def scan_text(path: str, terms: list[str]) -> list[tuple]:
    if path == "scripts/check_secrets.py":      # this file contains the patterns it searches for
        return []
    p = ROOT / path
    ext = os.path.splitext(path)[1].lower()
    if ext in BINARY_EXT:
        return []
    try:
        if p.stat().st_size > TEXT_MAX:
            return []
        data = p.read_bytes()
    except OSError:
        return []
    if b"\0" in data[:4096]:
        return []
    text = data.decode("utf-8", errors="replace")
    findings = []
    lowterms = [(t, t.lower()) for t in terms]
    for n, line in enumerate(text.splitlines(), 1):
        if "check_secrets: ignore" in line:
            continue
        for name, rx in KEY_RULES:
            m = re.search(rx, line)
            if m:
                findings.append(("HIGH", name, path, n, mask(m.group(0))))
        m = ASSIGN.search(line)
        if m and not PLACEHOLDER.search(m.group(3)) and not m.group(3).startswith(("os.environ", "getenv")):
            findings.append(("HIGH", f"hard-coded value for '{m.group(1)}'", path, n, mask(m.group(3))))
        for m in WIN_PATH.finditer(line):
            first = m.group(2).strip()
            sev = "INFO" if SAFE_ROOTS.match(first) else "MEDIUM"
            findings.append((sev, "absolute Windows path", path, n, m.group(0)[:70]))
        for m in PRIVATE_IP.finditer(line):
            if m.group(0) not in SAFE_IPS:
                findings.append(("MEDIUM", "private network address", path, n, m.group(0)))
        for m in EMAIL.finditer(line):
            if not SAFE_EMAIL.search(m.group(0)):
                findings.append(("MEDIUM", "e-mail address", path, n, m.group(0)))
        low = line.lower()
        for t, lt in lowterms:
            if lt in low:
                findings.append(("MEDIUM", f"personal term '{t}'", path, n, line.strip()[:70]))
    return findings


def run(all_mode: bool) -> tuple[list[tuple], int]:
    terms = personal_terms()
    heavy: list[str] = []
    if all_mode:
        files, heavy = all_files()
        ign = ignored_set(files)
    else:
        files, ign = publishable_files(), set()
    findings = []
    for h in heavy:
        findings.append(("IGNORED-HIGH", "private / heavy folder - not opened file by file  [git-ignored: will NOT be published]", h, 0,
                         "browser profile / recordings / models / temp data" if h.startswith("browser_profile") else "runtime data"))
    for f in files:
        ignored = f in ign
        found = scan_name(f)
        try:
            small = (ROOT / f).stat().st_size < 1_000_000
        except OSError:
            small = False
        if not ignored or small:
            found += scan_text(f, terms)
        for fi in found:
            sev, rule, path, n, ex = fi
            if ignored:
                sev, rule = "IGNORED-" + sev, rule + "  [git-ignored: will NOT be published]"
            findings.append((sev, rule, path, n, ex))
    return findings, len(files)


def format_report(findings: list[tuple], n_files: int, all_mode: bool) -> str:
    order = {"HIGH": 0, "MEDIUM": 1, "INFO": 2, "IGNORED-HIGH": 3, "IGNORED-MEDIUM": 4, "IGNORED-INFO": 5}
    lines = [f"Secret / personal-data scan - {'ALL files in the folder' if all_mode else 'files Git would publish'} - {n_files} files checked", ""]
    counts: dict[str, int] = {}
    for f in findings:
        counts[f[0]] = counts.get(f[0], 0) + 1
    lines.append("Totals: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: order.get(kv[0], 9))) or "nothing found"))
    lines.append("")
    last = None
    for sev, rule, path, n, ex in sorted(findings, key=lambda f: (order.get(f[0], 9), f[2], f[3])):
        if sev != last:
            lines += ["", f"== {sev} " + "=" * 60]
            last = sev
        where = f"{path}:{n}" if n else path
        lines.append(f"  {where}  -  {rule}  ->  {ex}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="scan every file in the folder, block nothing")
    ap.add_argument("--report", help="write the full report here")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    findings, n = run(a.all)
    rep = format_report(findings, n, a.all)
    if a.report:
        Path(a.report).write_text(rep + "\n", encoding="utf-8")
    block = [f for f in findings if f[0] in ("HIGH", "MEDIUM")]
    if not a.quiet:
        shown = rep if a.all else format_report([f for f in findings if f[0] != "INFO"], n, a.all)
        print(shown)
    if a.all:
        return 0
    if block:
        print(f"\nBLOCKED: {len(block)} finding(s) must be fixed (or git-ignored) before publishing. Nothing was uploaded.")
        return 1
    print("\nOK: nothing secret or personal found in the files that would be published.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
