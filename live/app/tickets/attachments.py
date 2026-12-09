"""Ticket attachment validation and storage.

The extension is a hint, never the decision: an upload is accepted only when its
real bytes match an allowlisted type. Files are written under
``Settings.ticket_upload_dir`` with a random name, so an uploaded file name can
never influence the path on disk.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from fastapi import HTTPException, UploadFile


@dataclass(frozen=True, slots=True)
class StoredAttachment:
    """What was written to disk for one accepted upload."""

    stored_name: str
    original_name: str
    mime: str
    size_bytes: int


def _is_png(data: bytes) -> bool:
    return data.startswith(b"\x89PNG\r\n\x1a\n")


def _is_jpeg(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff")


def _is_webp(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _is_pdf(data: bytes) -> bool:
    return data.startswith(b"%PDF-")


def _is_text(data: bytes) -> bool:
    """``txt`` has no magic number: require decodable UTF-8 without NUL bytes."""
    if not data or b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


#: ``extension -> (stored mime, magic-byte/signature check)``.
ALLOWED_TYPES: dict[str, tuple[str, Callable[[bytes], bool]]] = {
    "png": ("image/png", _is_png),
    "jpg": ("image/jpeg", _is_jpeg),
    "jpeg": ("image/jpeg", _is_jpeg),
    "webp": ("image/webp", _is_webp),
    "pdf": ("application/pdf", _is_pdf),
    "txt": ("text/plain", _is_text),
}


def extension_of(filename: str | None) -> str:
    """Lower-case extension without the dot (``""`` when there is none)."""
    return Path(filename or "").suffix.lower().lstrip(".")


async def store_uploads(
    files: Sequence[UploadFile] | None,
    *,
    upload_dir: Path,
    max_files: int,
    max_bytes: int,
) -> list[StoredAttachment]:
    """Validate every upload and write it to ``upload_dir``.

    Raises ``422`` for too many/empty/unnamed files, ``413`` when a file is
    larger than ``max_bytes``, and ``415`` when the type or its signature is not
    allowed. Nothing is written unless the whole batch validates.
    """
    uploads = [item for item in (files or []) if item is not None]
    if not uploads:
        return []
    if len(uploads) > max_files:
        raise HTTPException(
            status_code=422, detail=f"at most {max_files} attachments per reply"
        )

    accepted: list[tuple[UploadFile, StoredAttachment, bytes]] = []
    for upload in uploads:
        original_name = (upload.filename or "").strip()
        if not original_name:
            raise HTTPException(status_code=422, detail="each attachment needs a file name")
        extension = extension_of(original_name)
        spec = ALLOWED_TYPES.get(extension)
        if spec is None:
            raise HTTPException(
                status_code=415,
                detail=(
                    f"{original_name}: file type .{extension or '?'} is not allowed "
                    "(png, jpg, webp, pdf, txt)"
                ),
            )
        mime, signature_ok = spec
        data = await upload.read(max_bytes + 1)
        if not data:
            raise HTTPException(status_code=422, detail=f"{original_name}: empty file")
        if len(data) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"{original_name}: larger than {max_bytes} bytes",
            )
        if not signature_ok(data):
            raise HTTPException(
                status_code=415,
                detail=(
                    f"{original_name}: content does not match a real .{extension} file"
                ),
            )
        accepted.append(
            (
                upload,
                StoredAttachment(
                    stored_name=f"{uuid.uuid4().hex}.{extension}",
                    original_name=original_name[:200],
                    mime=mime,
                    size_bytes=len(data),
                ),
                data,
            )
        )

    upload_dir.mkdir(parents=True, exist_ok=True)
    written: list[StoredAttachment] = []
    try:
        for _upload, attachment, data in accepted:
            (upload_dir / attachment.stored_name).write_bytes(data)
            written.append(attachment)
    except OSError:
        remove_stored(upload_dir, written)
        raise
    return written


def remove_stored(upload_dir: Path, attachments: Sequence[StoredAttachment]) -> None:
    """Best-effort cleanup of files written for a request that then failed."""
    for attachment in attachments:
        path = upload_dir / Path(attachment.stored_name).name
        try:
            path.unlink()
        except OSError:
            pass


def resolve_path(upload_dir: Path, stored_name: str) -> Path:
    """Path of a stored attachment; the file name is reduced to its basename."""
    return upload_dir / Path(stored_name).name
