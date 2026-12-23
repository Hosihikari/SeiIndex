#!/usr/bin/env python3
"""Exercise build-package-index.py against every supported archive format.

Run from the SeiIndex repository root:

    uv run python scripts/verify-release-action.py

Requires `brotli` and `7z` on PATH (or in the default Windows 7-Zip install
location) because the Brotli tar and Deflate64 zip cases shell out to them.
If a local Seiko build is present, generated indexes are also checked with
`sk index verify --strict`.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "actions" / "sei-release" / "build-package-index.py"
ACTION = ROOT / ".github" / "actions" / "sei-release" / "action.yml"
TEMPLATE = ROOT / ".github" / "templates" / "release-sei.yml"
WORKFLOW = ROOT / ".github" / "workflows" / "validate.yml"
PROJECT = {
    "description": "verification fixture",
    "authors": ["verify"],
    "license": "MIT",
}
OTHER_PROJECT = {
    "description": "a different project",
    "authors": ["other"],
    "license": "Apache-2.0",
}


class VerificationError(Exception):
    pass


def manifest(name: str = "hello", version: str = "1.0.0", rid: str | None = None) -> bytes:
    value = {
        "schemaVersion": 4,
        "name": name,
        "version": version,
        "dependencies": [],
        "prerequisites": [],
        "optionalPeers": [],
        "conflicts": [],
        "artifact": {
            "rid": rid,
            "dependencies": [],
            "prerequisites": [],
            "optionalPeers": [],
            "conflicts": [],
            "layout": "root",
        },
    }
    return json.dumps(value, indent=2).encode()


def tar_file(
    manifest_bytes: bytes,
    extra: list[tuple[str, bytes, tarfile.TarInfo]] | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        info = tarfile.TarInfo("sei.json")
        info.size = len(manifest_bytes)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(manifest_bytes))
        for _, data, extra_info in extra or []:
            extra_info.size = len(data)
            extra_info.mode = 0o644
            archive.addfile(extra_info, io.BytesIO(data))
    return buffer.getvalue()


def compress_tar(raw: bytes, compression: str) -> bytes:
    if compression == "deflate":
        compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
        return compressor.compress(raw) + compressor.flush()
    if compression == "zlib":
        return zlib.compress(raw, 9)
    if compression == "gzip":
        return gzip.compress(raw, compresslevel=9)
    if compression == "brotli":
        proc = subprocess.run(
            ["brotli", "-c"],
            input=raw,
            capture_output=True,
            check=True,
        )
        return proc.stdout
    raise ValueError(compression)


def zip_file(manifest_bytes: bytes, compression: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        info = zipfile.ZipInfo("sei.json")
        info.compress_type = compression
        info.external_attr = 0o644 << 16
        archive.writestr(info, manifest_bytes)
    return buffer.getvalue()


def deflate64_zip(manifest_bytes: bytes, seven_zip: str) -> bytes:
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".verify-d64-") as tmp:
        directory = Path(tmp)
        (directory / "sei.json").write_bytes(manifest_bytes)
        output = directory / "artifact.zip"
        subprocess.run(
            [seven_zip, "a", "-tzip", "-mm=Deflate64", "-mx=9", str(output), "sei.json"],
            cwd=directory,
            capture_output=True,
            check=True,
        )
        data = output.read_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.getinfo("sei.json").compress_type != 9:
                raise VerificationError("7z did not produce a Deflate64 zip")
        return data


def run_script(
    index_path: Path,
    specs: list[dict],
    project: dict | None = None,
    env: dict[str, str] | None = None,
):
    spec_path = index_path.parent / "spec.json"
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(json.dumps(specs), encoding="utf-8")
    args = [sys.executable, str(SCRIPT), str(index_path), str(spec_path)]
    if project is not None:
        project_path = index_path.parent / "project.json"
        project_path.write_text(json.dumps(project), encoding="utf-8")
        args.append(str(project_path))
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


def expect_ok(
    index_path: Path,
    specs: list[dict],
    project: dict | None = None,
    env: dict[str, str] | None = None,
) -> str:
    proc = run_script(index_path, specs, project, env)
    if proc.returncode != 0:
        raise VerificationError(
            f"expected success for {index_path.name}: {proc.stdout}{proc.stderr}"
        )
    return proc.stdout


def expect_error(
    index_path: Path,
    specs: list[dict],
    contains: str,
    project: dict | None = None,
    env: dict[str, str] | None = None,
) -> None:
    proc = run_script(index_path, specs, project, env)
    output = proc.stdout + proc.stderr
    if proc.returncode == 0:
        raise VerificationError(f"expected failure containing {contains!r}: {output}")
    if contains not in output:
        raise VerificationError(f"error missing {contains!r}: {output}")


def verify_index(
    index_path: Path,
    artifact: Path,
    artifact_bytes: bytes,
    expected_project: dict | None = None,
) -> None:
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if index["name"] != "hello" or index["schemaVersion"] != 2:
        raise VerificationError(f"unexpected index header: {index}")
    if expected_project is not None and index.get("project") != expected_project:
        raise VerificationError(f"unexpected project metadata: {index.get('project')}")
    versions = index["versions"]
    if len(versions) != 1 or versions[0]["version"] != "1.0.0":
        raise VerificationError(f"unexpected versions: {versions}")
    artifacts = versions[0]["artifacts"]
    if len(artifacts) != 1:
        raise VerificationError(f"unexpected artifacts: {artifacts}")
    source = artifacts[0]["source"]
    if source["size"] != len(artifact_bytes):
        raise VerificationError(f"unexpected size for {artifact.name}: {source}")
    if source["sha256"] != hashlib.sha256(artifact_bytes).hexdigest():
        raise VerificationError(f"unexpected digest for {artifact.name}: {source}")
    if not source["url"].startswith("https://"):
        raise VerificationError(f"unexpected URL: {source['url']}")


def run_sk(sk_bin: str, index_path: Path, strict: bool) -> subprocess.CompletedProcess:
    args = [sk_bin, "index", "verify", str(index_path)]
    if strict:
        args.append("--strict")
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8")


def check_action_version() -> str:
    action_text = ACTION.read_text(encoding="utf-8")
    block = re.search(r"^  sk-version:\n((?:    .*\n)+)", action_text, re.M)
    if block is None:
        raise VerificationError("action.yml has no sk-version input")
    default = re.search(r'^\s+default:\s+"([^"]+)"', block.group(1), re.M)
    if default is None:
        raise VerificationError("action.yml sk-version has no default")
    version = default.group(1)
    pinned = set(re.findall(r'SK_VERSION:\s+"([^"]+)"', WORKFLOW.read_text(encoding="utf-8")))
    if pinned != {version}:
        raise VerificationError(
            f"action.yml sk-version default {version!r} does not match validate.yml {sorted(pinned)}"
        )
    if "  project:\n" not in action_text or "PROJECT: ${{ inputs.project }}" not in action_text:
        raise VerificationError("action.yml does not wire the project input")
    if "$RUNNER_TEMP/project.json" not in action_text:
        raise VerificationError("action.yml does not pass project.json to the script")
    if "project: |" not in TEMPLATE.read_text(encoding="utf-8"):
        raise VerificationError("release-sei.yml template does not provide project metadata")
    template = TEMPLATE.read_text(encoding="utf-8")
    if "tar --format=ustar" not in template or "hello-seiko-win-x64.sei" not in template:
        raise VerificationError("release-sei.yml template does not build a .sei tar archive")
    if ".zip" in template:
        raise VerificationError("release-sei.yml template still references .zip")
    return version


def find_seven_zip() -> str:
    for tool in ("7z", "7zz", "7za"):
        found = shutil.which(tool)
        if found:
            return found
    fallback = Path(r"C:\Program Files\7-Zip\7z.exe")
    if fallback.is_file():
        return str(fallback)
    raise VerificationError("7z is required for the Deflate64 case")


def find_sk() -> str | None:
    configured = os.environ.get("SK_BIN")
    if configured:
        return configured if Path(configured).is_file() else None
    sibling = ROOT.parent / "Seiko" / "src" / "CommandLine" / "bin" / "Debug" / "net10.0"
    for name in ("sk.exe", "sk"):
        candidate = sibling / name
        if candidate.is_file():
            return str(candidate)
    return None


def main() -> int:
    if not SCRIPT.is_file():
        raise VerificationError(f"script not found: {SCRIPT}")
    if not ACTION.is_file():
        raise VerificationError(f"action not found: {ACTION}")
    version = check_action_version()
    print(f"ok action sk-version default matches workflow: {version}")
    if shutil.which("brotli") is None:
        raise VerificationError("brotli is required for the Brotli tar case")
    if shutil.which("7z") is None and shutil.which("7zz") is None and shutil.which("7za") is None:
        seven_zip = find_seven_zip()
        os.environ["PATH"] = str(Path(seven_zip).parent) + os.pathsep + os.environ["PATH"]
    else:
        seven_zip = find_seven_zip()

    sk_bin = find_sk()
    if sk_bin is not None:
        print(f"using local sk for structural validation: {sk_bin}")

    manifest_bytes = manifest()
    formats: list[tuple[str, str, bytes]] = [
        ("tar.sei", "sei", tar_file(manifest_bytes)),
        ("tar.deflate", "tar.deflate", compress_tar(tar_file(manifest_bytes), "deflate")),
        ("tar.zlib", "tar.zlib", compress_tar(tar_file(manifest_bytes), "zlib")),
        ("tar.gz", "tar.gz", compress_tar(tar_file(manifest_bytes), "gzip")),
        ("tar.brotli", "tar.brotli", compress_tar(tar_file(manifest_bytes), "brotli")),
        ("zip-stored", "zip", zip_file(manifest_bytes, zipfile.ZIP_STORED)),
        ("zip-deflate", "zip", zip_file(manifest_bytes, zipfile.ZIP_DEFLATED)),
        ("zip-deflate64", "zip", deflate64_zip(manifest_bytes, seven_zip)),
    ]

    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".verify-action-") as tmp:
        work = Path(tmp)
        for label, extension, data in formats:
            case = work / label
            case.mkdir()
            artifact = case / f"hello.{extension}"
            artifact.write_bytes(data)
            index_path = case / "sei-index.json"
            specs = [
                {
                    "rid": None,
                    "path": str(artifact),
                    "url": f"https://example.invalid/{artifact.name}",
                }
            ]

            expect_ok(index_path, specs, project=PROJECT)
            verify_index(index_path, artifact, data, PROJECT)

            if sk_bin is not None:
                proc = run_sk(sk_bin, index_path, strict=True)
                if proc.returncode != 0:
                    raise VerificationError(
                        f"sk index verify --strict rejected fresh {index_path}: "
                        f"{proc.stdout}{proc.stderr}"
                    )

            before = index_path.read_bytes()
            output = expect_ok(index_path, specs, project=OTHER_PROJECT)
            if "(no change)" not in output or index_path.read_bytes() != before:
                raise VerificationError(f"{label}: second run changed the index")
            print(f"ok {label}")

        # Content detection must not depend on the file extension.
        misleading = work / "misleading"
        misleading.mkdir()
        tar_as_zip = misleading / "hello.zip"
        tar_as_zip.write_bytes(tar_file(manifest_bytes))
        zip_as_tar = misleading / "hello.tar"
        zip_as_tar.write_bytes(zip_file(manifest_bytes, zipfile.ZIP_DEFLATED))
        index_path = misleading / "sei-index.json"
        specs = [
            {
                "rid": "win-x64",
                "path": str(tar_as_zip),
                "url": "https://example.invalid/a",
            },
            {
                "rid": "linux-x64",
                "path": str(zip_as_tar),
                "url": "https://example.invalid/b",
            },
        ]
        expect_ok(index_path, specs, project=PROJECT)
        index = json.loads(index_path.read_text(encoding="utf-8"))
        if index.get("project") != PROJECT:
            raise VerificationError("project metadata missing from multi-rid index")
        if [a["rid"] for a in index["versions"][0]["artifacts"]] != ["win-x64", "linux-x64"]:
            raise VerificationError("misleading extensions were not detected from bytes")
        print("ok content detection with misleading extensions")

        errors = work / "errors"
        errors.mkdir()
        symlink = tarfile.TarInfo("link")
        symlink.type = tarfile.SYMTYPE
        symlink.linkname = "sei.json"
        link_tar = errors / "link.tar"
        link_tar.write_bytes(tar_file(manifest_bytes, [("link", b"", symlink)]))
        error_spec = lambda path: [  # noqa: E731
            {"rid": None, "path": str(path), "url": f"https://example.invalid/{path.name}"}
        ]
        expect_error(errors / "e1.json", error_spec(link_tar), "unsupported tar entry", PROJECT)

        bzip_zip = errors / "bzip.zip"
        bzip_zip.write_bytes(zip_file(manifest_bytes, zipfile.ZIP_BZIP2))
        expect_error(
            errors / "e2.json",
            error_spec(bzip_zip),
            "unsupported zip compression method",
            PROJECT,
        )

        missing = errors / "missing.tar"
        missing_buffer = io.BytesIO()
        with tarfile.open(fileobj=missing_buffer, mode="w") as archive:
            info = tarfile.TarInfo("only.txt")
            info.size = 4
            archive.addfile(info, io.BytesIO(b"data"))
        missing.write_bytes(missing_buffer.getvalue())
        expect_error(errors / "e3.json", error_spec(missing), "archive has no root sei.json", PROJECT)

        duplicate_buffer = io.BytesIO()
        with tarfile.open(fileobj=duplicate_buffer, mode="w") as archive:
            for _ in range(2):
                info = tarfile.TarInfo("sei.json")
                info.size = len(manifest_bytes)
                archive.addfile(info, io.BytesIO(manifest_bytes))
        duplicate = errors / "duplicate.tar"
        duplicate.write_bytes(duplicate_buffer.getvalue())
        expect_error(
            errors / "e4.json",
            error_spec(duplicate),
            "artifact must have exactly one root sei.json",
            PROJECT,
        )

        truncated = errors / "truncated.tar.gz"
        full_gzip = compress_tar(tar_file(manifest_bytes), "gzip")
        truncated.write_bytes(full_gzip[: len(full_gzip) // 2])
        expect_error(errors / "e5.json", error_spec(truncated), "invalid gzip archive", PROJECT)
        print("ok error cases")

        project_errors = work / "project-errors"
        project_errors.mkdir()
        plain_tar = project_errors / "hello.tar"
        plain_tar.write_bytes(tar_file(manifest_bytes))
        plain_spec = [
            {"rid": None, "path": str(plain_tar), "url": "https://example.invalid/hello.tar"}
        ]
        expect_error(
            project_errors / "new.json",
            plain_spec,
            "provide project metadata",
        )

        legacy_dir = project_errors / "legacy"
        legacy_dir.mkdir()
        legacy_index = legacy_dir / "sei-index.json"
        legacy_index.write_text(
            json.dumps({"schemaVersion": 2, "name": "hello", "versions": []}),
            encoding="utf-8",
        )
        expect_error(
            legacy_index,
            plain_spec,
            "has no project metadata",
        )
        expect_ok(legacy_index, plain_spec, project=PROJECT)
        verify_index(legacy_index, plain_tar, plain_tar.read_bytes(), PROJECT)
        if sk_bin is not None:
            proc = run_sk(sk_bin, legacy_index, strict=True)
            if proc.returncode != 0:
                raise VerificationError(
                    f"sk index verify --strict rejected legacy index: {proc.stdout}{proc.stderr}"
                )
        print("ok project metadata is required when missing and filled on demand")

    print(f"all {len(formats)} formats and error cases passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VerificationError as ex:
        print(f"FAIL: {ex}", file=sys.stderr)
        raise SystemExit(1)
