from __future__ import annotations

import dis
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
APP_NAME = "LifeControl"
ICON_SOURCE = ROOT / "icon-source.png"
ICON_PNG = ROOT / "icon.png"
ICON_ICO = ROOT / "icon.ico"


def run(*args: str) -> None:
    subprocess.run(list(args), cwd=ROOT, check=True)


def ensure_pyinstaller() -> None:
    if importlib.util.find_spec("PyInstaller") is not None:
        return
    run(sys.executable, "-m", "pip", "install", "pyinstaller")


def patch_dis_for_python_3100() -> None:
    if sys.version_info[:3] != (3, 10, 0):
        return

    def _unpack_opargs(code):
        extended_arg = 0
        for i in range(0, len(code), 2):
            op = code[i]
            if op >= dis.HAVE_ARGUMENT:
                arg = code[i + 1] | extended_arg
                extended_arg = (arg << 8) if op == dis.EXTENDED_ARG else 0
            else:
                arg = None
                extended_arg = 0
            yield (i, op, arg)

    dis._unpack_opargs = _unpack_opargs


def resolve_source_icon() -> Path:
    if ICON_SOURCE.exists():
        return ICON_SOURCE

    matches = sorted(ROOT.glob("ChatGPT Image*.png"))
    if matches:
        shutil.copy2(matches[0], ICON_SOURCE)
        return ICON_SOURCE

    if ICON_PNG.exists():
        return ICON_PNG

    raise FileNotFoundError(
        "Icon source not found. Put icon-source.png or a matching 'ChatGPT Image*.png' in the project root."
    )


def ensure_icon_files() -> None:
    image = Image.open(resolve_source_icon()).convert("RGBA")
    image.save(ICON_PNG)
    image.save(
        ICON_ICO,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )


def run_pyinstaller(args: list[str]) -> None:
    patch_dis_for_python_3100()
    from PyInstaller.__main__ import run as pyinstaller_run

    pyinstaller_run(args)


def rebuild() -> Path:
    ensure_pyinstaller()
    ensure_icon_files()

    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"
    spec_file = ROOT / f"{APP_NAME}.spec"

    if dist_dir.exists():
        shutil.rmtree(dist_dir)
    if build_dir.exists():
        shutil.rmtree(build_dir)
    if spec_file.exists():
        spec_file.unlink()

    args = [
        "--noconfirm",
        "--clean",
        "--onefile",
        "--console",
        "--name",
        APP_NAME,
        "--icon",
        str(ICON_ICO),
        "--add-data",
        f"{ROOT / 'templates'};templates",
    ]

    static_dir = ROOT / "static"
    if static_dir.exists():
        args.extend(["--add-data", f"{static_dir};static"])

    args.append(str(ROOT / "app.py"))
    run_pyinstaller(args)

    shutil.copy2(ICON_ICO, dist_dir / "icon.ico")
    shutil.copy2(ICON_PNG, dist_dir / "icon.png")
    return dist_dir / f"{APP_NAME}.exe"


if __name__ == "__main__":
    exe_path = rebuild()
    print(exe_path)
