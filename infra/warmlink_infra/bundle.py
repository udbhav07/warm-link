"""Builds the one Lambda code asset every function shares: the warmlink package plus its locked runtime dependencies,
installed for Lambda's arm64 Linux. No Docker needed; uv downloads the matching wheels.
"""

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "infra" / ".build" / "lambda"


def lambda_asset() -> str:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    requirements = OUT.parent / "requirements.txt"
    subprocess.run(
        ["uv", "export", "--frozen", "--no-default-groups", "--no-emit-project", "--no-hashes", "--quiet", "-o", str(requirements)],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [
            "uv", "pip", "install", "--quiet", "--target", str(OUT), "-r", str(requirements),
            "--python-platform", "aarch64-manylinux2014", "--python-version", "3.13", "--only-binary", ":all:",
        ],
        cwd=ROOT,
        check=True,
    )
    shutil.copytree(ROOT / "backend" / "src" / "warmlink", OUT / "warmlink", ignore=shutil.ignore_patterns("__pycache__"))
    return str(OUT)
