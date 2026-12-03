# Auto-Ontology: The Junior Analyst's Visual Field Guide

> **⏱️ Total Time:** ~20 minutes across 6 bite-sized notebooks  
> **🎯 Who This Is For:** Junior Data Scientists, Product Analysts & ADHD-friendly learners who want **simple code**, **Unicode flowcharts**, **visual diagrams**, and **plain-English + JSON outputs** — zero jargon walls.

---

## 30-Second TL;DR (Read This First!)

![Your 20-Minute Auto-Ontology Learning Trail](images/09_junior_analyst_roadmap.png)

Asking an AI chatbot to write SQL straight from raw database tables breaks on real company data (`cust_sts = 'A'`, cents instead of dollars, missing foreign keys, double-counting joins).

**Auto-Ontology puts a tiny, smart "translator map" between your AI and your database:**

```text
  ● User asks: "What is net revenue for active customers?"
          │
          ▼
  ┌────────────────────────────────────────────────────────┐
  │ 1. PRE-FLIGHT GATE (< 1 ms, $0)                        │
  │ • Is the database live?                                │
  │ • Does our map cover these words? (No PII fishing!)    │
  └──────────────────────────┬─────────────────────────────┘
                             │ Pass
                             ▼
  ┌────────────────────────────────────────────────────────┐
  │ 2. LEAN RETRIEVE (~150 tokens instead of 500 tables)   │
  │ • Pull ONLY: cust_mstr, ord_hdr + "Active='A'" rule    │
  └──────────────────────────┬─────────────────────────────┘
                             │
                             ▼
  ┌────────────────────────────────────────────────────────┐
  │ 3. DETECTIVE SQL + 4 GUARDRAILS                        │
  │ • Catch typos, double-counting joins & fake prose nums │
  └──────────────────────────┬─────────────────────────────┘
                             │
                             ▼
             ✔ Human Summary + Clean JSON + Verified SQL
```

---

## 1. Why Raw Schemas Fool AI Agents

![Why Agents Need an Ontology](images/01_napkin_sketch_why_ontology.png)

When an AI looks directly at raw `CREATE TABLE` statements, 4 silent disasters happen:
1. **Cryptic names:** `cust_sts = 'A'` and `net_amt_c = 50000` don't say *"Active"* or *"Cents"*.
2. **Missing joins:** Many real warehouses don't declare `FOREIGN KEY` constraints.
3. **Unwritten business rules:** Finance excludes refunded orders (`ord_sts = 'RFD'`) from *"Net Revenue"*, yet schemas never say so.
4. **Silent double-counting:** Joining a parent order to 2 line items inflates revenue by 2x!

---

## 2. How the Compiler Builds Your Map (`01_semantic_compiler_lab.ipynb`)

![How Auto-Ontology Builds the Semantic Map](images/02_compiler_factory_flowchart.png)

```text
  Messy Database ──▶ 1. Hide PII (usr_eml, ph_no, dob_dt -> [REDACTED])
                 ──▶ 2. Sample tiny enum codes ('A', 'I', 'CMP', 'RFD')
                 ──▶ 3. Isolate version copies (wh_v1_inv vs wh_v2_inv)
                 ──▶ 4. Test & prove hidden JOINs against live rows
                 ──▶ ✔ Save clean YAML map (keeps human edits forever!)
```

- **Simple Python API:** Call `scan_database(conn, query_history)` and `find_hidden_links(ont)` — no complex setup!
- **Human Edits Stay Safe:** Certifying a business definition marks `certified: true`; future re-compiles never wipe out your team's fixes.

---

## 3. Inside One Grounded Output: Human + JSON + Insight

![Inside One Grounded Answer](images/08_yaml_to_sql_xray.png)

Every notebook in this repo prints outputs via `show_card()` in **3 crystal-clear layers** so you never stare at ugly truncated dicts:

```text
┌────────────────────────────────────────────────────────────────┐
│ STEP 4: CERTIFIED ANSWER AFTER FIX                             │
└────────────────────────────────────────────────────────────────┘

1) HUMAN-READABLE SUMMARY:
   • Before fix: $1,050.00 (accidentally included $300 refund!)
   • After fix:  $750.00   (completed orders only)

2) STRUCTURED JSON OUTPUT:
{
  "before_fix_usd": 1050.0,
  "after_fix_usd": 750.0,
  "overcounted_by_usd": 300.0,
  "verified_sql": "SELECT ROUND(SUM(ord_hdr.net_amt_c) / 100.0, 2) ..."
}

3) ANALYST INSIGHT (What this means):
   -> Once certified in the ontology, EVERY agent & dashboard gets $750.00 automatically.
```

---

## 4. The Zero-Schema ReAct Detective & Fanout Shield (`02_react_sql_guardrails.ipynb`)

![The Zero-Schema ReAct SQL Detective Loop](images/03_react_detective_loop.png)

Instead of dumping the whole database into a prompt, the agent starts with **zero schema** and loops safely through 4 guardrails:

![Watch Out: The Join Fanout Trap](images/07_fanout_trap_comic.png)

```text
  Attempt 1 (Bad join)  ──▶ ✖ REJECTED_FANOUT: Parent rows multiplied by child lines!
  Attempt 2 ('Gold')    ──▶ ✖ EMPTY_PROBED: 0 rows -> reveals real code 'GOLD_VIP'!
  Attempt 3 ('GOLD_VIP')──▶ ✔ ACCEPTED -> $1,500.00 (and prose numbers verified!)
```

- **Double-Counting Shield (`check_double_counting`):** Catches joins that secretly multiply parent rows before `SUM()` or `COUNT()`.
- **Empty-Result Value Probe:** When `WHERE tier_cd = 'Gold'` returns empty/NULL, probes the column and hands back `['GOLD_VIP', 'STD']`.
- **Number Lie-Detector (`check_answer_numbers`):** Flags if prose cites `$1,950.00` when the SQL actually returned `$1,500.00`.

---

## 5. MCP Read-Only Front Door & Pre-Flight Gates (`03_mcp_answerability_engine.ipynb`)

![MCP Read-Only Front Door](images/04_mcp_gatekeeper_map.png)

[`mcp_server.py`](mcp_server.py) exposes **9 safe read-only MCP tools** — never raw `information_schema` browsers:

1. **`check_readiness()`** — Catches the *"Glossary works, DB is down"* trap in `< 1 ms`.
2. **`can_we_answer()` / `check_answerable()`** — Grades coverage (`0%`–`100%`) and blocks PII fishing upfront.
3. **`search_terms()`, `get_term()`, `get_term_columns()`** — Browse business concepts (with PII redacted).
4. **`get_sql_attribute()`, `describe_table()`** — Inspect exact certified formulas.
5. **`ask_question()`** — Run the ReAct SQL detective (even across multi-turn follow-ups like `"Only completed"`).

---

## 6. Why Auto-Ontology Is SO Lean (`05_leanness_and_scaling_lab.ipynb`)

![Why Auto-Ontology Is So Lean](images/06_leanness_vs_bloat_visual.png)

A junior data scientist's #1 question: *"Why not just paste all my tables into ChatGPT?"*

![Flat Context vs Exploding Schemas](images/10_leanness_token_scaling.png)

| Leanness Dimension | Raw Schema Dumping | Auto-Ontology | Measured Benefit |
| --- | --- | --- | --- |
| **1. Prompt Leanness** | Sends all `500` tables (`17,000` tokens) | Retrieves top `2–3` tables (`~304` tokens) | **98.2% smaller prompts** |
| **2. Compute Leanness** | Runs full LLM loop on impossible prompts | Stops missing/PII queries in `0.34 ms` | **0 wasted LLM calls** |
| **3. Code Leanness** | Giant prompt strings & brittle regexes | Simple helper functions + one YAML file | **Easy to read & extend** |

---

## 7. Real Benchmark: Raw DDL vs. Auto-Ontology (`04_benchmark_raw_vs_ontology.ipynb`)

![Raw DDL vs Keyword Lookup vs Auto-Ontology Benchmark](images/05_benchmark_results.png)

Tested on **20 realistic trap questions** across `Metric Rules`, `Enum Codes`, `Undeclared Joins`, `Fanout Traps`, and `Safety Gates`:

- **A. Raw DDL Only:** `10.0%` accuracy (`85.0%` valid SQL) — writes syntactically valid SQL that returns **the wrong business number**.
- **B. Keyword Lookup:** `45.0%` accuracy (`85.0%` valid SQL) — finds right tables more often, still misses fanout & refund rules.
- **C. Auto-Ontology:** **`100.0%` accuracy** (`100.0%` valid SQL, fewer tokens) — blocks traps upfront and grounds every metric.

---

## 8. Simple Function Cheat Sheet (Inside [`ontology_engine.py`](ontology_engine.py))

You don't need to learn giant OOP classes to play with this! Just import these 5 simple functions:
1. `scan_database(conn, query_history)` — Builds the ontology, hides PII, proves joins.
2. `find_hidden_links(ont)` — Lists all discovered table-to-table joins.
3. `can_we_answer(question, ont, conn)` — Pre-flight gate (`True`/`False` + missing concepts).
4. `ask_bot(question, ont, conn)` — Runs the ReAct detective + 4 guardrails.
5. `show_card(title, human_summary, json_payload, insight)` — Prints Human + JSON + Insight!

---

## 9. Files & 60-Second Playbook

### Notebooks (Start Top-to-Bottom)
- [`tutorial.ipynb`](tutorial.ipynb) — **Start here (3 min):** Standalone basics + practice sandbox.
- [`01_semantic_compiler_lab.ipynb`](01_semantic_compiler_lab.ipynb) — **4 min:** PII shield, term families, semantic FKs, YAML & graph.
- [`02_react_sql_guardrails.ipynb`](02_react_sql_guardrails.ipynb) — **4 min:** Self-healing ReAct loop, fanout & number traps.
- [`03_mcp_answerability_engine.ipynb`](03_mcp_answerability_engine.ipynb) — **3 min:** Readiness check, entity-coverage bar chart & MCP tools.
- [`04_benchmark_raw_vs_ontology.ipynb`](04_benchmark_raw_vs_ontology.ipynb) — **3 min:** 20-question accuracy & token comparison.
- [`05_leanness_and_scaling_lab.ipynb`](05_leanness_and_scaling_lab.ipynb) — **3 min:** 4-to-500 table token scaling & `< 1 ms` pre-flight leanness.

### Quick Commands
```bash
# Run the MCP smoke test
python mcp_server.py --check

# Re-run any notebook end-to-end
python -m jupyter nbconvert --to notebook --execute --inplace tutorial.ipynb
```

### How to Customize Anything
- **Update Markdown:** Double-click any `### Step N:` cell in Jupyter to add notes or flowcharts.
- **Update Python (`ontology_engine.py` / `mcp_server.py`):** Add column shortcuts to `ABBREVIATIONS` or new MCP `@mcp.tool()` functions, then run `python mcp_server.py --check`.
- **Update Images:** Re-run `04` or `05` to regenerate charts (`images/05_*.png`, `images/10_*.png`), or update any illustration in `images/`.
- **Create Your Own Side Project:** Duplicate `tutorial.ipynb`, point Step 1 at your own SQLite/CSV data, and run!
