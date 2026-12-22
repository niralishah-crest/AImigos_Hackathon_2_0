"""Endpoint path normalisation so the same API compares equal across integrations.

Examples:
    https://{{domainname}}/api/v1/logs?limit=1000            -> /api/v1/logs
    [[concat(parameters('url'), '/web/api/', 'v2.1', '/x')]  -> /web/api/v2.1/x
    https://api.crowdstrike.com/devices/entities/@{id}/v2    -> /devices/entities/{id}/v2
"""

import re

_ARM_REFERENCE = re.compile(r"(?:parameters|variables)\('[^']*'\)")
_QUOTED_LITERAL = re.compile(r"'([^']*)'")
_LOGIC_APP_EXPRESSION = re.compile(r"@\{[^}]*\}|@\w+\([^)]*\)")
_TEMPLATE_PLACEHOLDER = re.compile(r"\{\{[^}]*\}\}|\{_[^}]*\}|\[\[?[^\]]*\]\]?")
_SCHEME_HOST = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<host>[^/?#]*)", re.IGNORECASE)
_ID_SEGMENT = re.compile(r"^(\{[^}]*\}|\d+|[0-9a-f]{16,}|[0-9a-f-]{32,36})$", re.IGNORECASE)

PLACEHOLDER = "{param}"


def _resolve_arm_concat(value: str) -> str:
    if "concat(" not in value:
        return value
    without_references = _ARM_REFERENCE.sub("", value)
    return "".join(_QUOTED_LITERAL.findall(without_references))


def split_endpoint(raw: str) -> tuple[str | None, str]:
    """Return (host, normalised_path). Host is None when it is a template or parameter."""
    value = _resolve_arm_concat(raw.strip())
    value = _LOGIC_APP_EXPRESSION.sub(PLACEHOLDER, value)
    value = _TEMPLATE_PLACEHOLDER.sub(PLACEHOLDER, value)

    host: str | None = None
    match = _SCHEME_HOST.match(value)
    if match:
        raw_host = match.group("host")
        host = None if PLACEHOLDER in raw_host or not raw_host else raw_host.lower()
        value = value[match.end() :]
    elif value.startswith(PLACEHOLDER):
        value = value[len(PLACEHOLDER) :]

    path = re.split(r"[?#]", value, maxsplit=1)[0]
    segments = [segment for segment in path.split("/") if segment]
    normalised = ["{id}" if _ID_SEGMENT.match(segment) else segment.lower() for segment in segments]
    return host, "/" + "/".join(normalised)


_AUTH_TYPES = {
    "apikey": "APIKey",
    "oauth": "OAuth2",
    "oauth2": "OAuth2",
    "basic": "Basic",
    "bearer": "Bearer",
    "bearertoken": "Bearer",
    "managedserviceidentity": "ManagedServiceIdentity",
}


def normalise_auth_type(value: str | None) -> str | None:
    """Canonical auth type names, so 'apiKey' and 'APIKey' count as one ('JwtToken' etc. pass through)."""
    if not value:
        return None
    key = re.sub(r"[^a-z0-9]", "", value.lower()).removesuffix("token") or value.lower()
    if key in _AUTH_TYPES:
        return _AUTH_TYPES[key]
    full = re.sub(r"[^a-z0-9]", "", value.lower())
    return _AUTH_TYPES.get(full, value.strip())
