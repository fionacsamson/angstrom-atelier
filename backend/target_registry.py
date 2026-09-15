"""Private, durable imported structures. The built-in library is never overwritten."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from .store import Store, json_text


class TargetRegistry:
    def __init__(self, store: Store):
        self.store = store
        with store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS targets (id TEXT PRIMARY KEY, definition TEXT NOT NULL, created REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS protein_imports (id TEXT PRIMARY KEY, inspected TEXT NOT NULL, created REAL NOT NULL)")

    def inspect(self, request: dict):
        from .protein_import import inspect_protein
        inspected = inspect_protein(request)
        identifier = uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute("DELETE FROM protein_imports WHERE created < ?", (time.time() - 3600,))
            if db.execute("SELECT COUNT(*) FROM protein_imports").fetchone()[0] >= 30:
                raise ValueError("Too many pending imports. Complete an import or wait for older drafts to expire.")
            db.execute("INSERT INTO protein_imports VALUES (?,?,?)", (identifier, json_text(inspected), time.time()))
        return {k: v for k, v in inspected.items() if k not in ("normalizedPdb", "provenance", "atoms") and not k.startswith("_")} | {"inspectionId": identifier}

    def add(self, inspection_id: str, chain: str, title: str | None = None):
        from .protein_import import build_target
        with self.store.connect() as db:
            row = db.execute("SELECT inspected FROM protein_imports WHERE id=? AND created>?", (inspection_id, time.time()-3600)).fetchone()
        if not row:
            raise ValueError("This import draft expired. Inspect the structure again.")
        inspected = json.loads(row[0])
        definition, source, preview = build_target(inspected, chain, title)
        definition["previewSha256"] = hashlib.sha256(json_text(preview).encode()).hexdigest()
        identifier = definition["id"]
        if not re.fullmatch(r"custom-[a-f0-9]{16,64}", identifier):
            raise ValueError("Invalid structure identity")
        directory = self.store.root / "targets" / identifier
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Content-addressed imports are idempotent. An existing structure is immutable.
        with self.store.run_lock(identifier):
            for name, payload in [("source.pdb", source), ("preview.json", json_text(preview).encode())]:
                path = directory / name
                if path.exists():
                    if path.read_bytes() != payload:
                        # A user-selected display title does not change coordinate identity.
                        if name == "source.pdb":
                            raise ValueError("Imported structure identity collision")
                    continue
                temporary = path.with_suffix(path.suffix + ".tmp")
                temporary.write_bytes(payload); temporary.chmod(0o600); temporary.replace(path)
            if inspected.get("_sourceText"):
                original = inspected["_sourceText"].encode()
                if hashlib.sha256(original).hexdigest() != definition["originalSourceSha256"]:
                    raise ValueError("Original source checksum mismatch")
                original_path = directory / ("original.cif" if inspected["source"]["format"] == "mmcif" else "original.pdb")
                if not original_path.exists():
                    original_path.write_bytes(original); original_path.chmod(0o600)
            with self.store.connect() as db:
                db.execute("INSERT OR IGNORE INTO targets VALUES (?,?,?)", (identifier, json_text(definition), time.time()))
        return self.get(identifier)

    def list(self):
        with self.store.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT definition FROM targets ORDER BY created DESC")]

    def get(self, identifier):
        with self.store.connect() as db:
            row = db.execute("SELECT definition FROM targets WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise KeyError(identifier)
        return json.loads(row[0])

    def source(self, identifier):
        definition = self.get(identifier)
        if not definition.get("provenance", {}).get("normalizedPdbSha256"):
            raise ValueError("This imported structure is viewable but cannot be prepared in the current PDB simulation format")
        raw = (self.store.root / "targets" / definition["id"] / "source.pdb").read_bytes()
        if hashlib.sha256(raw).hexdigest() != definition["sourceSha256"]:
            raise ValueError("Stored protein checksum failed. Import the source again.")
        return raw.decode()

    def preview(self, identifier):
        definition = self.get(identifier)
        if definition.get("provenance", {}).get("normalizedPdbSha256"):
            self.source(identifier)
        raw = (self.store.root / "targets" / definition["id"] / "preview.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != definition.get("previewSha256"):
            raise ValueError("Stored preview checksum failed")
        return json.loads(raw)
