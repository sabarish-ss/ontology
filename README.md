# Auto-Ontology: Grounded Semantic Layer for AI Agents

Hands-on notebooks, a clean Python engine, an MCP server, and real benchmarks for **Auto-Ontology** — a system that turns messy enterprise databases into a governed semantic map so AI agents answer data questions accurately instead of guessing SQL.

---

## 1. Why Agents Need an Ontology

![Why Agents Need an Ontology](images/01_napkin_sketch_why_ontology.png)

Asking an LLM to write SQL straight from raw `CREATE TABLE` schemas breaks fast on real data:
- **Cryptic columns:** `cust_sts`, `net_amt_c`, and `tier_cd` don't explain themselves (`'A'` vs `'Active'`, cents vs dollars).
- **Missing joins:** Many real warehouses lack declared `FOREIGN KEY` constraints.
- **Unstated business rules:** *"Net revenue"* usually excludes refunded orders (`ord_sts = 'RFD'`), yet schemas never state that.
- **Silent join fanout:** Joining `ord_hdr` to `ord_ln` before calling `SUM(ord_hdr.net_amt_c)` quietly multiplies revenue 2x–3x.

**Auto-Ontology solves this by putting a governed semantic map between your AI agent and your database.** It drafts entities, relationships, business rules, and reusable SQL metrics, verifies them against live rows, and serves them safely over Python, YAML, and MCP.

---

## 2. How Auto-Ontology Compiles a Database

![How Auto-Ontology Builds the Semantic Map](images/02_compiler_factory_flowchart.png)

Inside [`ontology_engine.py`](ontology_engine.py) and [`01_semantic_compiler_lab.ipynb`](01_semantic_compiler_lab.ipynb), `SemanticCompiler` runs a 3-pass pipeline:

1. **Catalog Ingest + PII Shield:** Extracts tables, columns, and query history while tagging sensitive fields (`usr_eml`, `ph_no`, `dob_dt`) via metadata rules so PII sample values are redacted before indexing.
2. **Per-Table Profiler:** Samples rows, flags primary-key candidates (`distinct_ratio >= 0.95`), captures low-cardinality enum values (`['A', 'I']`, `['CMP', 'RFD']`), and infers date formats.
3. **Cross-Table Matchmaker:**
   - Groups versioned copies (`wh_v1_inv`, `wh_v2_inv`) into **term families** so joins never cross between snapshots.
   - Discovers **undeclared semantic foreign keys** via name/token similarity and **live SQL join verification** (`SELECT 1 FROM a JOIN b ... LIMIT 1`).
   - Marks junction/bridge tables (`ord_ln`) and extracts reusable **SQL attributes** (`net_revenue_usd`) from historical queries.
   - Exports the whole layer to portable **Ossie-style YAML** and preserves human-certified edits across re-compiles.

---

## 3. Inside the Zero-Schema ReAct SQL Loop

![The Zero-Schema ReAct SQL Detective Loop](images/03_react_detective_loop.png)

Instead of stuffing 500 tables into a prompt, [`02_react_sql_guardrails.ipynb`](02_react_sql_guardrails.ipynb) starts the agent with **zero schema** and lets it loop through deterministic guardrails:

1. **`retrieve`:** Searches terms, business rules, certified metrics, and NetworkX join paths (`find_join_path`) via TF-IDF + token overlap.
2. **`run_sql` & Catalog Gate:** Rejects hallucinated columns (suggesting close matches) and blocks tables never surfaced by `retrieve`.
3. **Fanout Trap Detector:** Blocks `SUM`/`COUNT` aggregations that multiply parent rows across one-to-many joins (`ord_hdr` ↔ `ord_ln`).
4. **Empty-Result Value Probe:** When `WHERE tier_cd = 'Gold'` returns empty/NULL rows, automatically probes stored distinct values and tells the agent `['GOLD_VIP', 'STD']` so it self-heals.
5. **Answer Number Checker:** Cross-checks numbers cited in final prose against executed SQL rows so stale draft numbers cannot leak into answers.

---

## 4. MCP Read-Only Front Door & Pre-Flight Gates

![MCP Read-Only Front Door](images/04_mcp_gatekeeper_map.png)

[`mcp_server.py`](mcp_server.py) and [`03_mcp_answerability_engine.ipynb`](03_mcp_answerability_engine.ipynb) expose **9 read-only MCP tools** via `FastMCP` — deliberately hiding raw `information_schema` browsers:

| Tool | What It Does |
| --- | --- |
| `check_readiness` | Verifies *both* a compiled semantic layer AND a live queryable database |
| `check_answerable` | Grades entity coverage (`0%`–`100%`) and blocks PII fishing *before* running SQL |
| `search_terms`, `get_term`, `get_term_columns` | Search and inspect business glossary terms (with PII redacted) |
| `get_term_sql_attributes`, `get_sql_attribute` | Inspect certified SQL metric formulas and source tables |
| `describe_table` | List terms and SQL attributes anchored on a table |
| `ask_question` | Run the ReAct SQL agent (supports stateful `conversation_id` follow-ups) |

---

## 5. Real Benchmark: Raw DDL vs. Auto-Ontology

![Raw DDL vs Keyword Lookup vs Auto-Ontology Benchmark](images/05_benchmark_results.png)

In [`04_benchmark_raw_vs_ontology.ipynb`](04_benchmark_raw_vs_ontology.ipynb), I tested **20 realistic trap questions** across 5 failure categories (`Metric Rules`, `Enum Codes`, `Undeclared Joins`, `Fanout Traps`, `Safety Gates`):

- **A. Raw DDL Only:** **10.0% accuracy** (`85.0%` valid SQL, `128` context tokens) — fails silently on cents-to-dollars, status codes (`'A'` vs `'Active'`), undeclared joins, fanouts, and PII safety gates.
- **B. Naive Keyword Lookup:** **45.0% accuracy** (`85.0%` valid SQL, `160` context tokens) — finds tables better, yet still falls into fanout traps, refund rules, and missing safety gates.
- **C. Auto-Ontology Pipeline:** **100.0% accuracy** (`100.0%` valid SQL, `97` avg context tokens) — retrieves only relevant terms/metrics, blocks PII/off-domain prompts upfront, and catches fanout + empty-filter bugs automatically.

---

## 6. Files in This Repo

- [`tutorial.ipynb`](tutorial.ipynb) — **Start here!** Standalone 7-step introduction (`Discover -> Ground -> Validate -> Expose -> Learn`).
- [`01_semantic_compiler_lab.ipynb`](01_semantic_compiler_lab.ipynb) — Side Project 1: PII shielding, distinct-value scanning, term families, semantic FKs, YAML export, and NetworkX graph visualization.
- [`02_react_sql_guardrails.ipynb`](02_react_sql_guardrails.ipynb) — Side Project 2: Zero-schema ReAct loop + Catalog, Fanout, Empty-Result, and Number Guardrails.
- [`03_mcp_answerability_engine.ipynb`](03_mcp_answerability_engine.ipynb) — Side Project 3: Readiness checks, entity-coverage gating, coverage bar chart, and multi-turn MCP tools.
- [`04_benchmark_raw_vs_ontology.ipynb`](04_benchmark_raw_vs_ontology.ipynb) — Side Project 4: 20-question benchmark across 3 strategies + chart generator.
- [`ontology_engine.py`](ontology_engine.py) — Reusable Python core engine powering Projects 1–4.
- [`mcp_server.py`](mcp_server.py) — Runnable `FastMCP` server exposing the 9 read-only semantic tools.

---

## 7. Playbook: How to Use, Modify & Build Your Own Side Projects

### Run Everything Locally
```bash
# 1. Smoke-test the engine & MCP tool contracts
python mcp_server.py --check

# 2. Execute any notebook end-to-end from terminal
python -m jupyter nbconvert --to notebook --execute --inplace tutorial.ipynb
```

### How to Customize Every Layer
- **Read outputs:** Run all cells in VS Code / Jupyter (`Run All`) or check saved cell outputs after `nbconvert --execute`.
- **Update Markdown (`.ipynb` MD cells):** Double-click any `### Step N:` Markdown cell in Jupyter, rewrite the rule explanation or add your own takeaways, and save (`Ctrl+S`).
- **Update Python engine (`ontology_engine.py` / `mcp_server.py`):** Add new abbreviation expansions in `ABBREVIATIONS`, new PII patterns in `DIRECT_PII_PATTERNS`, or a brand-new MCP tool `@mcp.tool()` in `mcp_server.py`, then re-run `python mcp_server.py --check`.
- **Create a new side project notebook:** Copy `tutorial.ipynb` (e.g., `05_healthcare_ontology.ipynb`), swap in your own SQLite/DuckDB tables inside Step 1, import `SemanticCompiler` + `ReActSqlAgent` from `ontology_engine`, and execute it!
- **Update images:** Edit the plotting code in `04_benchmark_raw_vs_ontology.ipynb` to regenerate `images/05_benchmark_results.png`, or drop updated sketches/flowcharts into `images/` with matching filenames.
- **Update `README.md`:** Refresh summary metrics whenever your benchmark outputs change, then commit and push to GitHub.
