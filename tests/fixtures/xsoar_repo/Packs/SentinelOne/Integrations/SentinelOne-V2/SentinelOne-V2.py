import demistomock as demisto  # noqa: F401
from CommonServerPython import *  # noqa: F401

URLS = {
    "THREATS": "threats",
    "BLOCKLIST": "restrictions",
}


class Client(BaseClient):
    def get_threats_request(self, threat_ids=None, cursor=None):
        params = {"ids": threat_ids, "cursor": cursor}
        response = self._http_request(method="GET", url_suffix=URLS["THREATS"], params=params, ok_codes=[200])
        return response.get("data", {})

    def disconnect_agents_request(self, agent_id):
        endpoint_url = "agents/actions/disconnect"
        payload = {"filter": {"ids": agent_id}}
        return self.http_request("POST", endpoint_url, json_data=payload)

    def add_hash_to_blocklist_request(self, value):
        body = {"data": {"value": value, "type": "black_hash"}}
        return self.http_request("POST", URLS["BLOCKLIST"], json_data=body)

    def http_request(self, method, url_suffix, json_data=None):
        return self._http_request(method=method, url_suffix=url_suffix, json_data=json_data, retries=3, backoff_factor=2)


def get_threats_command(client, args):
    return client.get_threats_request(args.get("threat_ids"))


def disconnect_agent_network_command(client, args):
    return client.disconnect_agents_request(args.get("agent_id"))


def add_hash_to_blocklist(client, args):
    return client.add_hash_to_blocklist_request(args.get("hash"))


def fetch_incidents(client, fetch_limit):
    return client.get_threats_request(cursor=None)


def main():
    params = demisto.params()
    client = Client(base_url=params.get("url"), verify=True)
    command = demisto.command()
    commands = {
        "sentinelone-get-threats": get_threats_command,
        "sentinelone-disconnect-agent": disconnect_agent_network_command,
        "sentinelone-add-hash-to-blocklist": add_hash_to_blocklist,
    }
    if command == "test-module":
        return_results("ok")
    elif command == "fetch-incidents":
        demisto.incidents(fetch_incidents(client, 10))
    elif command in commands:
        return_results(commands[command](client, demisto.args()))


if __name__ in ("__main__", "__builtin__", "builtins"):
    main()
