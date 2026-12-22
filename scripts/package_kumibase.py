"""Build and verify the allowlisted standalone distribution without a build environment."""

import argparse
import base64
import gzip
import hashlib
import io
import tarfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

VERSION = "0.1.1"
DIST = f"kumibase-{VERSION}"
INFO = f"{DIST}.dist-info"
MODULES = ("__init__", "cli", "compiler", "documents", "formula", "intake", "models", "store", "api_service", "server")
ASSETS = ("index.html", "app.js", "styles.css", "public_form.html")
DOCS = ("LICENSE", "README.md", "CHANGELOG.md", "SECURITY.md")


def _wheel(path, files):
    records = []
    for name, data in sorted(files.items()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        records.append(f"{name},sha256={digest},{len(data)}\n")
    records.append(f"{INFO}/RECORD,,\n")
    files[f"{INFO}/RECORD"] = "".join(records).encode()
    with ZipFile(path, "w") as archive:
        for name, content in sorted(files.items()):
            entry = ZipInfo(name)
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, content, compress_type=ZIP_DEFLATED)
    with ZipFile(path) as archive:
        if archive.namelist() != sorted(files) or any(archive.read(k) != v for k, v in files.items()):
            raise ValueError("Wheel verification failed")


def _sdist(path, files):
    with gzip.GzipFile(path, "wb", mtime=0) as stream, tarfile.open(fileobj=stream, mode="w") as archive:
        for name, content in sorted(files.items()):
            entry = tarfile.TarInfo(f"{DIST}/{name}")
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    with tarfile.open(path) as archive:
        expected = {f"{DIST}/{k}": v for k, v in files.items()}
        if archive.getnames() != sorted(expected) or any(archive.extractfile(k).read() != v for k, v in expected.items()):
            raise ValueError("Source archive verification failed")


def build(output_dir: Path, root: Path | None = None):
    root = root or Path(__file__).resolve().parents[1]
    kit = root / "packages" / "kumibase"
    if not kit.is_dir():
        kit = root
    docs = {name: (kit / name).read_bytes() for name in DOCS}
    paths = [f"kumibase/{name}.py" for name in MODULES] + [f"kumibase/ui/{name}" for name in ASSETS]
    package = {name: (root / name).read_bytes() for name in paths}
    for template in ("github_ci.yml", "github_release_pypi.yml"):
        package[f"kumibase/templates/{template}"] = (kit / "templates" / template).read_bytes()
    metadata = f"""Metadata-Version: 2.4
Name: kumibase
Version: {VERSION}
Summary: Offline Japanese business apps, CSV migration and approval workflows
Author-email: Algomix Inc. <support@algomix.jp>
Project-URL: Homepage, https://kumibase.algomixai.com/
Project-URL: Repository, https://github.com/algomix-ai/kumibase
Project-URL: Issues, https://github.com/algomix-ai/kumibase/issues
Requires-Python: >=3.10
License-Expression: MIT
License-File: LICENSE
Description-Content-Type: text/markdown

""".encode() + docs["README.md"]
    output_dir.mkdir(parents=True, exist_ok=True)
    wheel = output_dir / f"{DIST}-py3-none-any.whl"
    source = output_dir / f"{DIST}.tar.gz"
    _wheel(wheel, {
        **package,
        **{f"{INFO}/{name}": data for name, data in docs.items() if name != "LICENSE"},
        f"{INFO}/licenses/LICENSE": docs["LICENSE"],
        f"{INFO}/METADATA": metadata,
        f"{INFO}/WHEEL": b"Wheel-Version: 1.0\nGenerator: package_kumibase.py\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{INFO}/entry_points.txt": b"[console_scripts]\nkumibase = kumibase.cli:main\n",
    })
    _sdist(source, {**package, **docs, "pyproject.toml": (kit / "pyproject.toml").read_bytes(), "PKG-INFO": metadata})
    return wheel, source


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("dist/kumibase"))
    for artifact in build(parser.parse_args().output_dir):
        print(artifact)
