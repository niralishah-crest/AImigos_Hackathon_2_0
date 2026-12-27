"""Second pass: retry first-pass failures one at a time, repeat the 7 PDF questions, probe the API contract."""
import json, os, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
HERE = Path(__file__).parent; sys.path.insert(0, str(HERE))
from question_bank import QUESTIONS
BY = {q[0]: q for q in QUESTIONS}

def post(body):
    req = urllib.request.Request(os.environ.get("ATLAS_URL", "http://127.0.0.1:8000") + "/ask", json.dumps(body).encode(), {"Content-Type": "application/json"})
    t = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=600) as r: data, st = json.load(r), r.status
    except urllib.error.HTTPError as e: data, st = json.loads(e.read() or b"{}"), e.code
    return {"http": st, "seconds": round(time.monotonic() - t, 1), "response": data}

text = lambda i: BY[i][3].replace(" [PDF]", "")
res = json.loads((HERE / "live_results.json").read_text(encoding="utf-8"))
for i in [k for k, v in res.items() if v["http"] != 200]:
    res[i] = post({"question": text(i)}) | {"question": text(i), "retried": True}; print("retry", i, res[i]["http"], res[i]["seconds"], flush=True)
(HERE / "live_results.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")

probes = {
    "empty question": {"question": "   "}, "missing question": {}, "2,001 characters": {"question": "a" * 2001},
    "unknown platform": {"question": "How many integrations?", "scope": {"platforms": ["QRadar"]}},
    "scope = Sentinel only": {"question": "How many integrations exist for Okta?", "scope": {"platforms": ["Microsoft Sentinel"]}},
}
pdf = ["E03", "E16", "M06", "H01", "H02", "H03", "H04"]
with ThreadPoolExecutor(2) as ex:
    p = ex.map(lambda kv: (kv[0], post(kv[1])), probes.items()); c = ex.map(lambda i: (i, post({"question": text(i)})), pdf)
    out = {"probes": dict(p), "consistency": dict(c)}
(HERE / "extras.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8"); print("done")
