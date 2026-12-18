"""Verify the current EmpRemote build and extract its release notes."""

import hashlib
import io
import re
import tomllib
from importlib.metadata import version
from pathlib import Path
from zipfile import ZipFile

changelog = Path("CHANGELOG.md").read_text(encoding="utf-8")
v, notes = re.split(
    r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}\s*$", changelog, flags=re.MULTILINE
)[1:3]
project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
assert v == version("empremote") == project["version"]
out = Path("dist/installer")
portable = out / f"EmpRemote-Setup-{v}.pyz"
for path in (out / f"EmpRemote-Windows-x64-Setup-{v}.exe", portable):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    checksum = path.with_name(path.name + ".sha256")
    assert checksum.read_text(encoding="ascii").strip() == f"{digest}  {path.name}"
    print(path.name, digest)

with ZipFile(portable) as archive:
    assert archive.testzip() is None
    data = archive.read(archive.read("app-wheel.txt").decode())
    with ZipFile(io.BytesIO(data)) as wheel:
        assert wheel.testzip() is None
        metadata = wheel.read(f"empremote-{v}.dist-info/METADATA").decode()
        assert f"Version: {v}" in metadata.splitlines()
        for src in Path("src/empremote").glob("*.py"):
            assert wheel.read(f"empremote/{src.name}") == src.read_bytes()

Path("build/release-notes.md").write_text(
    f"Download **EmpRemote-Windows-x64-Setup-{v}.exe** for Windows x64. "
    "Setup downloads Python and dependencies. Google Chrome is required for tracker access.\n\n"
    + notes.strip()
    + "\n",
    encoding="utf-8",
)
