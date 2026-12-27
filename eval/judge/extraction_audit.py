"""Independent extraction audit: re-reads the raw vendor files with its own simple logic (it does not
import the atlas parsers) and compares population-level facts with the knowledge store.

Run from the repo root:  .venv/Scripts/python eval/judge/extraction_audit.py
"""
import json, re, sqlite3, sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAW = Path("data/raw")
db = sqlite3.connect("file:data/atlas.db?mode=ro", uri=True)
rows = []       # (check, platform, compared, matched)
mism = defaultdict(list)


def rec(check, platform, pairs):
    """pairs: list of (unit, expected_from_raw, value_in_store)"""
    ok = sum(1 for _, a, b in pairs if a == b)
    rows.append({"check": check, "platform": platform, "compared": len(pairs), "matched": ok})
    mism[f"{platform} / {check}"] += [(u, a, b) for u, a, b in pairs if a != b]


def store(platform):
    q = """select i.id,u.path,i.name,i.version,i.first_release_date from integrations i
           join integration_units u on u.id=i.unit_id join platforms p on p.id=i.platform_id where p.name=?"""
    return {Path(r[1]).name: r for r in db.execute(q, (platform,))}


def kinds(iid):
    return Counter(k for (k,) in db.execute("select content_kind from use_cases where integration_id=?", (iid,)))


def read(p):
    return p.read_text(encoding="utf-8-sig", errors="replace")


def iso(s):
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s or "")
    return m.group(1) if m else None


# --- Microsoft Sentinel -------------------------------------------------------------------------
def sentinel(folder):
    meta = folder / "SolutionMetadata.json"
    out = {"pub": None, "rules": 0, "hunts": 0, "eps": []}
    if meta.exists():
        m = re.search(r'"firstPublishDate"\s*:\s*"([^"]*)"', read(meta))
        out["pub"] = iso(m.group(1)) if m else None
    for d, key in (("Analytic Rules", "rules"), ("Hunting Queries", "hunts")):
        # Folder names vary ("Analytics Rules", "analytic rules"); XDR copies live in their own folder.
        for p in folder.iterdir():
            if p.is_dir() and p.name.lower().replace(" ", "").startswith(d.lower().split()[0][:7]):
                out[key] += sum(1 for f in p.rglob("*") if f.suffix.lower() in (".yaml", ".yml"))
    dc = folder / "Data Connectors"
    if dc.is_dir():
        for f in dc.rglob("*.json"):
            if "azuredeploy" in f.name.lower() or "maintemplate" in f.name.lower():
                continue
            for m in re.finditer(r'"apiEndpoint"\s*:\s*"((?:[^"\\]|\\.)*)"', read(f)):
                out["eps"].append((f.name, m.group(1)))
    return folder.name, out


st = store("Microsoft Sentinel")
with ThreadPoolExecutor(16) as ex:
    raw = dict(ex.map(sentinel, [d for d in (RAW / "sentinel/Solutions").iterdir() if d.is_dir()]))
both = [n for n in raw if n in st]
print("sentinel folders", len(raw), "in store", len(st), "not indexed:", sorted(set(raw) - set(st)))
rec("First publish date", "Microsoft Sentinel", [(n, raw[n]["pub"], st[n][4] or None) for n in both if raw[n]["pub"]])
k = {n: kinds(st[n][0]) for n in both}
rec("Analytic rule count", "Microsoft Sentinel", [(n, raw[n]["rules"], k[n]["analytic_rule"]) for n in both if raw[n]["rules"] or k[n]["analytic_rule"]])
rec("Hunting query count", "Microsoft Sentinel", [(n, raw[n]["hunts"], k[n]["hunting_query"]) for n in both if raw[n]["hunts"] or k[n]["hunting_query"]])
pairs = []
for n in both:
    if raw[n]["eps"]:
        have = " ".join(p.lower() for (p,) in db.execute("select path_raw||' '||path_normalized from api_endpoints where integration_id=?", (st[n][0],)))
        for f, e in raw[n]["eps"]:
            segs = [s.lower() for s in re.findall(r"/([A-Za-z][A-Za-z0-9_.\-]{2,})", re.sub(r"^\w+://[^/]+", "", e))]
            if segs:
                pairs.append((f"{n}/{f}: {e[:90]}", True, segs[-1] in have))
rec("CCF apiEndpoint captured", "Microsoft Sentinel", pairs)

# Items the solution manifests list, against items stored
listed = lost = 0; empty = []
for n in both:
    for m in [f for f in (RAW / "sentinel/Solutions" / n).glob("[Dd]ata/Solution_*.json")][:1]:
        try: doc = json.loads(read(m))
        except ValueError: continue
        count = sum(len(doc.get(x) or []) for x in ("Data Connectors", "Analytic Rules", "Hunting Queries", "Playbooks", "Workbooks", "Parsers") if isinstance(doc.get(x) or [], list))
        listed += count
        if count and not sum(k[n].values()): lost += count; empty.append(n)
print(f"manifest items listed {listed}; in solutions stored with zero use cases: {lost} items in {len(empty)} solutions")

# --- Cortex XSOAR ---------------------------------------------------------------------------------
import yaml
Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
st = store("Cortex XSOAR"); v = []; c = []; cmds = []
for n, r in st.items():
    p = RAW / "xsoar/Packs" / n
    m = json.loads(read(p / "pack_metadata.json"))
    v.append((n, m["currentVersion"], r[3])); c.append((n, iso(m.get("created")), r[4]))
    names = set()
    for f in (p / "Integrations").rglob("*.yml") if (p / "Integrations").is_dir() else []:
        try: y = yaml.load(read(f), Loader)
        except Exception: continue
        if y.get("deprecated"): continue
        names |= {x["name"] for x in (y.get("script") or {}).get("commands") or [] if not x.get("deprecated")}
    have = {x for (x,) in db.execute("select native_name from use_cases where integration_id=?", (r[0],))}
    cmds += [(f"{n}: {x}", True, x in have) for x in names]
rec("Version", "Cortex XSOAR", v); rec("First release date", "Cortex XSOAR", c)
rec("Non-deprecated command captured", "Cortex XSOAR", cmds)

# --- Splunk SOAR ----------------------------------------------------------------------------------
st = store("Splunk SOAR"); v = []; a = []
for n, r in st.items():
    for f in (RAW / "splunk_soar" / n).glob("*.json"):
        try: j = json.loads(read(f))
        except Exception: continue
        if "actions" not in j: continue
        v.append((n, j["app_version"], r[3]))
        have = {x for (x,) in db.execute("select native_name from use_cases where integration_id=?", (r[0],))}
        a += [(f"{n}: {x['action']}", True, x["action"] in have) for x in j["actions"] if x["action"] != "test connectivity"]
rec("Version (JSON-manifest apps)", "Splunk SOAR", v); rec("Action captured (JSON-manifest apps)", "Splunk SOAR", a)

# --- Elastic / Netskope / Splunkbase --------------------------------------------------------------
st = store("Elastic Security"); v = []; s = []
for n, r in st.items():
    m = re.search(r'^version:\s*"?([^"\s]+)', read(RAW / "elastic/packages" / n / "manifest.yml"), re.M)
    v.append((n, m.group(1), r[3]))
    ds = RAW / "elastic/packages" / n / "data_stream"
    paths = " ".join(x for (x,) in db.execute("select distinct file_path from evidence where integration_id=? and fact_table='use_cases'", (r[0],)))
    s += [(f"{n}: {d.name}", True, f"/data_stream/{d.name}/" in paths) for d in ds.iterdir() if d.is_dir()] if ds.is_dir() else []
rec("Version", "Elastic Security", v); rec("Data stream captured", "Elastic Security", s)
st = store("Netskope Cloud Exchange")
rec("Version", "Netskope Cloud Exchange", [(n, json.loads(read(RAW / "netskope_ce" / n / "manifest.json")).get("version"), r[3]) for n, r in st.items()])
st = store("Splunk"); v = []; d = []
for n, r in st.items():
    j = json.loads(read(RAW / "splunkbase" / n / "app.json"))
    v.append((n, j["title"], r[2])); 
    rel = sorted(j.get("releases") or [], key=lambda x: x["published_time"] or "")
    if rel: d.append((n, rel[-1]["title"], r[3]))
rec("Title", "Splunk", v); rec("Latest version", "Splunk", d)

for x in rows: print(f"{x['platform']:25} {x['check']:40} {x['matched']}/{x['compared']}  {x['matched']/max(1,x['compared']):.1%}")
for key, items in mism.items():
    if items: print("\n--", key, len(items)); [print("   ", i) for i in items[:9]]
Path("eval/judge/extraction_audit.json").write_text(json.dumps({"rows": rows, "manifest_items": listed, "lost_items": lost, "empty_solutions": empty, "mismatches": {k: v[:50] for k, v in mism.items() if v}}, indent=1), encoding="utf-8")
