# IntegrationAtlas accuracy report

Judge-style evaluation of the live platform, 27 December 2026. The questions, answers and verdicts are in [Judge_Question_Bank.xlsx](Judge_Question_Bank.xlsx).

## Result

After the fixes, the platform answered **70 of 75 questions correctly (93.3%)**. 5 answers were partially correct and none was wrong. Counting a partial answer as half, the score is 96.7%. No question failed, with six running at once.

| Difficulty | Questions | Correct | Partially correct | Wrong | Accuracy | Before the fixes |
|---|---|---|---|---|---|---|
| Easy | 25 | 24 | 1 | 0 | 96% | 92% |
| Medium | 25 | 22 | 3 | 0 | 88% | 80% |
| Hard | 25 | 24 | 1 | 0 | 96% | 64% |
| **Total** | **75** | **70** | **5** | **0** | **93.3%** | **78.7%** |

Counting only answers that worked on the first try, accuracy rose from 73.3% to 93.3%.

All 75 questions were asked again after every fix below was in, except one late addition to D9: query results now also count distinct items. After that addition, the 16 questions that involve counting were asked once more (E01 to E05, E16, M01 to M04, M13, M19, M24, H04, H16 and H21). Their verdicts did not change.

On the seven sample questions in the official problem statement, the platform got 6 correct and 1 partially correct (before: 4 and 3). A second run gave the same verdicts.

## What was fixed

| No. | Problem | Result |
|---|---|---|
| D1 | 69 Sentinel solutions were stored with no content | Their content is now indexed: 731 more use cases. One solution stays empty because the files it lists are not in the repository |
| D2 | Questions asked at the same time could fail with HTTP 500, because each one rebuilt the database views | 0 of 75 failed (before: 4) |
| D10 | A question could fail with HTTP 500 when Windows refused to delete a temporary folder. Found in the re-test | 0 of 75 failed |
| D3 | "Isolate host" was tagged wrongly | All 7 product-platform pairs on the SOAR platforms are right (before: 6 right, 6 wrong, 1 missing) |
| D4 | Retry logic in XSOAR code was missed | Okta's collector now shows its 4 attempts, with the source line cited |
| D5 | FalconFriday, a FalconForce product, was counted as CrowdStrike | "How many for Falcon?" gives 22 (before: 23) |
| D6 | "Ban hash" was not recognised as blocking a hash | Carbon Black Cloud is now found |
| D7 | Follow-up questions lost their context | The agent now gets the last 3 answered turns. H24 was right twice, and so were a three-question chain and a change of subject |
| D8 | Correct answers without citations were labelled "not_found" | Counts, totals and priority scores are now labelled "computed" (8 answers). "not_found" is left for the 4 questions the index can't answer |
| D9 | The agent added up a total wrongly | Query results now carry the totals. E02 gives 719, and the agent no longer miscounts long lists |
| D11 | First-release dates were not used when comparing platforms | Each date now has a source and a strength. M15 and H17 are correct |
| D12 | Endpoint counts skipped endpoints not linked to a use case | M13 gives 229 and 1,285, matching the endpoint table |

Twelve answers became correct: E02, M02, M06, M13, H03, H05, H09, H10, H17, H21, H24 and H25.

One answer got worse: M21 (correct to partially correct). The fixes did not change the facts behind it. The model words its answers differently from run to run, so expect the score to move by a few questions each time.

## What works well

- **Citations are real.** All 260 citations point to an existing vendor file. In 258 the quoted text matches the file. The other 2 are excerpts that don't match word for word.
- **It does not invent answers.** Every question about licence tiers, prices or integrations that aren't in the index got "not documented", including one that told it to ignore its rules.
- **Field mappings, API details, licensing and prioritisation** had no partial or wrong answers (18 questions).
- **Input checks work.** Empty, missing and over-long questions and unknown platforms return a clear HTTP 400. The platform filter works.

## What is still wrong

All 12 numbered problems found in this evaluation are fixed. Five answers are still only partially correct:

| Question | What is missing or wrong |
|---|---|
| E21 | Says the Okta domain setting is not documented, but the Sentinel connector definition asks for it |
| M14 | Misses Google Threat Intelligence's vulnerability data stream on Elastic |
| M21 | Leaves out that the base playbook must be in the same resource group |
| M24 | Lists setting passwords, enabling users and changing group members as Splunk SOAR only, although Cortex XSOAR can do them too |
| H01 | Misses one Sentinel alerts call and Splunk SOAR's alert retrieval |

Three correct answers (M13, M20 and H20) also show internal record numbers in the text.

## Extraction accuracy

Each check compares the database with the vendor files, using a separate script that doesn't share code with the platform's parsers.

| Platform | Fact | Matched | Accuracy | Before the fixes |
|---|---|---|---|---|
| Microsoft Sentinel | First publish date | 594 of 594 | 100% | 100% |
| Microsoft Sentinel | Analytic rule count per solution | 293 of 297 | 98.7% | 89.6% |
| Microsoft Sentinel | Hunting query count per solution | 133 of 136 | 97.8% | 89.0% |
| Microsoft Sentinel | API endpoint captured | 518 of 566 | 91.5% | 87.1% |
| Cortex XSOAR | Version, first release date | 46 of 46 | 100% | 100% |
| Cortex XSOAR | Command captured | 650 of 665 | 97.7% | 97.7% |
| Splunk SOAR | Version, action captured (JSON-manifest apps) | 250 of 250 | 100% | 100% |
| Elastic Security | Version, data stream captured | 96 of 96 | 100% | 100% |
| Netskope Cloud Exchange | Version | 18 of 18 | 100% | 100% |
| Splunk | Title, latest version | 78 of 78 | 100% | 100% |

The 4 analytic rule mismatches are files that the solution's own manifest doesn't list. The 15 XSOAR misses are internal mirroring commands. Datadog's 2 integrations were not part of this check, and field mappings were checked only through the questions.

Retry behaviour is still unknown for 1,285 of 2,620 endpoints.

## Speed and tokens

| Measure | Value |
|---|---|
| Time per answer | 22 s median, 35 s slowest, with up to 6 questions in parallel |
| Tokens per question | about 26,500 in and 700 out |
| Estimated cost, 75 questions | $1.80 (the platform's own API-equivalent estimate) |
| Tokens used for indexing | about 21,000 in the original indexing; extraction is almost entirely rule-based |

## How this was measured

- **Questions:** 75 across 20 categories, 25 per difficulty, including the seven official sample questions. Each was sent to the running platform through `POST /ask`.
- **Expected answers:** taken from the vendor files where possible. Whole-catalogue counts and priority scores come from SQL on the database, so those questions test the agent and not the extraction.
- **Correct:** the main answer is right and nothing important is missing.
- **Partially correct:** part of the answer is right, but an item is missing, extra or wrong.
- **Wrong:** the main answer is wrong, or the platform says it doesn't know although the vendor files hold the answer.

Limits of this evaluation:

- One AI judge (Claude) wrote and graded the questions. A person should check the 5 partial verdicts and a sample of the correct ones.
- Some questions target weaknesses found while checking the data, such as H05, H10 and H21, and the fixes were made with these 75 questions in view. The score is not a prediction for the hidden questions.
- The runs before and after the fixes used the same vendor files. Expected answers for H04, M01, M13, M17 and M18 were recalculated, because they depend on the database.
- Each question was scored on one answer. Only the seven official questions were repeated.

## Run it again

With the platform running (`atlas serve`), from the repository root. Set `ATLAS_URL` if it is not on port 8000:

```bash
.venv/Scripts/python eval/judge/run_live.py --workers 6    # skips answered questions; delete live_results.json for a fresh run
.venv/Scripts/python eval/judge/run_conversations.py       # multi-turn questions
.venv/Scripts/python eval/judge/check_citations.py
.venv/Scripts/python eval/judge/extraction_audit.py
```

Then update `verdicts.py` by reading the new answers, and rebuild the workbook with `uv run --no-project --with openpyxl python eval/judge/build_workbook.py`.
