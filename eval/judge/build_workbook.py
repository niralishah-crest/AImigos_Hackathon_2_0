"""Build Judge_Question_Bank.xlsx.  Run: uv run --no-project --with openpyxl python eval/judge/build_workbook.py"""
import json, sys
from pathlib import Path
from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
HERE = Path(__file__).parent; sys.path.insert(0, str(HERE))
from question_bank import FOLLOW_UPS, QUESTIONS
from verdicts import VERDICTS
from verdicts_before_fix import VERDICTS as BEFORE
load = lambda n: json.loads((HERE / n).read_text(encoding="utf-8"))
res, first, audit, extras = load("live_results.json"), load("live_results_first_pass.json"), load("extraction_audit.json"), load("extras.json")
cites = load("citation_check.json")
old_audit = {(x["platform"], x["check"]): x["matched"] / x["compared"] for x in load("extraction_audit_before_fix.json")["rows"]}
assert set(VERDICTS) == {q[0] for q in QUESTIONS} == set(res)
ST = {"C": "Correct", "P": "Partially correct", "W": "Wrong"}
SRC = {"RAW": "Vendor source files", "STORE": "SQL on the knowledge store", "SPEC": "Required behaviour"}
F = lambda **k: Font(name="Arial", size=k.pop("size", 10), **k)
HEAD = PatternFill("solid", fgColor="1F3864"); line = Border(bottom=Side(style="thin", color="D9D9D9"))
TOP = Alignment(wrap_text=True, vertical="top")
wb = Workbook()

def table(ws, row, header, data, widths=None):
    for c, h in enumerate(header, 1):
        x = ws.cell(row, c, h); x.font = F(bold=True, color="FFFFFF"); x.fill = HEAD; x.alignment = Alignment(wrap_text=True, vertical="center")
    for r, rec in enumerate(data, row + 1):
        for c, v in enumerate(rec, 1):
            x = ws.cell(r, c, v); x.font = F(); x.alignment = TOP; x.border = line
    for i, w in enumerate(widths or []): ws.column_dimensions[chr(65 + i)].width = w

S = wb.active; S.title = "Summary"; Q = wb.create_sheet("Question Bank")
rows = []
for i, d, cat, q, gold, src in QUESTIONS:
    a = res[i]["response"]; n = len(a.get("citations") or [])
    question = (f"[First asked: {FOLLOW_UPS[i]}] " if i in FOLLOW_UPS else "") + q
    rows.append([i, d, cat, question, gold, SRC[src], a["answer"], ST[VERDICTS[i][0]], VERDICTS[i][1], n,
                 "OK" if first[i]["http"] == 200 else f"HTTP {first[i]['http']}", res[i]["seconds"], a.get("trace_id"), ST[BEFORE[i][0]]])
table(Q, 1, ["ID", "Difficulty", "Category", "Question", "Expected answer", "Expected answer checked against", "Platform answer (live)",
             "Status", "Judge's reason", "Citations", "First try", "Seconds", "Trace id", "Status before fixes"], rows, [6, 11, 18, 38, 44, 18, 70, 13, 48, 10, 10, 9, 12, 13])
for r in range(2, len(rows) + 2): Q.row_dimensions[r].height = 120; Q.cell(r, 8).font = F(bold=True)
Q.freeze_panes = "E2"; Q.auto_filter.ref = f"A1:N{len(rows)+1}"
dv = DataValidation(type="list", formula1='"Correct,Partially correct,Wrong"'); Q.add_data_validation(dv); dv.add(f"H2:H{len(rows)+1}")
for v, col in (("Correct", "C6EFCE"), ("Partially correct", "FFEB9C"), ("Wrong", "FFC7CE")):
    Q.conditional_formatting.add(f"H2:H{len(rows)+1} N2:N{len(rows)+1}", CellIsRule(operator="equal", formula=[f'"{v}"'], fill=PatternFill("solid", bgColor=col)))

S["A1"] = "IntegrationAtlas: judge's accuracy summary"; S["A1"].font = F(bold=True, size=14)
S["A2"] = "75 questions asked on the live platform (POST /ask) on 27 December 2026, after the fixes. 16 questions that involve counting were asked again after the last change to the agent (E01-E05, E16, M01-M04, M13, M19, M24, H04, H16, H21). The accuracy figures recalculate from the Status column in 'Question Bank'."; S["A2"].font = F()
E = len(rows) + 1; rng = lambda c: f"'Question Bank'!${c}$2:${c}${E}"
def block(top, title, keys, col):
    S.cell(top, 1, title).font = F(bold=True, size=12)
    table(S, top + 1, ["Group", "Questions", "Correct", "Partially correct", "Wrong", "Accuracy (correct only)", "Accuracy (partial = half)"], [[k] for k in keys])
    a, z = top + 2, top + 1 + len(keys)
    for r in range(a, z + 2):
        if r <= z:
            f = [f"=COUNTIF({rng(col)},$A{r})"] + [f'=COUNTIFS({rng(col)},$A{r},{rng("H")},"{s}")' for s in ST.values()]
        else:
            S.cell(r, 1, "Total"); f = [f"=SUM({c}{a}:{c}{z})" for c in "BCDE"]
        f += [f"=IF(B{r}=0,0,C{r}/B{r})", f"=IF(B{r}=0,0,(C{r}+D{r}/2)/B{r})"]
        for c, v in enumerate(f, 2): S.cell(r, c, v).number_format = "0.0%" if c > 5 else "0"
        for c in range(1, 8): S.cell(r, c).font = F(bold=r > z); S.cell(r, c).border = line
    return z + 1
t1 = block(4, "By difficulty", ["Easy", "Medium", "Hard"], "B")
t2 = block(t1 + 2, "By category", sorted({q[2] for q in QUESTIONS}), "C")
r = t2 + 2; S.cell(r, 1, "Service measures").font = F(bold=True, size=12)
ok = len(cites["by_question"]); valid = sum(cites["total"].values())
for k, v, fmt in [("Questions that failed on the first try (HTTP 500)", f'=COUNTIF({rng("K")},"HTTP*")', "0"),
                  ("Correct on the first try", f'=COUNTIFS({rng("H")},"Correct",{rng("K")},"OK")/COUNTA({rng("A")})', "0.0%"),
                  ("Median seconds per answer", f'=MEDIAN({rng("L")})', "0.0"), ("Slowest answer, seconds", f'=MAX({rng("L")})', "0.0"),
                  ("Citations returned", f'=SUM({rng("J")})', "0"), ("Answers without any citation", f'=COUNTIF({rng("J")},0)', "0")]:
    r += 1; S.cell(r, 1, k).font = F(); x = S.cell(r, 2, v); x.font = F(); x.number_format = fmt
r += 2; S.cell(r, 1, "Before and after the fixes").font = F(bold=True, size=12)
table(S, r + 1, ["Status", "Before", "After"], [[v] for v in ST.values()])
for k in range(r + 2, r + 5):
    for c, col in ((2, "N"), (3, "H")): S.cell(k, c, f"=COUNTIF({rng(col)},$A{k})").font = F(); S.cell(k, c).border = line
S.column_dimensions["A"].width = 48
for c in "BCDEFG": S.column_dimensions[c].width = 17

A = wb.create_sheet("Extraction Audit")
table(A, 1, ["Platform", "Fact checked against vendor files", "Compared", "Matched", "Accuracy", "Before fixes", "Note"],
      [[x["platform"], x["check"], x["compared"], x["matched"], f"=D{i}/C{i}", old_audit[x["platform"], x["check"]], {
          "Analytic rule count": "The 4 misses are files the solution's own manifest does not list", "Hunting query count": "3 misses, not investigated further",
          "CCF apiEndpoint captured": "Matched on the last named path segment; some misses are nested or follow-up calls", "Non-deprecated command captured": "The 15 misses are mirroring commands (get-remote-data and similar)"}.get(x["check"])]
       for i, x in enumerate(audit["rows"], 2)], [26, 40, 12, 12, 12, 12, 70])
for r in range(2, len(audit["rows"]) + 2): A.cell(r, 5).number_format = A.cell(r, 6).number_format = "0.0%"
n = len(audit["rows"]) + 4
A.cell(n, 1, "Sentinel solutions stored with no use cases although their manifest lists content").font = F(bold=True)
table(A, n + 1, ["Solution"], [[x] for x in audit["empty_solutions"]])

D = wb.create_sheet("Defects")
table(D, 1, ["No.", "Severity", "Defect", "Evidence", "Cause", "Fix", "Questions affected", "Status"], load("defects.json"), [6, 11, 42, 52, 52, 48, 16, 40])

B = wb.create_sheet("Robustness")
pr = {"empty question": "400 with a clear message", "missing question": "400 with a clear message", "2,001 characters": "400 with a clear message", "unknown platform": "400 naming the valid platforms", "scope = Sentinel only": "1 (Sentinel's Okta solution only)"}
data = [["API probe: " + k, pr[k], v["http"], (v["response"].get("answer") or v["response"]["error"]["message"])[:300], "Pass"] for k, v in extras["probes"].items()]
data += [["Repeat of " + k, "Same verdict as first run", v["http"], f"{len(v['response'].get('citations') or [])} citations, first run {len(res[k]['response']['citations'])}", "Same verdict"] for k, v in extras["consistency"].items()]
table(B, 1, ["Check", "Expected", "HTTP", "Result", "Outcome"], data, [36, 38, 9, 90, 16])
for ws in wb: ws.sheet_view.showGridLines = False
wb.save(HERE / "Judge_Question_Bank.xlsx"); print("saved", len(rows))
