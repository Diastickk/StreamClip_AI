"""Сборка переносимой версии Windows x64 без активации PowerShell-окружения."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    if sys.platform != "win32":
        raise SystemExit("Собирайте Windows-версию на Windows x64.")
    os.chdir(ROOT)
    env = {
        **os.environ,
        "ELECTRON_CACHE": str(ROOT / ".cache/electron"),
        "electron_config_cache": str(ROOT / ".cache/electron"),
        "ELECTRON_BUILDER_CACHE": str(ROOT / ".cache/electron-builder"),
        "npm_config_cache": str(ROOT / ".cache/npm"),
        "PYINSTALLER_CONFIG_DIR": str(ROOT / ".cache/pyinstaller"),
    }

    def run(*args):
        subprocess.run(args, env=env, check=True)

    python = ROOT / ".venv/Scripts/python.exe"
    if not python.exists():
        run(sys.executable, "-m", "venv", ".venv")
    run(
        python,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--cache-dir",
        ".cache/pip",
        "-r",
        "requirements.lock.txt",
    )
    run("npm.cmd", "ci", "--no-audit", "--no-fund")
    run("node", "node_modules/electron/install.js")
    run(
        python,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--name",
        "streamclip-worker",
        "--distpath",
        "build/worker",
        "--workpath",
        "build/pyi",
        "--specpath",
        "build",
        "--collect-all",
        "ctranslate2",
        "--collect-data",
        "faster_whisper",
        "--collect-data",
        "cv2",
        "--copy-metadata",
        "huggingface_hub",
        "--collect-all",
        "tokenizers",
        "worker.py",
    )
    target = ROOT / "build/media"
    target.mkdir(parents=True, exist_ok=True)
    for binary in ("ffmpeg.exe", "ffprobe.exe"):
        filename = shutil.which(binary)
        if not filename:
            raise SystemExit(f"Добавьте {binary} в PATH для сборки.")
        shutil.copy2(filename, target)
    distribution = Path(shutil.which("ffmpeg.exe")).parent.parent
    for filename in ("LICENSE", "README.txt"):
        if (distribution / filename).is_file():
            shutil.copy2(distribution / filename, target)
    run("npm.cmd", "test")
    run(python, "scripts/package_source.py")
    run("npm.cmd", "run", "pack")


if __name__ == "__main__":
    main()
