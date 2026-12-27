"""Ask multi-turn conversations on the live platform and save every turn to conversations.json.

Run from the repo root while `atlas serve` is up (ATLAS_URL if it is not on port 8000).
"""
import json
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

URL = os.environ.get("ATLAS_URL", "http://127.0.0.1:8000") + "/ask"
OKTA = "What does the Splunk SOAR integration for Okta do?"
CONVERSATIONS = {
    "H24": [OKTA, "Which of those actions change a user's password, and which endpoint does each one call?"],
    "H24 repeat": [OKTA, "Which of those actions change a user's password, and which endpoint does each one call?"],
    "Chain": ["How many integrations exist for CrowdStrike?", "And for SentinelOne?", "Which of those are on Splunk?"],
    "New subject": [OKTA, "How many integrations are indexed in total?"],
}


def talk(questions):
    conversation_id, turns = None, []
    for question in questions:
        body = {"question": question, "conversation_id": conversation_id}
        request = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=300) as reply:
            answer = json.load(reply)
        conversation_id = answer["conversation_id"]
        turns.append(answer)
    return turns


with ThreadPoolExecutor(4) as pool:
    results = dict(zip(CONVERSATIONS, pool.map(talk, CONVERSATIONS.values()), strict=True))
Path(__file__).with_name("conversations.json").write_text(
    json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8"
)
for name, turns in results.items():
    for turn in turns[1:]:
        print(f"\n### {name}: {turn['question']}  [{len(turn['citations'])} citations, {turn['usage']['input_tokens']} in]\n{turn['answer'][:1500]}")
