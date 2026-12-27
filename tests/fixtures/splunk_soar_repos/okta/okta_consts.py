# File: okta_consts.py (trimmed fixture)
OKTA_BASE_URL = "base_url"
OKTA_API_TOKEN = "api_key"
OKTA_USERS_ENDPOINT = "/users"
OKTA_USER_ENDPOINT = OKTA_USERS_ENDPOINT + "/{user_id}"
OKTA_SUSPEND_ENDPOINT = "/users/{user_id}/lifecycle/suspend"
OKTA_SESSIONS_ENDPOINT = "/users/{}/sessions"
OKTA_MAX_RETRIES = 3
