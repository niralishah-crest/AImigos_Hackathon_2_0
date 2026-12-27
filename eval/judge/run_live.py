"""Ask every judge question on the live platform (POST /ask) and save the raw responses.

Run from the repo root while `atlas serve` is up:
  .venv/Scripts/python eval/judge/run_live.py [--only E01,H03] [--workers 6]
Questions already answered in live_results.json are skipped, so a run can be resumed.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from question_bank import FOLLOW_UPS, QUESTIONS  # noqa: E402

OUT = HERE / "live_results.json"
URL = os.environ.get("ATLAS_URL", "http://127.0.0.1:8000") + "/ask"
lock = threading.Lock()


def ask(question, conversation_id=None):
    body = {"question": question} | ({"conversation_id": conversation_id} if conversation_id else {})
    request = urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            data, status = json.load(response), response.status
    except urllib.error.HTTPError as error:
        data, status = json.loads(error.read() or b"{}"), error.code
    return {"http": status, "seconds": round(time.monotonic() - started, 1), "response": data}


def run(item):
    qid, question = item[0], item[3].replace(" [PDF]", "")
    conversation = None
    if qid in FOLLOW_UPS:
        conversation = ask(FOLLOW_UPS[qid])["response"].get("conversation_id")
    result = ask(question, conversation) | {"question": question}
    with lock:
        results[qid] = result
        OUT.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
        print(qid, result["http"], f"{result['seconds']}s", len(results), flush=True)


parser = argparse.ArgumentParser()
parser.add_argument("--only", default="")
parser.add_argument("--workers", type=int, default=6)
args = parser.parse_args()
only = set(filter(None, args.only.split(",")))
results = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
todo = [q for q in QUESTIONS if (q[0] in only if only else results.get(q[0], {}).get("http") != 200)]
with ThreadPoolExecutor(args.workers) as pool:
    list(pool.map(run, todo))
