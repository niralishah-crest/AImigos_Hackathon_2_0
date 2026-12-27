"""CrowdStrike constants (trimmed)."""

MAX_API_CALLS = 4
DEFAULT_WAIT_TIME = 60
PAGE_SIZE = 1000
API_ENDPOINTS = {
    "pull_ioc_management": "{}/iocs/combined/indicator/v1",
    "devices": "{}/indicators/queries/devices/v1",
    "device_actions": "{}/devices/entities/devices-actions/v2",
}
