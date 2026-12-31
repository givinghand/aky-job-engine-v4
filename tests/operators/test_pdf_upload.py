"""In-memory Buffer PDF upload & V18 SHA-256 verification tests (zero modification to V18 engine)."""

from __future__ import annotations

import base64
import hashlib

import pytest

from aky_job_engine.adapters import documents
from aky_job_engine.pipelines import compose
from aky_job_engine.pipelines.requirements import extract
from aky_job_engine.settings import Settings
from operators.core.bridge_client import ApplicationPack, PackFile
from operators.core.pdf_upload import (
    PdfValidationError,
    compute_sha256,
    encode_multipart_form,
    generate_synthetic_v18_sized_pdf,
    prepare_in_memory_pdf,
    verify_v18_pack_pdfs,
)


def test_in_memory_v18_sized_synthetic_pdf_validation_and_playwright_payload():
    raw = generate_synthetic_v18_sized_pdf(pages=3, target_min_bytes=70_000)
    assert len(raw) >= 65_000
    expected_sha = hashlib.sha256(raw).hexdigest()

    payload = prepare_in_memory_pdf("synthetic_v18_cv.pdf", raw, expected_sha256=expected_sha)
    assert payload.size_bytes == len(raw)
    assert payload.header_ascii == "%PDF-"
    assert payload.sha256 == expected_sha

    pw = payload.to_playwright_input_file()
    assert pw["name"] == "synthetic_v18_cv.pdf"
    assert pw["mimeType"] == "application/pdf"
    assert pw["buffer"] == raw

    b64 = payload.to_base64_descriptor()
    assert base64.b64decode(b64["buffer_base64"]) == raw
    assert b64["sha256"] == expected_sha

    ctype, body = encode_multipart_form({"job_id": "101"}, {"resume_pdf": payload})
    assert ctype.startswith("multipart/form-data; boundary=")
    assert raw in body


def test_pdf_validation_rejects_corrupt_mismatched_and_unsafe_inputs():
    valid = generate_synthetic_v18_sized_pdf(pages=1, target_min_bytes=2048)

    with pytest.raises(PdfValidationError, match="empty"):
        prepare_in_memory_pdf("a.pdf", b"")
    with pytest.raises(PdfValidationError, match="magic header"):
        prepare_in_memory_pdf("a.pdf", b"NOT-A-PDF\n%%EOF\n")
    with pytest.raises(PdfValidationError, match="%%EOF"):
        prepare_in_memory_pdf("a.pdf", b"%PDF-1.4\nbody-without-eof")
    with pytest.raises(PdfValidationError, match="SHA-256"):
        prepare_in_memory_pdf("a.pdf", valid, expected_sha256="0" * 64)
    with pytest.raises(PdfValidationError, match="Invalid PDF filename"):
        prepare_in_memory_pdf("../escape.pdf", valid)
    with pytest.raises(PdfValidationError, match="\\.pdf"):
        prepare_in_memory_pdf("resume.docx", valid)
    with pytest.raises(PdfValidationError, match="limit"):
        prepare_in_memory_pdf("big.pdf", valid, max_bytes=100)


def test_v18_engine_read_only_hash_verification_matches_pack():
    """Verify V18 master CV output from existing read-only documents.cv_pdf against verify_v18_pack_pdfs."""
    title = "Senior Contracts Manager"
    desc = "FIDIC contract administration, claims management, commercial risk and cost control."
    req = extract(title, desc)
    synth_settings = Settings(candidate_email="example@example.invalid", candidate_phone="+00 000")
    doc = compose.cv("CONTRACTS_COMMERCIAL", req, synth_settings, title, desc)
    v18_bytes = documents.cv_pdf(doc)
    v18_sha = compute_sha256(v18_bytes)
    assert len(v18_bytes) > 10_000 and v18_bytes.startswith(b"%PDF-")

    pack = ApplicationPack(
        job_id=101,
        application_id=1,
        revision=1,
        apply_url="https://example.invalid/jobs/101",
        cv_version=1,
        master="V18",
        content_hash=v18_sha,
        expires_at="2027-01-01T00:05:00Z",
        files=(
            PackFile(
                kind="cv_pdf",
                name="Example_CV_V18.pdf",
                sha256=v18_sha,
                url="https://example.supabase.co/storage/v1/object/sign/aky-private/jobs/101/v1/cv.pdf?token=t",
            ),
        ),
    )
    verified = verify_v18_pack_pdfs(pack, {"cv_pdf": v18_bytes})
    assert verified["cv_pdf"].sha256 == v18_sha
    assert verified["cv_pdf"].size_bytes == len(v18_bytes)

    with pytest.raises(PdfValidationError, match="SHA-256"):
        verify_v18_pack_pdfs(pack, {"cv_pdf": v18_bytes + b"\n%tampered\n%%EOF\n"})
