"""CrowdStrike helper (trimmed)."""

import time

import requests

from .crowdstrike_constants import DEFAULT_WAIT_TIME, MAX_API_CALLS


class CrowdStrikePluginHelper:
    def __init__(self, logger):
        self.logger = logger

    def api_helper(self, logger_msg: str, url: str, method: str = "GET", params=None, headers=None, json=None):
        for retry_counter in range(MAX_API_CALLS):
            response = requests.request(url=url, method=method, params=params, headers=headers, json=json)
            if response.status_code == 429:
                retry_after = response.headers.get("X-Ratelimit-Retryafter")
                if retry_after is None:
                    time.sleep(DEFAULT_WAIT_TIME)
                    continue
                time.sleep(int(retry_after))
                continue
            if response.status_code >= 400:
                self.logger.error(f"API error while {logger_msg}")
            return response.json()

    def get_auth_header(self, client_id, client_secret, base_url):
        auth_endpoint = f"{base_url}/oauth2/token"
        resp = self.api_helper(
            logger_msg="generating auth token",
            url=auth_endpoint,
            method="POST",
            params={"client_id": client_id, "client_secret": client_secret},
        )
        return {"Authorization": f"Bearer {resp.get('access_token')}"}
