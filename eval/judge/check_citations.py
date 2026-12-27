"""Check every citation in live_results.json: the quoted text must exist in the raw source file, at the cited line."""
import json, re, sys
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
HERE = Path(__file__).parent
ROOTS = {"Azure/Azure-Sentinel": "sentinel", "demisto/content": "xsoar", "elastic/integrations": "elastic",
         "DataDog/integrations-core": "datadog", "netskopeoss/ta_cloud_exchange_plugins": "netskope_ce"}
norm = lambda s: re.sub(r"\W+", "", s or "").lower()

def check(c):
    url = c.get("url") or ""; line = (c.get("lines") or [None])[0]
    if "splunkbase.splunk.com/app/" in url:
        p = Path("data/raw/splunkbase") / url.rstrip("/").split("/")[-1] / "app.json"
    else:
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/(?:blob|tree)/[^/]+/([^#]+)", url)
        if not m: return "no usable url"
        repo, path = m[1], unquote(m[2])
        p = Path("data/raw") / (ROOTS[repo] if repo in ROOTS else "splunk_soar/" + repo.split("/")[1]) / path
        a = re.search(r"#L(\d+)", url); line = int(a[1]) if a else line
    if not p.is_file(): return "file not found"
    t = p.read_text(encoding="utf-8-sig", errors="replace"); q = c.get("quote") or c.get("snippet") or ""
    parts = [norm(x)[:60] for x in q.split(" ... ") if len(norm(x)) > 5]
    if not parts: return "file ok, no quote"
    ls = t.splitlines()
    if line and any(norm(x) [:60] in norm("".join(ls[line - 1:line + 2])) for x in [q]): return "quote at cited line"
    return "quote in file" + (", other line" if line else "") if any(x in norm(t) for x in parts) else "quote not in file"

if __name__ == "__main__":
    res = json.loads((HERE / "live_results.json").read_text(encoding="utf-8")); out = {}; tot = Counter()
    for k, v in res.items():
        r = Counter(check(c) for c in v["response"].get("citations") or []); out[k] = dict(r); tot += r
    print(tot); [print(k, v) for k, v in out.items() if set(v) - {"quote at cited line", "quote in file"}]
    (HERE / "citation_check.json").write_text(json.dumps({"total": dict(tot), "by_question": out}, indent=1), encoding="utf-8")
