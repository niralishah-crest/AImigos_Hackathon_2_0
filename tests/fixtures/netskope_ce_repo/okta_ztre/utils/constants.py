"""Okta plugin constants (trimmed)."""

MODULE_NAME = "CRE"
PLATFORM_NAME = "Okta"
MAX_API_CALLS = 4
DEFAULT_WAIT_TIME = 60
PAGE_SIZE = 200
USERS_FIELD_MAPPING = {
    "User ID": {"key": "id"},
    "Primary Email": {"key": "profile.email"},
    "Status": {"key": "status"}
}
APPLICATION_FIELD_MAPPING = {
    "ID": {"key": "id"},
    "Name": {"key": "name"},
}
