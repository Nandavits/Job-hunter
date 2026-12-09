"""Where CVs and cover letters are kept: never on an API server's own disk.

  MULTI_FILES=local:/app/data/multi/files    a folder (the laptop; shared by all containers)
  MULTI_FILES=gs://my-bucket                 Google Cloud Storage (the cloud; survives any server)

Every key starts with users/<user id>/, so deleting a user deletes exactly their files.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

SAFE_KEY = re.compile(r"^users/u[0-9a-f]{16}/[A-Za-z0-9._/-]{1,300}$")


def check_key(key: str) -> str:
    if not SAFE_KEY.match(key) or ".." in key or "//" in key:
        raise ValueError(f"bad file key: {key!r}")
    return key


class LocalFiles:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / check_key(key)

    def put(self, key: str, data: bytes) -> str:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return key

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def delete_prefix(self, prefix: str) -> int:
        import shutil
        folder = self.root / prefix.rstrip("/")
        if not str(folder.resolve()).startswith(str(self.root.resolve())) or not prefix.startswith("users/u"):
            raise ValueError("bad prefix")
        n = sum(1 for p in folder.rglob("*") if p.is_file()) if folder.exists() else 0
        shutil.rmtree(folder, ignore_errors=True)
        return n


class GCSFiles:                                         # pip install google-cloud-storage (cloud only)
    def __init__(self, bucket: str):
        from google.cloud import storage
        self.bucket = storage.Client().bucket(bucket)

    def put(self, key: str, data: bytes) -> str:
        self.bucket.blob(check_key(key)).upload_from_string(data)
        return key

    def get(self, key: str) -> bytes:
        return self.bucket.blob(check_key(key)).download_as_bytes()

    def exists(self, key: str) -> bool:
        return self.bucket.blob(check_key(key)).exists()

    def delete_prefix(self, prefix: str) -> int:
        if not prefix.startswith("users/u"):
            raise ValueError("bad prefix")
        blobs = list(self.bucket.list_blobs(prefix=prefix))
        for blob in blobs:
            blob.delete()
        return len(blobs)


def make_files(spec: str | None = None):
    spec = spec or os.environ.get("MULTI_FILES", "")
    if spec.startswith("gs://"):
        return GCSFiles(spec[5:].strip("/"))
    if spec.startswith("local:"):
        return LocalFiles(spec[6:])
    from ..config import ROOT
    return LocalFiles(ROOT / "data" / "multi" / "files")
