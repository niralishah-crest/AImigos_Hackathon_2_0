"""Okta CRE plugin (trimmed from netskopeoss/ta_cloud_exchange_plugins)."""

from netskope.integrations.crev2.models import Action, ActionWithoutParams
from netskope.integrations.crev2.plugin_base import Entity, EntityField, EntityFieldType, PluginBase

from .utils.constants import APPLICATION_FIELD_MAPPING, PAGE_SIZE, USERS_FIELD_MAPPING
from .utils.helper import OktaPluginHelper


class OktaPlugin(PluginBase):
    def __init__(self, name, *args, **kwargs):
        super().__init__(name, *args, **kwargs)
        self.okta_helper = OktaPluginHelper(logger=self.logger, log_prefix="Okta")

    def get_entities(self) -> list:
        return [
            Entity(
                name="Users",
                fields=[
                    EntityField(name="User ID", type=EntityFieldType.STRING, required=True),
                    EntityField(name="Netskope Normalized Score", type=EntityFieldType.NUMBER),
                ],
            ),
            Entity(
                name="Applications",
                fields=[EntityField(name="ID", type=EntityFieldType.STRING, required=True)],
            ),
        ]

    def _fetch_users(self, base_url, headers):
        url_endpoint = f"{base_url}/api/v1/users"
        params = {"limit": PAGE_SIZE}
        records = []
        while True:
            resp = self.okta_helper.api_helper(
                logger_msg="fetching users",
                url=url_endpoint,
                method="GET",
                params=params,
                headers=headers,
                is_handle_error_required=False,
            )
            for user in resp.json():
                records.append(self._extract(user, USERS_FIELD_MAPPING))
            next_link = resp.links.get("next")
            if not next_link:
                break
            url_endpoint = next_link["url"]
        return records

    def _fetch_risk(self, base_url, headers, user_id):
        url = f"{base_url}/api/v1/users/{user_id}/risk"
        return self.okta_helper.api_helper(logger_msg="fetching risk", url=url, method="GET", headers=headers)

    def _fetch_apps(self, base_url, headers):
        url_endpoint = f"{base_url}/api/v1/apps"
        resp = self.okta_helper.api_helper(logger_msg="fetching apps", url=url_endpoint, method="GET", headers=headers)
        return [self._extract(app, APPLICATION_FIELD_MAPPING) for app in resp]

    def fetch_records(self, entity: str) -> list:
        base_url = self.configuration.get("url", "").strip().rstrip("/")
        headers = {"Authorization": f"SSWS {self.configuration.get('api_token')}"}
        if entity == "Users":
            return self._fetch_users(base_url, headers)
        elif entity == "Applications":
            return self._fetch_apps(base_url, headers)
        return []

    def update_records(self, entity: str, records: list) -> list:
        base_url = self.configuration.get("url", "").strip().rstrip("/")
        if entity == "Users":
            for record in records:
                record["risk"] = self._fetch_risk(base_url, {}, record["User ID"])
        return records

    def get_actions(self):
        return [
            ActionWithoutParams(label="Add to group", value="add"),
            ActionWithoutParams(label="Remove from group", value="remove"),
            ActionWithoutParams(label="No actions", value="generate"),
        ]

    def _add_to_group(self, base_url, group_id, user_id):
        url = f"{base_url}/api/v1/groups/{group_id}/users/{user_id}"
        self.okta_helper.api_helper(logger_msg="adding user to group", url=url, method="PUT")

    def _remove_from_group(self, base_url, group_id, user_id):
        url = f"{base_url}/api/v1/groups/{group_id}/users/{user_id}"
        self.okta_helper.api_helper(logger_msg="removing user from group", url=url, method="DELETE")

    def execute_action(self, action: Action):
        base_url = self.configuration.get("url", "").strip().rstrip("/")
        if action.value == "generate":
            return
        user_id = action.parameters.get("user_id")
        group_id = action.parameters.get("group")
        if action.value == "add":
            self._add_to_group(base_url, group_id, user_id)
        elif action.value == "remove":
            self._remove_from_group(base_url, group_id, user_id)

    def validate(self, configuration):
        url = f"{configuration.get('url')}/api/v1/users?limit=1"
        return self.okta_helper.api_helper(logger_msg="validating", url=url, method="GET")
