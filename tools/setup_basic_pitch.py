"""Create .basic_pitch_env: the chart editor's AI tools (Basic Pitch + Demucs).

Basic Pitch supports only Python 3.8-3.11, the GUI venv may be newer, so the
editor runs both AI tools out-of-process from their own Python 3.10
environment.  Run once on the charting PC (no admin rights needed); running
it again only adds what is missing:

    .\\venv\\Scripts\\python.exe tools\\setup_basic_pitch.py

It installs ``uv`` into the current interpreter if missing, lets uv download
a standalone Python 3.10 and installs tools/basic_pitch_requirements.txt.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
ENV_DIR = ROOT / ".basic_pitch_env"
REQUIREMENTS = ROOT / "tools" / "basic_pitch_requirements.txt"
RUNNER = ROOT / "src" / "basic_pitch_runner.py"
PYTHON_VERSION = "3.10"


def env_python():
    if os.name == "nt":
        return ENV_DIR / "Scripts" / "python.exe"
    return ENV_DIR / "bin" / "python"


def run(command):
    print("$", " ".join(str(part) for part in command), flush=True)
    subprocess.run([str(part) for part in command], check=True)


def uv_command():
    found = shutil.which("uv")
    if found:
        return [found]
    if importlib.util.find_spec("uv") is None:
        run([sys.executable, "-m", "pip", "install", "--upgrade", "uv"])
    return [sys.executable, "-m", "uv"]


def main():
    uv = uv_command()
    if not env_python().is_file():
        run(uv + ["venv", "--python", PYTHON_VERSION, "--seed", str(ENV_DIR)])
    run(uv + ["pip", "install", "--python", str(env_python()),
              "-r", str(REQUIREMENTS)])
    run([env_python(), RUNNER, "--selftest"])
    run([env_python(), "-c", "import demucs, torch; print('OK demucs', "
         "demucs.__version__, 'torch', torch.__version__)"])
    print(f"\nKész: {env_python()}\nAz editor AUTO ablakában válaszd a "
          "'Basic Pitch AI hangjegyek' forrást. Az első Demucs-futás letölti a "
          "htdemucs_6s modellt (kb. 50 MB).")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Hiba: {exc}")
