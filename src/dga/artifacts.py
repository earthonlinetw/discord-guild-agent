"""Managed text artifacts. Display names never participate in filesystem operations."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import os
import re
import stat
import time
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import Field

from .domain import (
    Blocked,
    Contract,
    Data,
    Ref,
    Result,
    Scope,
    Snowflake,
    Work,
    minimize,
    uid,
    unpack,
)
from .effects import charge
from .journal import evidence
from .queue import guard
from .store import Tx
from .tools.catalog import Catalog, Spec

type Workspace = Literal["session", "guild"]
type Format = Literal["txt", "md", "json", "csv"]
MIMES = {"txt": "text/plain", "md": "text/markdown", "json": "application/json", "csv": "text/csv"}


def filename(value: str) -> tuple[str, str]:
    name = unicodedata.normalize("NFKC", value)
    base, _, extension = name.rpartition(".")
    ext = extension.lower()
    if (
        name != value
        or len(name) > 96
        or name != name.strip()
        or not base
        or not re.fullmatch(r"[\w][\w .()-]*", base)
        or ".." in name
        or base.endswith((" ", "."))
        or ext not in MIMES
        or re.fullmatch(r"(?i)con|prn|aux|nul|com[0-9]|lpt[0-9]", base.split(".")[0])
        or base.casefold() in {"config", "credentials", "secrets", "token", "env"}
    ):
        raise Blocked("invalid_filename")
    return name, ext


def validate(blob: bytes, ext: str, limit: int, mime: str = "") -> str:
    if len(blob) > limit:
        raise Blocked("file_too_large")
    if mime and mime.lower().split(";")[0].strip() not in {"text/plain", MIMES[ext]}:
        raise Blocked("invalid_mime")
    try:
        text = blob.decode("utf-8-sig")
        if (
            any(ord(c) < 32 and c not in "\t\n\r" for c in text)
            or text.startswith(("MZ", "%PDF-", "PK\x03\x04"))
            or minimize(text, len(text) + 1) != text
        ):
            raise Blocked("unsupported_content")
        if ext == "json":
            unpack(text)
        elif ext == "csv":
            for row in csv.reader(io.StringIO(text), strict=True):
                if len(row) > 256:
                    raise Blocked("too_many_columns")
        return text
    except (ValueError, RecursionError, csv.Error):
        raise Blocked("invalid_text") from None


def export_bytes(ext: str, blob: bytes) -> bytes:
    if ext != "csv":
        return blob
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    for row in csv.reader(io.StringIO(blob.decode("utf-8-sig")), strict=True):
        writer.writerow(
            ["'" + c if c.lstrip().startswith(("=", "+", "-", "@")) else c for c in row]
        )
    return out.getvalue().encode()


class Blobs:
    def __init__(self, root: str, limit: int):
        self.root = Path(root).absolute()
        self.limit = limit
        self.marker: Path | None = None

    def check(self) -> None:
        for p in (self.root, *self.root.parents):
            if p.is_symlink() or p.is_junction() or p.name == "..":
                raise Blocked("unsafe_workspace")
        if self.marker and (not self.marker.is_file() or self.marker.is_symlink()):
            raise Blocked("workspace_mismatch")

    def initialize(self, instance: str, create: bool) -> None:
        self.check()
        if not re.fullmatch("[0-9a-f]{32}", instance):
            raise Blocked("invalid_instance")
        marker = self.root / (".dga-" + instance)
        if not marker.is_file():
            if not create:
                raise Blocked("workspace_missing")
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if any(self.root.iterdir()):
                raise Blocked("dedicated_workspace_required")
            marker.touch(mode=0o600, exist_ok=False)
        self.marker = marker
        self.check()

    def path(self, key: str) -> Path:
        self.check()
        if not self.marker or not re.fullmatch("[0-9a-f]{32}", key):
            raise Blocked("invalid_blob")
        target = self.root / (key + ".blob")
        if target.is_symlink() or target.is_junction():
            raise Blocked("unsafe_workspace")
        return target

    def stage(self, key: str, blob: bytes) -> None:
        target = self.path(key)
        if target.exists():
            raise Blocked("blob_collision")
        tmp = target.with_suffix(".stage")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as fp:
                fp.write(blob)
                fp.flush()
                os.fsync(fp.fileno())
            self.check()
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def read(self, key: str, digest: str) -> bytes:
        path = self.path(key)
        with os.fdopen(
            os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)),
            "rb",
        ) as fp:
            info = os.fstat(fp.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Blocked("unsafe_workspace")
            blob = fp.read(self.limit + 1)
        if len(blob) > self.limit or hashlib.sha256(blob).hexdigest() != digest:
            raise Blocked("blob_integrity")
        return blob

    def collect(self, known: set[str]) -> int:
        self.check()
        removed = 0
        for item in self.root.iterdir():
            if (
                re.fullmatch(r"[a-f0-9]{32}\.(blob|stage)", item.name)
                and item.stem not in known
                and not item.is_symlink()
                and not item.is_junction()
                and item.is_file()
                and item.stat().st_mtime < time.time() - 3600
            ):
                item.unlink()
                removed += 1
        return removed


class Listing(Contract):
    scope: Workspace = "session"
    prefix: str = Field(default="", max_length=96)
    cursor: int = Field(default=0, ge=0, le=10000)


class FileID(Contract):
    file_id: Ref


class Read(FileID):
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    byte_start: int | None = Field(default=None, ge=0)
    byte_end: int | None = Field(default=None, ge=0)
    limit: int = Field(default=1500, ge=1, le=4000)
    version: int | None = Field(default=None, ge=1)


class Extract(FileID):
    max_chars: int = Field(default=1500, ge=1, le=4000)


class Search(Listing):
    query: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=8, ge=1, le=20)


class Create(Contract):
    name: str
    text_content: str
    format: Format
    visibility: Workspace = "session"


class Version(FileID):
    expected_version: int = Field(ge=1)


class Edit(Version):
    replace_text: str


class Copy(FileID):
    destination_name: str
    destination_scope: Workspace = "session"


class Attachment(Contract):
    discord_message_id: Snowflake
    attachment_id: Snowflake


class Export(FileID):
    authorized_destination: Literal["dashboard"]


def public(row: Data) -> Data:
    return {
        k: row[k]
        for k in ("id", "name", "format", "version", "size", "digest", "expires", "source")
    }


class Artifacts:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.store = catalog.store
        self.cfg = catalog.settings.files
        self.blobs = Blobs(self.cfg.root, self.cfg.max_bytes)
        self.lock = asyncio.Lock()
        self.add(
            "file_list", Listing, "List files in this task workspace or explicit guild sharing."
        )
        self.add("file_stat", FileID, "Return file metadata, hash and current version.")
        self.add(
            "file_read",
            Read,
            "Read lines (1-based inclusive) or UTF-8 bytes (0-based, end exclusive).",
        )
        self.add("file_extract_text", Extract, "Extract bounded text from a supported file.")
        self.add("file_search", Search, "Search this workspace with a literal query.")
        self.add("file_create", Create, "Create UTF-8 text, Markdown, JSON or CSV.")
        self.add("file_edit", Edit, "Replace text with an expected-version check.")
        self.add("file_copy", Copy, "Copy without widening a private audience.")
        self.add("file_delete", Version, "Mark for removal; requires exact version.")
        self.add(
            "attachment_import",
            Attachment,
            "Import a text attachment from current authorized evidence.",
        )
        self.add(
            "file_export",
            Export,
            "Prepare an authenticated dashboard download; never a public link.",
        )

    def add(self, name: str, model: type[Contract], description: str) -> None:
        async def handler(w: Work, a: Data, slot: str) -> Result:
            return await self.handle(w, name, a, slot)

        read = name in {"file_read", "file_stat", "file_list", "file_extract_text", "file_search"}
        self.catalog.add(
            Spec(name, "artifacts", description, model, handler, "read" if read else "internal")
        )

    async def initialize(self, create: bool) -> None:
        if self.cfg.enabled:
            instance = await self.store.read(
                lambda t: t.scalar("SELECT value FROM meta WHERE key='instance'")
            )
            await asyncio.to_thread(self.blobs.initialize, instance, create)

    def workspace(self, t: Tx, w: Work, kind: str) -> str:
        task = guard(t, w)
        if kind == "session":
            return f"{w.scope.key}:{task['root']}"
        channel = self.catalog.settings.channel(w.scope)
        if (
            not self.cfg.allow_shared
            or channel.audience != "public"
            or not channel.publish
            or w.scope.case
        ):
            raise Blocked("not_found")
        return "guild:" + w.scope.guild

    def find(self, t: Tx, w: Work, file: str, version: int | None = None) -> Data:
        own = self.workspace(t, w, "session")
        row = t.require(
            """SELECT a.*,v.digest,v.blob,v.size,v.version AS selected FROM artifacts a
               JOIN artifact_versions v ON v.file=a.id AND v.version=coalesce(?,a.version)
               WHERE a.id=? AND a.expires>? AND a.deleted IS NULL AND a.workspace IN (?,?)""",
            (version, file, t.now, own, "guild:" + w.scope.guild),
        )
        if row["workspace"] != own:
            self.workspace(t, w, "guild")
        return row

    async def content(self, row: Data) -> bytes:
        return await asyncio.to_thread(self.blobs.read, row["blob"], row["digest"])

    async def save(
        self,
        w: Work,
        slot: str,
        workspace: str,
        name: str,
        ext: str,
        blob: bytes,
        *,
        source: str = "generated",
        parent: str | None = None,
        edit: str | None = None,
        expected: int = 0,
    ) -> Result:
        if filename(name)[1] != ext:
            raise Blocked("invalid_format")
        validate(blob, ext, self.cfg.max_bytes)
        origin = w.id + ":" + slot
        key = uid()
        async with self.lock:
            prior = await self.store.read(
                lambda t: t.one(
                    "SELECT file,version FROM artifact_versions WHERE origin=?", (origin,)
                )
            )
            if prior:
                return Result(
                    "already_satisfied",
                    "stored",
                    {"id": prior["file"], "version": prior["version"]},
                    verified=True,
                )
            await asyncio.to_thread(self.blobs.stage, key, blob)

            def commit(t: Tx) -> Result:
                space = self.workspace(t, w, workspace)
                used = t.scalar(
                    """SELECT coalesce(sum(v.size),0) FROM artifact_versions v
                       JOIN artifacts a ON a.id=v.file WHERE a.workspace=?""",
                    (space,),
                )
                if used + len(blob) > self.cfg.scope_bytes:
                    raise Blocked("workspace_quota")
                file = edit or uid()
                if edit:
                    if not t.run(
                        """UPDATE artifacts SET version=version+1 WHERE id=? AND workspace=?
                           AND version=? AND deleted IS NULL AND expires>?""",
                        (file, space, expected, t.now),
                    ):
                        raise Blocked("version_conflict")
                else:
                    if (
                        t.scalar(
                            "SELECT count(*) FROM artifacts WHERE workspace=? AND deleted IS NULL",
                            (space,),
                        )
                        >= 500
                    ):
                        raise Blocked("workspace_quota")
                    if not t.run(
                        "INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?,?,?,?,1,?,?,NULL,?)",
                        (
                            file,
                            space,
                            w.scope.key,
                            name,
                            ext,
                            source,
                            parent,
                            t.now,
                            t.now + 86400 * self.catalog.settings.limits.retention_days,
                            w.id,
                        ),
                    ):
                        raise Blocked("name_conflict")
                digest = hashlib.sha256(blob).hexdigest()
                t.run(
                    "INSERT INTO artifact_versions VALUES(?,?,?,?,?,?,?)",
                    (file, expected + 1, len(blob), digest, key, origin, t.now),
                )
                t.audit(w.scope.key, "artifact", file, "edited" if edit else "created")
                return Result("success", "stored", public(self.find(t, w, file)), verified=True)

            try:
                return await self.store.write(commit)
            except Blocked:
                self.blobs.path(key).unlink(missing_ok=True)
                raise

    async def handle(self, w: Work, name: str, a: Data, slot: str) -> Result:
        if not self.cfg.enabled:
            raise Blocked("files_disabled")
        if name == "file_create":
            return await self.save(
                w, slot, a["visibility"], a["name"], a["format"], a["text_content"].encode()
            )
        if name == "attachment_import":
            return await self.attachment(w, a, slot)
        if name in {"file_list", "file_search"}:
            return await self.list_files(w, a)
        file = a["file_id"]
        row = await self.store.read(lambda t: self.find(t, w, file, a.get("version")))
        fmt = row["format"]
        shared = row["workspace"].startswith("guild:")
        if name == "file_stat":
            return Result("success", "metadata", public(row))
        if name in {"file_read", "file_extract_text"}:
            raw = await self.content(row)
            text = raw.decode("utf-8-sig")
            if a.get("byte_start") is not None or a.get("byte_end") is not None:
                text = raw[a.get("byte_start") : a.get("byte_end")].decode(errors="replace")
            elif name == "file_read":
                text = "".join(text.splitlines(keepends=True)[a["start_line"] - 1 : a["end_line"]])
            limit = a.get("limit") or a["max_chars"]
            return Result(
                "success",
                "untrusted_file",
                {"text": text[:limit], "version": row["selected"], "truncated": len(text) > limit},
            )
        if name == "file_copy":
            if not shared and a["destination_scope"] == "guild":
                raise Blocked("visibility_widening")
            return await self.save(
                w,
                slot,
                a["destination_scope"],
                a["destination_name"],
                fmt,
                await self.content(row),
                source="copy",
                parent=file,
            )
        if name == "file_export":
            return await self.export(w, row, slot)
        if shared and row["source_scope"] != w.scope.key:
            raise Blocked("read_only")
        if name == "file_edit":
            return await self.save(
                w,
                slot,
                "guild" if shared else "session",
                row["name"],
                fmt,
                a["replace_text"].encode(),
                edit=file,
                expected=a["expected_version"],
            )
        if name == "file_delete":

            def remove(t: Tx) -> Result:
                self.find(t, w, file)
                if not t.run(
                    "UPDATE artifacts SET deleted=? WHERE id=? AND version=?",
                    (t.now, file, a["expected_version"]),
                ):
                    raise Blocked("version_conflict")
                t.audit(w.scope.key, "artifact", file, "deleted")
                return Result("success", "deleted", verified=True)

            return await self.store.write(remove)
        raise Blocked("unknown_tool")

    async def list_files(self, w: Work, a: Data) -> Result:
        def listing(t: Tx) -> list[Data]:
            space = self.workspace(t, w, a["scope"])
            return t.all(
                """SELECT a.*,v.size,v.digest,v.blob FROM artifacts a JOIN artifact_versions v
                   ON a.id=v.file AND a.version=v.version WHERE a.workspace=? AND deleted IS NULL
                   AND expires>? AND substr(a.name,1,length(?))=? ORDER BY a.name,a.id LIMIT 20 OFFSET ?""",
                (space, t.now, a["prefix"], a["prefix"], a["cursor"]),
            )

        rows = await self.store.read(listing)
        items = []
        scanned = 0
        for row in rows:
            scanned += 1
            if "query" in a:
                text = (await self.content(row)).decode("utf-8-sig")
                if a["query"].casefold() not in text.casefold():
                    continue
            items.append(public(row))
            if len(items) >= a.get("limit", 20):
                break
        return Result("success", "files", {"items": items, "cursor": a["cursor"] + scanned})

    async def attachment(self, w: Work, a: Data, slot: str) -> Result:
        channel = self.catalog.settings.channel(w.scope)
        if not channel.attachments:
            raise Blocked("attachment_denied")

        def authorize(t: Tx) -> None:
            charge(t, w, self.catalog.effects.queue)
            if not any(
                e["message_id"] == a["discord_message_id"]
                and a["attachment_id"] in unpack(e["attachments"])
                for e in evidence(t, w.scope, w.refs)
            ):
                raise Blocked("not_found")

        await self.store.write(authorize)
        name, mime, blob = await self.catalog.effects.transport.attachment(
            w.scope, a["discord_message_id"], a["attachment_id"], self.cfg.max_bytes
        )
        _, ext = filename(name)
        validate(blob, ext, self.cfg.max_bytes, mime)
        return await self.save(w, slot, "session", name, ext, blob, source="attachment")

    async def export(self, w: Work, row: Data, slot: str) -> Result:
        def grant(t: Tx) -> Result:
            self.find(t, w, row["id"])
            origin = w.id + ":" + slot
            t.run(
                "INSERT OR IGNORE INTO exports VALUES(?,?,?,?,?,?)",
                (
                    uid(),
                    w.scope.key,
                    row["id"],
                    row["version"],
                    origin,
                    min(row["expires"], t.now + 3600),
                ),
            )
            token = t.scalar("SELECT id FROM exports WHERE origin=?", (origin,))
            t.audit(w.scope.key, "artifact", row["id"], "prepared")
            return Result(
                "success",
                "operator_download_prepared",
                {"export_id": token, "version": row["version"]},
            )

        return await self.store.write(grant)

    async def download(self, scope: Scope, export_id: str) -> tuple[str, bytes]:
        if not self.cfg.enabled:
            raise Blocked("not_found")
        self.catalog.settings.guild(scope)

        def find(t: Tx) -> Data:
            return t.require(
                """SELECT a.name,a.format,v.blob,v.digest FROM exports e
                   JOIN artifacts a ON a.id=e.file JOIN artifact_versions v ON v.file=e.file AND v.version=e.version
                   WHERE e.scope=? AND e.id=? AND a.deleted IS NULL AND e.expires>? AND a.expires>?""",
                (scope.key, export_id, t.now, t.now),
            )

        async with self.lock:
            row = await self.store.read(find)
            return row["name"], export_bytes(row["format"], await self.content(row))

    async def cleanup(self) -> int:
        if not self.cfg.enabled:
            return 0

        def clean(t: Tx) -> set[str]:
            t.run(
                "UPDATE artifacts SET deleted=? WHERE expires<=? AND deleted IS NULL",
                (t.now, t.now),
            )
            t.run("DELETE FROM exports WHERE expires<=?", (t.now,))
            t.run(
                "DELETE FROM artifact_versions WHERE file IN (SELECT id FROM artifacts WHERE deleted IS NOT NULL)"
            )
            return {r["blob"] for r in t.all("SELECT blob FROM artifact_versions")}

        async with self.lock:
            known = await self.store.write(clean)
            return await asyncio.to_thread(self.blobs.collect, known)
