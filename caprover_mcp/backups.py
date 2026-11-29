"""On-disk backups of app definitions, taken before every write.

Backups contain env var values and other secrets, so files are 0600 inside a 0700 directory.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

from .changes import ValidationError, validate_app_name

BACKUP_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")


class BackupStore:
    def __init__(self, root: Path, keep: int):
        self.root = root
        self.keep = keep

    def _dir(self, app_name: str) -> Path:
        return self.root / validate_app_name(app_name)

    def save(self, app_name: str, definition: dict[str, Any], reason: str) -> str:
        directory = self._dir(app_name)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        os.chmod(directory, 0o700)
        backup_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)
        record = {
            "id": backup_id,
            "app": app_name,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "reason": reason,
            "definition": definition,
        }
        path = directory / f"{backup_id}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(record, fh, indent=2)
        self._prune(directory)
        return backup_id

    def _prune(self, directory: Path) -> None:
        files = sorted(directory.glob("*.json"))
        for old in files[: max(0, len(files) - self.keep)]:
            old.unlink(missing_ok=True)

    def list(self, app_name: str) -> list[dict[str, str]]:
        directory = self._dir(app_name)
        result = []
        for path in sorted(directory.glob("*.json"), reverse=True):
            try:
                record = json.loads(path.read_text())
            except OSError, ValueError:
                continue
            result.append(
                {
                    "id": record["id"],
                    "created_at": record["created_at"],
                    "reason": record["reason"],
                }
            )
        return result

    def load(self, app_name: str, backup_id: str) -> dict[str, Any]:
        if not BACKUP_ID_RE.match(backup_id or ""):
            raise ValidationError(f"Invalid backup id {backup_id!r}")
        path = self._dir(app_name) / f"{backup_id}.json"
        try:
            record = json.loads(path.read_text())
        except FileNotFoundError as exc:
            raise ValidationError(f"Backup {backup_id} not found for app {app_name}") from exc
        return record["definition"]
