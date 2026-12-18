"""Build the portable Python installer and, on Windows, Inno Setup."""

import hashlib
import os
import subprocess
import sys
import tomllib
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parents[1]
version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))[
    "project"
]["version"]
stage = root / "build/installer"
out = root / "dist/installer"
stage.mkdir(parents=True, exist_ok=True)
out.mkdir(parents=True, exist_ok=True)
wheel = f"empremote-{version}-py3-none-any.whl"
portable = out / f"EmpRemote-Setup-{version}.pyz"


def checksum(path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(
        f"{digest}  {path.name}\n", encoding="ascii"
    )
    print(path, digest)


subprocess.run(["uv", "build", "--wheel", "--out-dir", stage], cwd=root, check=True)
subprocess.run(
    [
        "uv",
        "export",
        "--locked",
        "--no-dev",
        "--no-emit-project",
        "--no-header",
        "--output-file",
        stage / "requirements.txt",
    ],
    cwd=root,
    check=True,
    stdout=subprocess.DEVNULL,
)
with ZipFile(portable, "w", ZIP_DEFLATED) as archive:
    archive.write(root / "packaging/bootstrap.py", "__main__.py")
    archive.write(stage / "requirements.txt", "requirements.txt")
    archive.write(stage / wheel, wheel)
    archive.writestr("app-wheel.txt", wheel)
    package = distribution("platformdirs")
    for file in package.files:
        if (
            file.parts[0] == "platformdirs" and file.suffix == ".py"
        ) or "licenses" in file.parts:
            archive.write(package.locate_file(file), file.as_posix())
checksum(portable)

if sys.platform == "win32":
    compiler = Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe"
    subprocess.run(
        [compiler, "/Q", f"/DVersion={version}", "packaging/installer.iss"],
        cwd=root,
        check=True,
    )
    checksum(out / f"EmpRemote-Windows-x64-Setup-{version}.exe")
