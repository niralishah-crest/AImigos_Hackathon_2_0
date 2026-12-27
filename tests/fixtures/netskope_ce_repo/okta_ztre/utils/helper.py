"""Okta plugin helper (trimmed)."""

import time

import requests

from .constants import DEFAULT_WAIT_TIME, MAX_API_CALLS


class OktaPluginHelper(object):
    def __init__(self, logger, log_prefix):
        self.logger = logger
        self.log_prefix = log_prefix

    def api_helper(
        self,
        logger_msg: str,
        url,
        method,
        params=None,
        data=None,
        headers=None,
        json=None,
        is_handle_error_required=True,
    ):
        for retry_counter in range(MAX_API_CALLS):
            response = requests.request(
                url=url,
                method=method,
                params=params,
                data=data,
                headers=headers,
                json=json,
            )
            if response.status_code == 429:
                retry_after = response.headers.get("x-rate-limit-reset")
                if retry_counter == MAX_API_CALLS - 1:
                    self.logger.error(f"{self.log_prefix}: rate limit exceeded while {logger_msg}")
                    raise Exception("rate limit")
                time.sleep(DEFAULT_WAIT_TIME)
                continue
            return response.json() if is_handle_error_required else response
