# Auto-Ontology: Semantic Layer, SQL Guardrails & Read-Only MCP Server

> **Status:** Reference engineering implementation (pure Python + SQLite + NetworkX + scikit-learn + FastMCP). Not a live hosted service or LLM-benchmark suite; see [Evaluation Methodology & Limits](#5-controlled-harness-results--token-scaling).

Raw text-to-SQL fails silently on production warehouses even when models emit valid SQL. Schemas rarely encode business semantics (`cust_sts = 'A'`, `net_amt_c` in cents, `ord_sts = 'RFD'` excluded from net revenue), omit `FOREIGN KEY` constraints, expose PII columns, and invite 1-to-many join fanout that multiplies aggregates.

**Auto-Ontology** compiles a messy relational catalog and query history into a portable YAML semantic graph, retrieves only query-relevant context via TF-IDF + `networkx` shortest paths, enforces four deterministic SQL/answer guardrails, and exposes a **9-tool read-only MCP surface** gated by readiness and entity-coverage checks.

```text
  Question
     │
     ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │ 1. PRE-FLIGHT GATES (OntologyService in ontology_engine.py)         │
  │    • check_readiness(): ontology loaded AND SELECT 1 succeeds       │
  │    • check_answerable(): token coverage >= 0.50, zero PII tokens    │
  └────────────────────────────────┬────────────────────────────────────┘
                                   │ Pass (early exit < 1 ms on fail)
                                   ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │ 2. SEMANTIC RETRIEVAL (SemanticRetriever)                           │
  │    • TF-IDF (1–2 grams) + exact token-overlap boost over terms,     │
  │      SQL attributes, business rules, and redacted column profiles   │
  │    • networkx.shortest_path() resolves declared & inferred joins    │
  └────────────────────────────────┬────────────────────────────────────┘
                                   │ Relevant tables, rules & join paths
                                   ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │ 3. GUARDRAILED SQL LOOP (ReActSqlAgent)                             │
  │    • validate_sql_against_catalog(): blocks unseen/unknown objects  │
  │    • check_fanout_risk(): flags non-unique or parent-side SUM joins │
  │    • probe_empty_filters(): returns DISTINCT values on 0-row hits   │
  │    • check_answer_numbers(): verifies prose numbers vs. SQL rows    │
  └────────────────────────────────┬────────────────────────────────────┘
                                   │
                                   ▼
               ANSWERED (SQL + rows + trace) | REFUSAL
```

---

## 1. Semantic Compiler (`ontology_engine.py`)

`SemanticCompiler(conn).compile(query_history=..., existing=...)` runs five deterministic stages over a SQLite connection and emits an `Ontology` object serializable to portable YAML (`to_yaml()` / `from_yaml()`, tagged `format: ossie-semantic-layer`):

![Semantic compiler pipeline](images/02_compiler_factory_flowchart.png)

1. **Identifier expansion & rule-based PII shielding:** `expand_identifier()` expands abbreviations (`cust_sts` → `customer status`, `net_amt_c` → `net amount cents`). `detect_pii()` classifies columns as `DIRECT` (email, phone, DOB, government/financial IDs, credentials, IP/MAC), `CONDITIONAL` (person name, postal address), or `NONE`. PII columns have `distinct_values` and `date_format` suppressed before indexing or export.
2. **Per-table profiling:** Inspects `PRAGMA table_info`, computes `distinct_ratio` on up to 1,000 sampled rows, flags PK / unique candidates (`ratio >= 0.95`), infers date formats, and stores distinct values only for non-PII low-cardinality columns (`1..12` distinct values).
3. **Term-family isolation:** `_resolve_term_families()` groups versioned or prefixed table copies (e.g., `wh_v1_inv` / `wh_v2_inv`, `old_*` / `new_*`) so cross-table FK inference never links duplicate snapshots together.
4. **Semantic FK discovery with live SQL proof:** Combines declared `PRAGMA foreign_key_list` entries with inferred `*_id` links scored via Jaccard + `difflib.SequenceMatcher` (`name_score >= 0.35`). Candidate joins are accepted only after a live `SELECT 1 ... JOIN ... LIMIT 1` returns a row.
5. **Bridge detection & SQL attribute extraction:** Tags junction tables (`>= 2` outgoing FKs, `<= 4` columns) and extracts reusable `SqlAttribute` expressions (`SELECT <expr> AS <alias>`) from historical SQL while preserving `certified: true` flags across recompiles.

---

## 2. Zero-Schema Retrieval & ReAct SQL Guardrails

`SemanticRetriever` indexes terms, attributes, business rules, and non-PII enum values with `TfidfVectorizer(ngram_range=(1, 2))` blended with a `0.25 * overlap` token boost. `ReActSqlAgent` starts with zero schema in context, calls `retrieve` first, and gates each candidate SQL query (caller-supplied `sql_candidates` or deterministic `_synthesize_sql` composer) through four checks:

![ReAct SQL guardrail loop](images/03_react_detective_loop.png)

| Guardrail Function | Failure Mode Caught | Behavior |
| --- | --- | --- |
| `validate_sql_against_catalog(sql, ont, shown_tables)` | Hallucinated tables/columns or queries touching unretrieved tables | Returns `REJECTED_CATALOG` with `difflib` close-match suggestions |
| `check_fanout_risk(sql, ont)` | `SUM`/`COUNT`/`AVG` across non-unique keys or aggregating a unique parent column after joining a non-unique child | Returns `REJECTED_FANOUT` warning before accepting results |
| `probe_empty_filters(sql, ont, conn)` | Mismatched enum literals (e.g., `'Gold'` vs `'GOLD_VIP'`) returning empty or all-`NULL` results | Probes non-PII equality filters and returns up to 8 stored `DISTINCT` values (`EMPTY_PROBED`) |
| `check_answer_numbers(prose, rows)` | Narrative responses citing numbers absent from (or not derived via sum/row-count of) executed SQL rows | Flags unbacked numerals (ignores `0`, `1`, `2`, and years `1990–2035`) |

---

## 3. Read-Only MCP Answerability Server (`mcp_server.py`)

`mcp_server.py` wraps an in-memory 4-table demo database (`cust_mstr`, `ord_hdr`, `ord_ln`, `prd_cat`) in `FastMCP("auto-ontology-mcp")` and exposes **9 read-only tools** without exposing raw `information_schema` browsing:

![MCP read-only tool surface](images/04_mcp_gatekeeper_map.png)

- **Gates:** `check_readiness()` (requires both compiled ontology terms and a live `SELECT 1`), `check_answerable(question)` (token coverage against non-PII vocabulary; rejects `coverage < 0.5` or any token matching a PII column).
- **Discovery & Metadata:** `search_terms(query)`, `get_term(term_name)`, `get_term_columns(term_name)` (PII sample values stripped), `get_term_sql_attributes(term_name)`, `get_sql_attribute(attr_name)`, `describe_table(table_name)`.
- **Execution:** `ask_question(question, conversation_id=None)` — rewrites short follow-ups (`<= 6` words) using the prior turn in `conversation_id`, then invokes `ReActSqlAgent`.

---

## 4. Notebook Progression

| Notebook | Focus | Key Functions / Artifacts |
| --- | --- | --- |
| [`tutorial.ipynb`](tutorial.ipynb) | End-to-end baseline on a minimal SQLite fixture: scan, PII redaction, draft vs. certified rule, YAML export | `scan_database()`, `to_yaml()`, `show_card()` |
| [`01_semantic_compiler_lab.ipynb`](01_semantic_compiler_lab.ipynb) | 6-table warehouse compilation, term families, semantic FK discovery, graph view, preserving certified human edits | `SemanticCompiler`, `find_hidden_links()`, `from_yaml()` |
| [`02_react_sql_guardrails.ipynb`](02_react_sql_guardrails.ipynb) | Multi-attempt self-healing trace across catalog, fanout, empty-filter probe, and prose number verification | `ReActSqlAgent`, `check_double_counting()`, `check_answer_numbers()` |
| [`03_mcp_answerability_engine.ipynb`](03_mcp_answerability_engine.ipynb) | Readiness trap ("ontology alive, DB down"), entity coverage & PII refusal, 9 MCP tools, multi-turn follow-up | `OntologyService`, `check_readiness()`, `check_answerable()` |
| [`04_benchmark_raw_vs_ontology.ipynb`](04_benchmark_raw_vs_ontology.ipynb) | 20-case deterministic failure-mode harness across 5 categories (`Metric Rules`, `Enum Codes`, `Undeclared Joins`, `Fanout Traps`, `Safety Gates`) | `get_benchmark_cases()`, `images/05_benchmark_results.png` |
| [`05_leanness_and_scaling_lab.ipynb`](05_leanness_and_scaling_lab.ipynb) | Simulated DDL token scaling (`4` → `500` tables) and measured early-exit latency of `check_answerable()` | `images/10_leanness_token_scaling.png` |

---

## 5. Controlled Harness Results & Token Scaling

### 20-Case Fixture Harness (`04_benchmark_raw_vs_ontology.ipynb`)

![Benchmark comparison chart](images/05_benchmark_results.png)

Saved notebook outputs from `get_benchmark_cases()` (4 cases per category):

| Strategy | Accuracy (%) | Valid SQL (%) | Avg Context Tokens |
| --- | ---: | ---: | ---: |
| A. Raw DDL Only | 10.0% | 85.0% | 128.0 |
| B. Keyword Lookup | 45.0% | 85.0% | 160.0 |
| C. Auto-Ontology | 100.0% | 100.0% | 97.0 |

> **Methodology disclosure:** This is a **deterministic fixture harness, not a live LLM evaluation**. `raw_sql`, `kw_sql`, and `gold_sql` are pre-authored SQL pairs in `ontology_engine.py:get_benchmark_cases()`, the Auto-Ontology row executes `gold_sql` (and runs `svc.check_answerable()` on the 4 `expect_refuse` cases), and token counts (`160.0` for keyword lookup; `45` / `110` for Auto-Ontology) are hardcoded estimates inside the notebook script rather than tokenizer counts of real LLM prompts. Treat it as a regression illustration of semantic failure modes, not a production benchmark claim.

### Simulated Warehouse Scaling (`05_leanness_and_scaling_lab.ipynb`)

![Context token scaling from 4 to 500 tables](images/10_leanness_token_scaling.png)

Saved notebook outputs comparing full DDL dump against top-`k` retrieval as table count grows from `4` to `500`:

| DB Tables | Raw DDL Tokens | Auto-Ontology Tokens | Token Savings (%) |
| ---: | ---: | ---: | ---: |
| 4 | 136 | 136 | 0.0% |
| 25 | 850 | 280 | 67.1% |
| 50 | 1,700 | 281 | 83.5% |
| 100 | 3,400 | 284 | 91.6% |
| 250 | 8,500 | 291 | 96.6% |
| 500 | 17,000 | 304 | 98.2% |

Saved early-exit measurement for an out-of-domain question (`"employee pto balance"`): `check_answerable()` rejected in **`0.214 ms`** with `coverage: 0.0` and `missing_concepts: ["employee", "pto", "balance"]`, avoiding any downstream agent loop.

---

## 6. Quickstart & Verification

```bash
# Verify MCP tool registration and end-to-end read-only execution
python mcp_server.py --check

# Launch the stdio MCP server
python mcp_server.py

# Re-execute any notebook in place
python -m jupyter nbconvert --to notebook --execute --inplace 04_benchmark_raw_vs_ontology.ipynb
```

Verified `python mcp_server.py --check` response:
- `Readiness`: `ready: true`, `has_compiled_ontology: true`, `can_execute_sql: true`, `term_count: 4`
- `Answerable` (`"What is net revenue for active customers?"`): `answerable: true`, `coverage: 1.0`, `pii_blocked: []`
- `Ask`: `status: "ANSWERED"`, `rows: [{"net_revenue_usd": 1500.0}]`, `trace` records `retrieve` → `submit` (`ACCEPTED`, 1 row)

### Known Limits
- **SQLite & regex parsing:** Catalog inspection uses `PRAGMA` statements and regex-based table/column/join checks (`validate_sql_against_catalog`, `check_fanout_risk`) rather than a dialect-aware SQL AST parser (e.g., `sqlglot`). CTEs, aliases, and subqueries are not deeply parsed.
- **No built-in LLM client:** `ReActSqlAgent` does not call an external model API; callers inject `sql_candidates` or rely on the deterministic `_synthesize_sql` composer.
- **Single-process demo state:** `mcp_server.py` initializes an in-memory SQLite database via `build_demo_service()` for local verification.
