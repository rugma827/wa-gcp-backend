"""GCS Tool — Upload report files, generate V4 signed URLs, and stream blobs."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Iterator, Optional

from market_research.config import (
    GCS_BUCKET,
    GCS_REPORT_PREFIX,
    GCS_SIGNED_URL_EXPIRY,
    GCS_SIGNING_SERVICE_ACCOUNT,
    OUTPUT_DIR,
    get_gcs_bucket,
)

logger = logging.getLogger(__name__)

_CONTENT_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def upload_report_file(filename: str) -> str | None:
    """Upload a generated file from OUTPUT_DIR to GCS and return its blob path.

    Args:
        filename: Name of the file in OUTPUT_DIR (e.g. 'primer-us-semis-1234abcd.docx').

    Returns:
        GCS blob path (e.g. 'market_research/reports/primer-us-semis-1234abcd.docx'),
        or None on failure.
    """
    safe_name = Path(filename).name
    filepath = OUTPUT_DIR / safe_name
    if not filepath.exists():
        logger.error("File not found for GCS upload: %s", filepath)
        return None

    blob_name = f"{GCS_REPORT_PREFIX}/{safe_name}"
    content_type = _CONTENT_TYPES.get(
        filepath.suffix.lower(), "application/octet-stream"
    )

    try:
        bucket = get_gcs_bucket()
        blob = bucket.blob(blob_name)
        blob.upload_from_filename(str(filepath), content_type=content_type)
        logger.info("Uploaded %s to gs://%s/%s", safe_name, GCS_BUCKET, blob_name)
        filepath.unlink(missing_ok=True)
        return blob_name
    except Exception as e:
        logger.error("GCS upload failed for %s: %s", safe_name, e)
        return None


def _resolve_signing_sa(credentials) -> Optional[str]:
    """Return service account email for IAM signBlob if available."""
    if GCS_SIGNING_SERVICE_ACCOUNT:
        return GCS_SIGNING_SERVICE_ACCOUNT
    sa_email = getattr(credentials, "service_account_email", None)
    if sa_email and sa_email != "default":
        return sa_email
    return None


def generate_download_url(
    blob_path: str,
    fallback_url: Optional[str] = None,
) -> str:
    """Generate a V4 signed GCS URL, falling back gracefully when ADC lacks signBlob."""
    bucket = get_gcs_bucket()
    blob = bucket.blob(blob_path)
    expiration = timedelta(seconds=GCS_SIGNED_URL_EXPIRY)

    # 1. Direct V4 signing (works when a service-account private key is loaded)
    try:
        return blob.generate_signed_url(
            version="v4",
            expiration=expiration,
            method="GET",
        )
    except Exception as direct_err:
        logger.debug("Direct V4 URL signing unavailable: %s", direct_err)

    # 2. IAM signBlob signing (works on Cloud Run / GCE metadata credentials)
    try:
        import google.auth
        from google.auth.transport.requests import Request

        credentials, _ = google.auth.default()
        if not credentials.valid:
            credentials.refresh(Request())
        sa_email = _resolve_signing_sa(credentials)
        if sa_email and credentials.token:
            return blob.generate_signed_url(
                version="v4",
                expiration=expiration,
                method="GET",
                service_account_email=sa_email,
                access_token=credentials.token,
            )
    except Exception as iam_err:
        logger.warning("IAM signBlob URL signing failed: %s", iam_err)

    # 3. Fallback (e.g., local user ADC in Cloud Shell without signBlob permission)
    if fallback_url:
        logger.info("Falling back to streaming download URL for %s", blob_path)
        return fallback_url

    raise RuntimeError(f"Unable to generate download URL for {blob_path}")


def stream_report_blob(blob_path: str, chunk_size: int = 65536) -> Iterator[bytes]:
    """Stream bytes of a GCS report blob in chunks."""
    bucket = get_gcs_bucket()
    blob = bucket.blob(blob_path)
    with blob.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            yield chunk
