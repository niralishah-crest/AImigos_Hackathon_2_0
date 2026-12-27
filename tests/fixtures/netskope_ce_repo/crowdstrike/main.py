"""CrowdStrike CTE plugin (trimmed from netskopeoss/ta_cloud_exchange_plugins)."""

from netskope.integrations.cte.models import Indicator, IndicatorType
from netskope.integrations.cte.plugin_base import PluginBase, PushResult

from .utils.crowdstrike_constants import API_ENDPOINTS, PAGE_SIZE
from .utils.crowdstrike_helper import CrowdStrikePluginHelper


class CrowdStrikePlugin(PluginBase):
    def __init__(self, name, *args, **kwargs):
        super().__init__(name, *args, **kwargs)
        self.crowdstrike_helper = CrowdStrikePluginHelper(logger=self.logger)

    def _headers(self):
        base_url = self.configuration.get("base_url")
        return self.crowdstrike_helper.get_auth_header(
            self.configuration.get("client_id"), self.configuration.get("client_secret"), base_url
        )

    def _pull_iocs_from_ioc_management(self, base_url):
        query_endpoint = API_ENDPOINTS.get("pull_ioc_management").format(
            base_url
        )
        indicators = []
        offset = 0
        while True:
            resp_json = self.crowdstrike_helper.api_helper(
                logger_msg="pulling IoCs",
                url=query_endpoint,
                method="GET",
                params={"limit": PAGE_SIZE, "offset": offset},
                headers=self._headers(),
            )
            for resource in resp_json.get("resources", []):
                indicators.append(
                    Indicator(
                        value=resource.get("value"),
                        type=IndicatorType.SHA256,
                        firstSeen=resource.get("created_on"),
                        comments=resource["description"],
                    )
                )
            if not resp_json.get("resources"):
                break
            offset += PAGE_SIZE
        return indicators

    def pull(self):
        base_url = self.configuration.get("base_url")
        return self._pull_iocs_from_ioc_management(base_url)

    def _push_indicators_to_ioc_management(self, base_url, payload):
        self.crowdstrike_helper.api_helper(
            logger_msg="sharing IoCs",
            url=f"{base_url}/iocs/entities/indicators/v1",
            method="POST",
            json=payload,
            headers=self._headers(),
        )

    def _execute_isolate_remediate_workflow(self, base_url, indicators):
        device_ids = self.crowdstrike_helper.api_helper(
            logger_msg="querying devices",
            url=API_ENDPOINTS["devices"].format(base_url),
            headers=self._headers(),
        )
        self.crowdstrike_helper.api_helper(
            logger_msg="containing hosts",
            url=API_ENDPOINTS["device_actions"].format(base_url),
            method="POST",
            json={"ids": device_ids},
            headers=self._headers(),
        )

    def _tag_hosts(self, indicators):
        url = self.configuration.get("tag_url")
        self.crowdstrike_helper.api_helper(logger_msg="tagging", url=url, method="POST")

    def push(self, indicators, action_dict, source=None, business_rule=None, plugin_name=None):
        base_url = self.configuration.get("base_url")
        action_value = action_dict.get("value")
        if action_value == "action":
            self._push_indicators_to_ioc_management(base_url, [i.value for i in indicators])
        elif action_value == "isolate_remediate_action":
            self._execute_isolate_remediate_workflow(base_url, indicators)
        elif action_value == "tag":
            self._tag_hosts(indicators)
        return PushResult(success=True, message="done")

    def get_actions(self):
        return [
            ActionWithoutParams(label="Perform Action", value="action"),
            ActionWithoutParams(
                label="Isolate/Remediate Hosts",
                value="isolate_remediate_action",
            ),
            ActionWithoutParams(label="Tag Hosts", value="tag"),
        ]
