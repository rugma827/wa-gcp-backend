"""shared/gcp_auth.py — GCP identity token helper for service-to-service calls.

Cloud Run services with auth required (no allUsers binding) need an OIDC
identity token in the Authorization header. In Cloud Run this is fetched from
the metadata server automatically using the service's attached service account.
In local dev it falls back to google-auth ADC.
"""

import time
import urllib.request

_TOKEN_CACHE: dict[str, tuple[str, float]] = {}  # audience → (token, expiry_ts)
_TTL = 3300  # refresh 5 min before the 1-hour expiry


def get_identity_token(audience: str) -> str:
    """Return a valid OIDC identity token for the given audience URL.

    audience should be the base URL of the target Cloud Run service,
    e.g. 'https://wa-mcp-675909555324.us-west1.run.app'
    """
    token, expiry = _TOKEN_CACHE.get(audience, ("", 0.0))
    if token and time.time() < expiry:
        return token

    token = _fetch_token(audience)
    _TOKEN_CACHE[audience] = (token, time.time() + _TTL)
    return token


def _fetch_token(audience: str) -> str:
    # Try GCP metadata server first (works in Cloud Run)
    metadata_url = (
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts"
        f"/default/identity?audience={audience}&format=full"
    )
    try:
        req = urllib.request.Request(
            metadata_url, headers={"Metadata-Flavor": "Google"}
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.read().decode()
    except Exception:
        pass

    # Fallback: google-auth ADC (local dev with gcloud auth application-default login)
    import google.auth
    import google.auth.transport.requests
    from google.oauth2 import id_token

    try:
        request = google.auth.transport.requests.Request()
        return id_token.fetch_id_token(request, audience)
    except Exception as e:
        raise RuntimeError(
            f"Could not obtain identity token for {audience}. "
            f"In Cloud Run ensure a service account is attached. "
            f"Locally run: gcloud auth application-default login. Error: {e}"
        )
