"""Builds the two code packages. The same files always give the same bytes."""

import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
SHARED = ROOT / "src" / "claimslab"
# The agent gets only the modules it uses. It has no code for jobs, queues or Cosmos DB.
AGENT_MODULES = ("__init__", "blobs", "contract", "faults", "models", "rules", "telemetry")


def _write(target: Path, files: dict[str, Path]) -> Path:
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            # Windows checkouts can have other line endings, which would change the hash.
            archive.writestr(info, path.read_bytes().replace(b"\r\n", b"\n"))
    return target


def functions_package() -> Path:
    here = ROOT / "functions"
    files = {name: here / name for name in ("function_app.py", "host.json", "requirements.txt")}
    files |= {f"claimslab/{p.name}": p for p in SHARED.glob("*.py")}
    return _write(BUILD / "functions.zip", files)


def agent_package() -> Path:
    here = ROOT / "agent"
    files = {name: here / name for name in ("main.py", "claims_agent.py", "requirements.txt")}
    files |= {f"claimslab/{name}.py": SHARED / f"{name}.py" for name in AGENT_MODULES}
    return _write(BUILD / "agent.zip", files)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    for package in (functions_package(), agent_package()):
        print(f"{package.name}  {package.stat().st_size:,} bytes  {digest(package)[:12]}")
