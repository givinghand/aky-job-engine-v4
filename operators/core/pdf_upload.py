"""In-memory Buffer PDF upload & V18 SHA-256 verification utilities.

Cloud Capability Test 01 proved that disk-staged browser upload directories
(``browser_sandbox/uploads/``) are not provisioned in Google-managed Remote Agents,
whereas in-memory ``Buffer`` upload (``setInputFiles({name, mimeType, buffer})``)
and direct binary multipart uploads succeed reliably with exact SHA-256 integrity.

This module never modifies the V18 master CV engine (``src/aky_job_engine/adapters/documents.py``).
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .bridge_client import ApplicationPack

MAX_PDF_BYTES = 10 * 1024 * 1024  # 10 MiB safety cap


class PdfValidationError(ValueError):
    """Raised when a PDF buffer fails structural, size, or SHA-256 verification."""


@dataclass(frozen=True)
class InMemoryPdfPayload:
    """Validated in-memory PDF ready for cloud browser Buffer or HTTP multipart upload."""

    name: str
    buffer: bytes
    sha256: str
    size_bytes: int
    header_ascii: str
    mime_type: str = "application/pdf"

    def to_playwright_input_file(self) -> dict[str, Any]:
        """Return the exact payload expected by Playwright's ``locator.setInputFiles(...)``."""
        return {
            "name": self.name,
            "mimeType": self.mime_type,
            "buffer": self.buffer,
        }

    def to_base64_descriptor(self) -> dict[str, Any]:
        """JSON-serializable descriptor for passing in-memory PDF buffers across agent boundaries."""
        return {
            "name": self.name,
            "mimeType": self.mime_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "buffer_base64": base64.b64encode(self.buffer).decode("ascii"),
        }


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prepare_in_memory_pdf(
    name: str,
    data: bytes,
    *,
    expected_sha256: str | None = None,
    max_bytes: int = MAX_PDF_BYTES,
) -> InMemoryPdfPayload:
    """Validate PDF bytes in memory and verify optional V18 SHA-256 fingerprint."""
    clean_name = name.strip()
    if not clean_name or "/" in clean_name or "\\" in clean_name:
        raise PdfValidationError(f"Invalid PDF filename: {name!r}")
    if not clean_name.lower().endswith(".pdf"):
        raise PdfValidationError("Filename must end with .pdf")
    if not data:
        raise PdfValidationError("PDF buffer is empty")
    if len(data) > max_bytes:
        raise PdfValidationError(f"PDF buffer exceeds {max_bytes} byte limit")
    header = data[:5].decode("latin-1")
    if header != "%PDF-":
        raise PdfValidationError(f"Invalid PDF magic header: {header!r}")
    if b"%%EOF" not in data[-1024:]:
        raise PdfValidationError("Missing %%EOF trailer in PDF buffer")

    actual_sha256 = compute_sha256(data)
    if expected_sha256 is not None and actual_sha256.lower() != expected_sha256.lower():
        raise PdfValidationError(
            f"SHA-256 verification failed: expected {expected_sha256.lower()}, got {actual_sha256.lower()}"
        )

    return InMemoryPdfPayload(
        name=clean_name,
        buffer=data,
        sha256=actual_sha256,
        size_bytes=len(data),
        header_ascii=header,
    )


def is_pack_expired(expires_at: str, *, margin_seconds: float = 15.0, now: datetime | None = None) -> bool:
    """Return True if a signed pack URL timestamp is already expired or within margin_seconds."""
    raw = (expires_at or "").strip()
    if not raw:
        return False
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    return parsed <= current + timedelta(seconds=margin_seconds)


def accepts_pdf_format(accept_attr: str | None) -> bool:
    """Validate whether an HTML file input's accept attribute permits PDF uploads."""
    raw = (accept_attr or "").strip().lower()
    if not raw or "*/*" in raw:
        return True
    tokens = [tok.strip() for tok in raw.split(",") if tok.strip()]
    return any(tok in {".pdf", "application/pdf", "application/*"} for tok in tokens)


def verify_v18_pack_pdfs(
    pack: ApplicationPack,
    buffers_by_kind: dict[str, bytes],
    *,
    expected_job_id: int | None = None,
    expected_revision: int | None = None,
) -> dict[str, InMemoryPdfPayload]:
    """Verify V18 pack metadata (job_id, revision, master) and validate every PDF buffer against its SHA-256."""
    if expected_job_id is not None and pack.job_id != expected_job_id:
        raise PdfValidationError(f"PACK_JOB_ID_MISMATCH: expected {expected_job_id}, got {pack.job_id}")
    if expected_revision is not None and pack.revision != expected_revision:
        raise PdfValidationError(f"PACK_REVISION_MISMATCH: expected {expected_revision}, got {pack.revision}")
    if pack.master != "V18":
        raise PdfValidationError(f"Expected V18 master pack, received {pack.master!r}")
    verified: dict[str, InMemoryPdfPayload] = {}
    for pack_file in pack.files:
        if not pack_file.kind.endswith("_pdf"):
            continue
        if pack_file.kind not in buffers_by_kind:
            raise PdfValidationError(f"Missing downloaded buffer for pack file kind {pack_file.kind!r}")
        verified[pack_file.kind] = prepare_in_memory_pdf(
            pack_file.name,
            buffers_by_kind[pack_file.kind],
            expected_sha256=pack_file.sha256,
        )
    if "cv_pdf" not in verified:
        raise PdfValidationError("V18 pack is missing required cv_pdf artifact")
    return verified


def encode_multipart_form(
    fields: dict[str, str],
    files: dict[str, InMemoryPdfPayload],
) -> tuple[str, bytes]:
    """Build a binary-safe ``multipart/form-data`` request body completely in memory."""
    boundary = f"----AKYFormBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")
    for field_name, payload in files.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{field_name}"; filename="{payload.name}"\r\n'.encode())
        chunks.append(f"Content-Type: {payload.mime_type}\r\n\r\n".encode("ascii"))
        chunks.append(payload.buffer)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def generate_synthetic_v18_sized_pdf(
    *,
    label: str = "AKY-V4-SYNTHETIC-CV",
    pages: int = 3,
    target_min_bytes: int = 65_536,
) -> bytes:
    """Create a deterministic, valid multi-page synthetic PDF comparable in size to a V18 3-page CV.

    Contains strictly synthetic non-personal placeholder lines and is kept in memory only
    (never committed to Git).
    """
    objects: list[bytes] = []
    page_ids: list[int] = []

    # 1: Catalog, 2: Pages, 3: Font
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(b"PLACEHOLDER_PAGES")
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    next_id = 4
    pad_lines_per_page = max(1, (target_min_bytes // max(1, pages)) // 70 + 8)

    for page_index in range(1, pages + 1):
        page_obj_id = next_id
        content_obj_id = next_id + 1
        next_id += 2
        page_ids.append(page_obj_id)

        lines = [
            f"{label} | Page {page_index} of {pages} | SYNTHETIC TEST ARTIFACT ONLY",
            "Candidate: Synthetic Example Candidate (Non-Personal Test Profile)",
            "Notice: Generated dynamically in memory for AKY V4 Step 02 upload and SHA-256 verification.",
        ]
        stream_parts = ["BT", "/F1 10 Tf", "40 780 Td", "13 TL"]
        for i, line in enumerate(lines):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream_parts.append(f"({escaped}) Tj" if i == 0 else f"T* ({escaped}) Tj")
        # Add valid PDF comment padding inside the stream to reach V18-equivalent byte size cleanly.
        for pad_idx in range(pad_lines_per_page):
            stream_parts.append(f"% synthetic-v18-size-pad-p{page_index}-{pad_idx:05d}-" + ("A" * 48))
        stream_parts.append("ET")
        stream_bytes = ("\n".join(stream_parts) + "\n").encode("latin-1")

        objects.append(
            (
                f"{page_obj_id} 0 obj\n"
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj_id} 0 R >>\n"
                f"endobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{content_obj_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        )

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[1] = f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>\nendobj\n".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)
