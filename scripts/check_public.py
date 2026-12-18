"""Check all staged blobs without printing matched values. Run from the repository root."""

import re
import subprocess
import sys
from pathlib import PurePosixPath


def git(*args):
    return subprocess.check_output(["git", *args])


patterns = {
    "credential": r"(?i)\b(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|xapp-|pk_|AKIA|ASIA|AIza)[\w-]{12,}",
    "private key": r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    "authenticated URL": r"(?i)\w+://[^\s/]+:[^\s/]+@",
    "local path": r"(?i)(?:/(?:Users|home)/|[A-Z]:\\Users\\)[^/\\\s]+",
    "email": r"(?i)[\w.+-]+@[\w.-]+\.[a-z]{2,}\b(?!\.invalid)",
    "bearer value": r"(?i)Bearer\s+[A-Za-z0-9._~-]{16,}",
    "secret literal": r"""(?i)(?:password|api[_-]?key|secret|token)["']?\s*[:=]\s*["'][\w+/=.-]{20,}""",
    "workspace identifier": r"\b[UCDT](?=[A-Z0-9]*\d)[A-Z0-9]{8,}\b",
}

errors = 0
entries = git("ls-files", "--stage", "-z").split(b"\0")[:-1]
for entry in entries:
    meta, raw = entry.split(b"\t", 1)
    mode, oid, stage = meta.decode().split()
    path = PurePosixPath(raw.decode())
    if (
        mode not in ("100644", "100755")
        or stage != "0"
        or set(path.parts) & {"data", "logs", "backups", "screenshots", "node_modules", ".venv"}
        or (path.name.startswith(".env") and str(path) != ".env.example")
        or path.suffix.lower() in {".db", ".sqlite", ".log", ".pem", ".key", ".bak", ".zip", ".pid"}
    ):
        print(f"{path}: review file type or location")
        errors += 1
        continue
    blob = git("cat-file", "blob", oid)
    if b"\0" in blob:
        print(f"{path}: binary file")
        errors += 1
        continue
    content = blob.decode("utf-8").replace("test@example.invalid", "")
    content = re.sub(r"\bU000000000[12]\b", "", content)
    if str(path) == "frontend/pnpm-lock.yaml":
        content = re.sub(r"integrity: sha512-[A-Za-z0-9+/=]{88}(?=})", "", content)
    for category, pattern in patterns.items():
        for match in re.finditer(pattern, content):
            line = content.count("\n", 0, match.start()) + 1
            print(f"{path}:{line}: review {category}")
            errors += 1

print(f"Checked {len(entries)} index entries, {errors} findings")
sys.exit(bool(errors or not entries))
