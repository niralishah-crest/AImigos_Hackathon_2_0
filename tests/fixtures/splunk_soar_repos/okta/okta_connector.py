# File: okta_connector.py (trimmed fixture)
import time

import phantom.app as phantom
import requests
from phantom.action_result import ActionResult
from phantom.base_connector import BaseConnector

from okta_consts import *


class OktaConnector(BaseConnector):
    def _make_rest_call(self, endpoint, action_result, headers=None, params=None, json=None, method="get"):
        request_func = getattr(requests, method)
        url = f"{self._base_url}/api/v1{endpoint}"
        headers = {"Authorization": f"SSWS {self._api_token}"}
        for attempt in range(OKTA_MAX_RETRIES):
            r = request_func(url, json=json, headers=headers, params=params)
            if r.status_code == 429:
                time.sleep(int(r.headers.get("X-Rate-Limit-Reset", 1)))
                continue
            break
        if r.status_code >= 400:
            self.debug_print("Okta request failed", r.text)
        return phantom.APP_SUCCESS, r

    def _get_paginated_results(self, endpoint, limit, action_result, params=None):
        response_list = []
        while True:
            ret_val, response = self._make_rest_call(endpoint, action_result, params=params)
            response_list.extend(response.json())
            link_list_str = response.headers.get("link")
            if not link_list_str or '"next"' not in link_list_str:
                break
            params["after"] = link_list_str.split("after=")[1].split(">")[0]
        return response_list

    def _handle_test_connectivity(self, param):
        action_result = self.add_action_result(ActionResult(dict(param)))
        return self._make_rest_call("/users/me", action_result)

    def _handle_list_users(self, param):
        action_result = self.add_action_result(ActionResult(dict(param)))
        params = {"q": param.get("query", ""), "limit": 200}
        users = self._get_paginated_results(OKTA_USERS_ENDPOINT, param.get("limit"), action_result, params=params)
        for item in users:
            action_result.add_data(item)
        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_disable_user(self, param):
        action_result = self.add_action_result(ActionResult(dict(param)))
        endpoint = OKTA_SUSPEND_ENDPOINT.format(user_id=param["id"])
        ret_val, response = self._make_rest_call(endpoint, action_result, method="post")
        ret_val, user = self._make_rest_call(OKTA_USER_ENDPOINT.format(user_id=param["id"]), action_result)
        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_clear_user_sessions(self, param):
        action_result = self.add_action_result(ActionResult(dict(param)))
        ret_val, response = self._make_rest_call(OKTA_SESSIONS_ENDPOINT.format(param["id"]), action_result, method="delete")
        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_on_poll(self, param):
        action_result = self.add_action_result(ActionResult(dict(param)))
        ret_val, response = self._make_rest_call(self._state["next_link"], action_result)
        for event in response.json():
            artifact = {
                "name": "Okta event",
                "cef": {
                    "sourceAddress": event["client"]["ipAddress"],
                    "sourceUserName": event.get("actor", {}).get("alternateId"),
                    "act": event["eventType"],
                },
            }
            self.save_artifacts([artifact])
        return action_result.set_status(phantom.APP_SUCCESS)

    def handle_action(self, param):
        action_id = self.get_action_identifier()
        if action_id == "test_connectivity":
            return self._handle_test_connectivity(param)
        if action_id == "list_users":
            return self._handle_list_users(param)
        if action_id == "disable_user":
            return self._handle_disable_user(param)
        if action_id == "clear_user_sessions":
            return self._handle_clear_user_sessions(param)
        if action_id == "on_poll":
            return self._handle_on_poll(param)
        return phantom.APP_ERROR
