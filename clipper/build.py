"""Put together the folder that people download: the tool, with its own copy of Python for Windows.

Writes build/Jarvis Clips and build/jarvis-clips.zip.
"""

import hashlib
import io
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

PYTHON = "3.13.17"
PYTHON_URL = f"https://api.nuget.org/v3-flatcontainer/python/{PYTHON}/python.{PYTHON}.nupkg"
PYTHON_SHA256 = "dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5"
MSVC_RUNTIME = "msvc-runtime==14.51.36231"  # onnxruntime needs msvcp140.dll, which not every PC has.
HERE = Path(__file__).parent


def main():
    build = HERE / "build"
    shutil.rmtree(build, ignore_errors=True)
    folder = build / "Jarvis Clips"
    python = folder / "app" / "python"
    python.mkdir(parents=True)

    package = urllib.request.urlopen(PYTHON_URL).read()
    if hashlib.sha256(package).hexdigest() != PYTHON_SHA256:
        sys.exit("The Python download is not the expected file.")
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        for item in archive.infolist():
            if item.filename.startswith("tools/") and not item.is_dir():
                target = python / item.filename.removeprefix("tools/")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(item))

    packages = python / "Lib" / "site-packages"
    shutil.rmtree(packages, ignore_errors=True)  # Only pip, which is not needed here.
    pip = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-compile",
           "--platform", "win_amd64", "--python-version", "3.13", "--only-binary", ":all:"]
    subprocess.run([*pip, "--target", packages, "-r", HERE / "requirements.txt"], check=True)
    runtime = build / "runtime"
    subprocess.run([*pip, "--no-deps", "--target", runtime, MSVC_RUNTIME], check=True)
    for library in runtime.rglob("*.dll"):
        if not (python / library.name).exists():
            shutil.copy(library, python)
    shutil.rmtree(runtime)

    for name in ("make_clips.py", "fix_clips.py", "join_clips.py", "save_voices.py", "jarvis_clip.onnx", "jarvis_length.onnx"):
        shutil.copy(HERE / name, folder / "app")
    for name in ("Make clips.bat", "Fix clips.bat", "Join clips.bat", "Save voices.bat", "READ ME.txt"):
        text = (HERE / name).read_text(encoding="utf-8")
        (folder / name).write_text(text, encoding="utf-8", newline="\r\n")
    shutil.make_archive(build / "jarvis-clips", "zip", build, folder.name)


if __name__ == "__main__":
    main()
