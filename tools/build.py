import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "build"
TEMP = ROOT / ".temp" / "pyi"
NAME = "写字机上位机"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if TEMP.exists():
        shutil.rmtree(TEMP)
    try:
        TEMP.parent.rmdir()
    except OSError:
        pass
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--windowed", "--onedir", "--name", NAME,
        "--distpath", str(TEMP / "dist"),
        "--workpath", str(TEMP / "work"),
        "--specpath", str(TEMP / "work"),
        "--paths", str(ROOT / "src"),
        "--add-data", f"{ROOT / 'src' / 'data'};data",
        "--add-data", f"{ROOT / 'src' / 'serial'};serial",
        "--hidden-import", "serial.tools.list_ports",
        str(ROOT / "src" / "app.py"),
    ]
    if subprocess.run(cmd).returncode != 0:
        return 1
    out = TEMP / "dist" / NAME
    for item in out.iterdir():
        target = BUILD_DIR / item.name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        shutil.move(str(item), str(target))
    shutil.copy2(ROOT / "src" / "settings.json", BUILD_DIR / "settings.json")
    shutil.copy2(ROOT / "doc" / "NOTICE.txt", BUILD_DIR / "NOTICE.txt")
    shutil.rmtree(TEMP)
    try:
        TEMP.parent.rmdir()
    except OSError:
        pass
    print(f"打包完成: {BUILD_DIR / (NAME + '.exe')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
