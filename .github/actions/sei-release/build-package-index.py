#!/usr/bin/env python3
"""Merge release artifacts into a maintainer's sei-index.json (ADR-0041).

Each artifact is a tar or zip archive whose root carries `sei.json`. Tar is
preferred and is conventionally named with a `.sei` extension; it may be plain
or compressed with deflate, zlib, gzip, or Brotli. Zip may use Stored, Deflate,
or Deflate64. The format is detected from the bytes, so file extensions do not
affect parsing. Brotli-compressed tar needs the `brotli` command and
Deflate64 zip needs the `7z` command; both are preinstalled on GitHub-hosted
Ubuntu runners.

The version entry is built from that manifest and the index entry the
maintainer already has; the public URL, digest and size come from this script,
never from the manifest.

Rules:
* a version that already exists with the same artifacts is a no-op,
* a version that exists with different artifacts fails (versions are immutable),
* `project`, `unlisted` and `deprecated` are preserved; a missing project is
  filled from the optional project file,
* `upstream`, `maintainers` and `source*` must not be present.

Usage: build-package-index.py <sei-index.json> <spec.json> [project.json]

The spec is a JSON array of {rid, path, url}. `rid` may be null. `project.json`
is a JSON object with description, authors, license and optional project
fields; it is required when the target does not exist or has no project.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path

MAX_MANIFEST = 1 << 20
ZIP_DEFLATE64 = 9


class BuildError(Exception):
    pass


class _ArchiveDecodeError(Exception):
    pass


class _ToolMissing(Exception):
    def __init__(self, tool: str) -> None:
        super().__init__(tool)
        self.tool = tool


class _ZlibStream:
    """Reads a zlib, gzip, or raw-deflate stream incrementally."""

    def __init__(self, raw, wbits: int) -> None:
        self._raw = raw
        self._dec = zlib.decompressobj(wbits)
        self._buffer = b""
        self._input_done = False
        self._finished = False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunks = []
            while True:
                chunk = self.read(81920)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)
        if size == 0:
            return b""
        parts: list[bytes] = []
        remaining = size
        while remaining > 0:
            if self._buffer:
                take = self._buffer[:remaining]
                self._buffer = self._buffer[len(take) :]
                parts.append(take)
                remaining -= len(take)
                continue
            if self._finished:
                break
            if self._input_done:
                self._finish_input()
                continue
            data = self._raw.read(81920)
            if not data:
                self._input_done = True
                self._finish_input()
                continue
            try:
                out = self._dec.decompress(data)
            except zlib.error as ex:
                raise _ArchiveDecodeError(str(ex)) from ex
            if out:
                self._buffer += out
            if self._dec.eof:
                self._finished = True
        return b"".join(parts)

    def _finish_input(self) -> None:
        try:
            tail = self._dec.flush()
        except zlib.error as ex:
            raise _ArchiveDecodeError(str(ex)) from ex
        if tail:
            self._buffer += tail
        if not self._dec.eof:
            raise _ArchiveDecodeError("truncated compressed stream")
        self._finished = True


class _BrotliStream:
    """Streams `brotli -d -c <path>` stdout."""

    def __init__(self, path: Path) -> None:
        try:
            self._proc = subprocess.Popen(
                ["brotli", "-d", "-c", os.fspath(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError as ex:
            raise _ToolMissing("brotli") from ex
        self._stdout = self._proc.stdout
        self._stderr = self._proc.stderr
        self._closed = False
        self._eof = False

    def read(self, size: int = -1) -> bytes:
        if self._stdout is None:
            raise ValueError("read from closed brotli stream")
        data = self._stdout.read(size)
        if not data:
            self._check_exit()
        return data

    def _check_exit(self) -> None:
        if self._eof:
            return
        self._eof = True
        returncode = self._proc.wait()
        if returncode != 0:
            detail = b""
            if self._stderr is not None:
                try:
                    detail = self._stderr.read()
                except OSError:
                    pass
            message = detail.decode("utf-8", "replace").strip()
            if not message:
                message = f"brotli exited with status {returncode}"
            raise _ArchiveDecodeError(message)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._stdout is not None:
            try:
                self._stdout.close()
            except OSError:
                pass
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
        if self._stderr is not None:
            try:
                self._stderr.close()
            except OSError:
                pass


@contextmanager
def _open_decoded(path: Path, compression: str | None):
    if compression is None:
        with open(path, "rb") as raw:
            yield raw
        return
    if compression in ("gzip", "zlib", "deflate"):
        wbits = {
            "gzip": 16 + zlib.MAX_WBITS,
            "zlib": zlib.MAX_WBITS,
            "deflate": -zlib.MAX_WBITS,
        }[compression]
        raw = open(path, "rb")
        try:
            yield _ZlibStream(raw, wbits)
        finally:
            raw.close()
        return
    if compression == "brotli":
        stream = _BrotliStream(path)
        try:
            yield stream
        finally:
            stream.close()
        return
    raise ValueError(f"unknown compression {compression!r}")


def _read_up_to(stream, size: int) -> bytes:
    buffer = bytearray()
    while len(buffer) < size:
        chunk = stream.read(size - len(buffer))
        if not chunk:
            break
        buffer.extend(chunk)
    return bytes(buffer)


def _looks_like_tar(block: bytes) -> bool:
    if len(block) < 512:
        return False
    if all(value == 0 for value in block):
        return True

    expected = 0
    digits = 0
    for value in block[148:156]:
        if value in (0, 32):
            continue
        if value < ord("0") or value > ord("7"):
            return False
        expected = (expected << 3) + (value - ord("0"))
        digits += 1
    if digits == 0:
        return False

    unsigned_sum = 0
    signed_sum = 0
    for index, value in enumerate(block):
        if 148 <= index < 156:
            value = 32
        unsigned_sum += value
        signed_sum += value - 256 if value >= 128 else value
    return expected == unsigned_sum or expected == signed_sum


def _is_zlib_header(first: int, second: int) -> bool:
    return (
        (first & 0x0F) == 8
        and (first >> 4) <= 7
        and ((first << 8) | second) % 31 == 0
        and (second & 0x20) == 0
    )


def _probe_tar(path: Path, compression: str) -> bool | None:
    try:
        with _open_decoded(path, compression) as stream:
            block = _read_up_to(stream, 512)
    except _ToolMissing:
        return None
    except (_ArchiveDecodeError, OSError, EOFError, zlib.error):
        return False
    return _looks_like_tar(block)


def _detect_compression(path: Path, head: bytes) -> str | None:
    hinted = None
    if len(head) >= 2 and head[0] == 0x1F and head[1] == 0x8B:
        hinted = "gzip"
    elif len(head) >= 2 and _is_zlib_header(head[0], head[1]):
        hinted = "zlib"

    if hinted is not None and _probe_tar(path, hinted) is True:
        return hinted
    if _probe_tar(path, "deflate") is True:
        return "deflate"
    if _probe_tar(path, "brotli") is True:
        return "brotli"
    return hinted


def _normalize_name(name: str) -> str:
    raw = name.replace("\\", "/")
    if raw.endswith("/"):
        return ""
    return "/".join(segment for segment in raw.split("/") if segment not in ("", "."))


def _load_manifest(path: Path, data: bytes) -> dict:
    if len(data) > MAX_MANIFEST:
        raise BuildError(f"{path.name}: sei.json is larger than {MAX_MANIFEST} bytes")
    try:
        manifest = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as ex:
        raise BuildError(f"{path.name}: invalid sei.json ({ex})") from ex
    if not isinstance(manifest, dict):
        raise BuildError(f"{path.name}: invalid sei.json")
    return manifest


def _read_tar_manifest(path: Path, compression: str | None) -> dict:
    label = compression or "tar"
    data: bytes | None = None
    found = 0
    try:
        with _open_decoded(path, compression) as stream:
            with tarfile.open(fileobj=stream, mode="r|") as archive:
                for member in archive:
                    if member.isdir():
                        continue
                    if not member.isreg():
                        raise BuildError(
                            f"{path.name}: unsupported tar entry '{member.name}'"
                        )
                    if _normalize_name(member.name) != "sei.json":
                        continue
                    found += 1
                    if found > 1:
                        raise BuildError(
                            f"{path.name}: artifact must have exactly one root sei.json"
                        )
                    if member.size > MAX_MANIFEST:
                        raise BuildError(
                            f"{path.name}: sei.json is larger than {MAX_MANIFEST} bytes"
                        )
                    file = archive.extractfile(member)
                    if file is None:
                        raise BuildError(f"{path.name}: sei.json has no data")
                    data = file.read(MAX_MANIFEST + 1)
                    if len(data) > MAX_MANIFEST:
                        raise BuildError(
                            f"{path.name}: sei.json is larger than {MAX_MANIFEST} bytes"
                        )
    except _ToolMissing as ex:
        raise BuildError(
            f"{path.name}: {label} archive requires the {ex.tool} command"
        ) from ex
    except (_ArchiveDecodeError, OSError, EOFError, zlib.error, tarfile.TarError) as ex:
        raise BuildError(f"{path.name}: invalid {label} archive ({ex})") from ex

    if found != 1 or data is None:
        raise BuildError(f"{path.name}: archive has no root sei.json")
    return _load_manifest(path, data)


def _extract_with_7z(path: Path, member: str, expected_size: int) -> bytes:
    exe = shutil.which("7z") or shutil.which("7zz") or shutil.which("7za")
    if exe is None:
        raise BuildError(f"{path.name}: Deflate64 zip requires the 7z command")

    try:
        proc = subprocess.Popen(
            [exe, "e", "-so", "-bd", "-y", os.fspath(path), member],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as ex:
        raise BuildError(f"{path.name}: cannot run 7z ({ex})") from ex

    try:
        assert proc.stdout is not None and proc.stderr is not None
        data = proc.stdout.read(MAX_MANIFEST + 1)
        if len(data) > MAX_MANIFEST:
            raise BuildError(f"{path.name}: sei.json is larger than {MAX_MANIFEST} bytes")
        returncode = proc.wait()
        stderr = proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    if returncode != 0:
        detail = stderr.decode("utf-8", "replace").strip()
        message = f"{path.name}: cannot extract sei.json from zip"
        if detail:
            message += f" ({detail})"
        else:
            message += f" (7z exited with status {returncode})"
        raise BuildError(message)
    if len(data) != expected_size:
        raise BuildError(f"{path.name}: cannot extract sei.json from zip")
    return data


def _read_zip_manifest(path: Path) -> dict:
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as ex:
        raise BuildError(f"{path.name}: archive is not a tar or zip archive") from ex

    with archive:
        matches = [
            info
            for info in archive.infolist()
            if _normalize_name(info.filename) == "sei.json"
        ]
        if not matches:
            raise BuildError(f"{path.name}: archive has no root sei.json")
        if len(matches) > 1:
            raise BuildError(f"{path.name}: artifact must have exactly one root sei.json")

        info = matches[0]
        if info.file_size > MAX_MANIFEST:
            raise BuildError(f"{path.name}: sei.json is larger than {MAX_MANIFEST} bytes")
        if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            try:
                with archive.open(info) as stream:
                    data = stream.read(MAX_MANIFEST + 1)
            except (
                zipfile.BadZipFile,
                NotImplementedError,
                RuntimeError,
                OSError,
                EOFError,
                zlib.error,
            ) as ex:
                raise BuildError(f"{path.name}: invalid zip archive ({ex})") from ex
        elif info.compress_type == ZIP_DEFLATE64:
            data = _extract_with_7z(path, info.filename, info.file_size)
        else:
            raise BuildError(
                f"{path.name}: unsupported zip compression method {info.compress_type}"
            )

    if len(data) > MAX_MANIFEST:
        raise BuildError(f"{path.name}: sei.json is larger than {MAX_MANIFEST} bytes")
    return _load_manifest(path, data)


def read_manifest(path: Path) -> dict:
    try:
        with open(path, "rb") as stream:
            head = stream.read(512)
    except OSError as ex:
        raise BuildError(f"{path.name}: cannot read artifact ({ex})") from ex

    if _looks_like_tar(head):
        return _read_tar_manifest(path, None)

    compression = _detect_compression(path, head[:4])
    if compression is not None:
        return _read_tar_manifest(path, compression)

    return _read_zip_manifest(path)


def relations(value, label: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise BuildError(f"{label} must be an array")
    out = []
    for item in value:
        if not isinstance(item, dict) or not item.get("name"):
            raise BuildError(f"{label} has an entry without a name")
        out.append({"name": item["name"], **({"version": item["version"]} if item.get("version") else {})})
    return out


def build_artifact(spec: dict) -> tuple[dict, dict]:
    path = Path(spec["path"])
    if not path.is_file():
        raise BuildError(f"artifact not found: {path}")
    url = spec["url"]
    if not url.startswith("https://"):
        raise BuildError(f"artifact URL must start with https://: {url}")

    manifest = read_manifest(path)
    artifact_manifest = manifest.get("artifact")
    if not isinstance(artifact_manifest, dict):
        raise BuildError(f"{path.name}: sei.json has no artifact object")

    rid = spec.get("rid") or artifact_manifest.get("rid")
    if spec.get("rid") and artifact_manifest.get("rid") and spec["rid"] != artifact_manifest["rid"]:
        raise BuildError(
            f"{path.name}: rid '{artifact_manifest['rid']}' in sei.json vs '{spec['rid']}' in the workflow"
        )
    layout = artifact_manifest.get("layout") or "root"
    if layout != "root":
        raise BuildError(f"{path.name}: unsupported layout '{layout}'")

    entry = {
        "dependencies": relations(artifact_manifest.get("dependencies"), "artifact dependencies"),
        "prerequisites": relations(artifact_manifest.get("prerequisites"), "artifact prerequisites"),
        "optionalPeers": relations(artifact_manifest.get("optionalPeers"), "artifact optional peers"),
        "conflicts": relations(artifact_manifest.get("conflicts"), "artifact conflicts"),
        "layout": "root",
    }
    if rid:
        entry = {"rid": rid, **entry}
    if artifact_manifest.get("modes"):
        entry["modes"] = artifact_manifest["modes"]

    data = path.read_bytes()
    entry["source"] = {
        "url": url,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    version = {
        "version": manifest.get("version"),
        "dependencies": relations(manifest.get("dependencies"), "dependencies"),
        "prerequisites": relations(manifest.get("prerequisites"), "prerequisites"),
        "optionalPeers": relations(manifest.get("optionalPeers"), "optional peers"),
        "conflicts": relations(manifest.get("conflicts"), "conflicts"),
        "artifacts": [entry],
    }
    identity = {"name": manifest.get("name"), "versions": [version]}
    return identity, entry


def load_project(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as ex:
        raise BuildError(f"invalid project metadata ({ex})") from ex
    if not isinstance(value, dict):
        raise BuildError("project metadata must be a JSON object")
    return value


def main() -> int:
    if len(sys.argv) not in (3, 4):
        print(
            "usage: build-package-index.py <sei-index.json> <spec.json> [project.json]",
            file=sys.stderr,
        )
        return 2

    target = Path(sys.argv[1])
    specs = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    project = load_project(Path(sys.argv[3]) if len(sys.argv) == 4 else None)
    if not isinstance(specs, list) or not specs:
        raise BuildError("the artifact spec must be a non-empty array")

    index = None
    if target.exists():
        index = json.loads(target.read_text(encoding="utf-8"))
        for key in ("upstream", "maintainers", "sourceUnlisted", "sourceDeprecated"):
            if key in index:
                raise BuildError(f"{target.name} declares the index-side field '{key}'")
        for version in index.get("versions") or []:
            for key in ("sourceYanked", "sourceAdvisories"):
                if key in version:
                    raise BuildError(f"{target.name} version '{version.get('version')}' declares '{key}'")

    if index is None:
        if project is None:
            raise BuildError(
                f"{target.name} does not exist; provide project metadata "
                "(the project input or project.json argument)"
            )
        first, _ = build_artifact(specs[0])
        index = {
            "schemaVersion": 2,
            "name": first["name"],
            "project": project,
            "versions": [],
        }
    elif index.get("project") is None:
        if project is None:
            raise BuildError(
                f"{target.name} has no project metadata; provide project metadata "
                "(the project input or project.json argument)"
            )
        index["project"] = project

    by_version = {item.get("version"): item for item in index["versions"]}
    added = 0
    for spec in specs:
        identity, artifact = build_artifact(spec)
        if identity["name"] != index["name"]:
            raise BuildError(f"sei.json name '{identity['name']}' does not match '{index['name']}'")
        version = identity["versions"][0]
        if not version["version"]:
            raise BuildError(f"{spec['path']}: sei.json has no version")

        existing = by_version.get(version["version"])
        if existing is None:
            index["versions"].append(version)
            by_version[version["version"]] = version
            added += 1
            continue

        # Same version: only the artifact list may grow, and identical input
        # means nothing to do.
        others = {k: v for k, v in version.items() if k != "artifacts"}
        current = {k: v for k, v in existing.items() if k not in ("artifacts", "yanked", "deprecated", "advisory")}
        if others != current:
            raise BuildError(
                f"version '{version['version']}' changed; bump the version instead of editing it"
            )
        if artifact not in existing["artifacts"]:
            if any(item.get("rid") == artifact.get("rid")
                   and item.get("prerequisites") == artifact.get("prerequisites")
                   for item in existing["artifacts"]):
                raise BuildError(
                    f"version '{version['version']}' already has a different artifact for "
                    f"rid '{artifact.get('rid')}'; bump the version"
                )
            existing["artifacts"].append(artifact)
            added += 1

    index["versions"].sort(key=lambda item: item["version"])
    target.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{target}: {added} artifact(s) written" + (" (no change)" if added == 0 else ""))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BuildError as ex:
        print(f"::error::{ex}")
        raise SystemExit(1)
