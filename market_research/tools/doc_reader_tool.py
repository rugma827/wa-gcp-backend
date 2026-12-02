"""Doc Reader Tool — Reads files from GCS input-docs/ or local input-docs/ for sector-reader."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

from market_research.config import (
    GCS_BUCKET,
    GCS_INPUT_DOCS_PREFIX,
    INPUT_DOCS_DIR,
    get_gcs_bucket,
)

logger = logging.getLogger(__name__)


def doc_reader_tool(filename: str = "") -> str:
    """Read and extract text from files in the input-docs/ store (GCS or local).

    If filename is provided, reads that specific file.
    If filename is empty, lists all available files in input-docs/.

    Args:
        filename: Name of file to read (e.g. 'sector-report.pdf').
                  Empty string to list available files.

    Returns:
        JSON with extracted text content or file listing.
    """
    # List mode
    if not filename:
        gcs_files = _list_gcs_docs()
        local_files = (
            [f.name for f in INPUT_DOCS_DIR.iterdir() if f.is_file()]
            if INPUT_DOCS_DIR.exists()
            else []
        )
        combined = sorted(set(gcs_files + local_files))
        if not combined and not INPUT_DOCS_DIR.exists() and not GCS_BUCKET:
            return json.dumps({"error": "input-docs/ directory not found"})
        return json.dumps({"available_files": combined, "count": len(combined)})

    # Path-traversal guard
    safe_name = Path(filename).name
    if not safe_name or safe_name != filename.strip():
        return json.dumps({"error": f"Invalid filename: {filename}"})

    # Try GCS first if configured
    if GCS_BUCKET:
        try:
            bucket = get_gcs_bucket()
            blob = bucket.blob(f"{GCS_INPUT_DOCS_PREFIX}/{safe_name}")
            if blob.exists():
                raw_bytes = blob.download_as_bytes()
                text = _extract_text_bytes(raw_bytes, Path(safe_name).suffix.lower())
                return json.dumps({
                    "filename": safe_name,
                    "content": text,
                    "char_count": len(text),
                })
        except Exception as e:
            logger.debug("GCS doc lookup skipped for %s: %s", safe_name, e)

    # Local fallback
    if not INPUT_DOCS_DIR.exists():
        return json.dumps({"error": f"File not found: {safe_name}"})

    filepath = INPUT_DOCS_DIR / safe_name
    if not filepath.exists():
        return json.dumps({"error": f"File not found: {safe_name}"})

    try:
        text = _extract_text(filepath)
        return json.dumps({
            "filename": safe_name,
            "content": text,
            "char_count": len(text),
        })
    except Exception as e:
        return json.dumps({"error": f"Failed to read {safe_name}: {str(e)}"})


def _list_gcs_docs() -> list[str]:
    """List filenames under GCS_INPUT_DOCS_PREFIX, returning [] on error."""
    if not GCS_BUCKET:
        return []
    try:
        bucket = get_gcs_bucket()
        prefix = f"{GCS_INPUT_DOCS_PREFIX.rstrip('/')}/"
        return [
            blob.name[len(prefix):]
            for blob in bucket.list_blobs(prefix=prefix)
            if blob.name[len(prefix):] and "/" not in blob.name[len(prefix):]
        ]
    except Exception as e:
        logger.debug("GCS input-docs listing skipped: %s", e)
        return []


def _extract_text(filepath: Path) -> str:
    """Extract text content based on file extension."""
    return _extract_text_bytes(filepath.read_bytes(), filepath.suffix.lower())


def _extract_text_bytes(data: bytes, suffix: str) -> str:
    """Extract text content from raw bytes based on file extension."""
    if suffix in (".txt", ".md"):
        return data.decode("utf-8", errors="ignore")

    if suffix == ".pdf":
        return _read_pdf_bytes(data)

    if suffix == ".docx":
        return _read_docx_bytes(data)

    return data.decode("utf-8", errors="ignore")


def _read_pdf_bytes(data: bytes) -> str:
    """Extract text from PDF bytes using PyPDF2."""
    from PyPDF2 import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for page in reader.pages:
        text = page.extract_text()
        if text:
            pages.append(text)
    return "\n\n".join(pages)


def _read_docx_bytes(data: bytes) -> str:
    """Extract text from DOCX bytes using python-docx."""
    from docx import Document

    doc = Document(io.BytesIO(data))
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n\n".join(paragraphs)
