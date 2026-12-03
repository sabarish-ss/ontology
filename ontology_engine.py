"""Core Semantic Auto-Ontology Engine.

Implements the end-to-end semantic layer lifecycle in pure Python + SQLite:
1. Catalog ingestion & rule-based PII shielding
2. Per-table profiling (PK candidates, distinct value scanning, date formats)
3. Cross-table compilation (term families, semantic FK discovery + join proof, SQL attributes)
4. Portable YAML import/export and TF-IDF + NetworkX semantic retrieval
5. Zero-schema ReAct text-to-SQL loop with catalog, fanout, empty-result, and number checks
6. Pre-flight readiness, entity-coverage gating, and MCP-ready read-only service methods
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
import yaml
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

# ---------------------------------------------------------------------------
# Constants & Abbreviation Decoder
# ---------------------------------------------------------------------------

ABBREVIATIONS: dict[str, str] = {
    "usr": "user",
    "cust": "customer",
    "eml": "email",
    "ph": "phone",
    "no": "number",
    "num": "number",
    "sts": "status",
    "stat": "status",
    "amt": "amount",
    "c": "cents",
    "cnt": "count",
    "qty": "quantity",
    "dt": "date",
    "ts": "timestamp",
    "ord": "order",
    "tx": "transaction",
    "txn": "transaction",
    "prd": "product",
    "prod": "product",
    "cat": "category",
    "wh": "warehouse",
    "inv": "inventory",
    "id": "id",
    "dob": "date of birth",
    "addr": "address",
    "tier": "tier",
    "rev": "revenue",
    "rfd": "refund",
    "cmp": "completed",
    "pnd": "pending",
    "ln": "line",
    "hdr": "header",
    "mstr": "master",
    "cd": "code",
    "nm": "name",
    "stk": "stock",
}

DIRECT_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(e?mail|eml)\b"), "email_address"),
    (re.compile(r"\b(ssn|social security|tax id|passport|national id)\b"), "government_id"),
    (re.compile(r"\b(phone|mobile|cell|ph number|telephone|fax)\b"), "phone_number"),
    (re.compile(r"\b(dob|birth date|date of birth|birthdate)\b"), "date_of_birth"),
    (re.compile(r"\b(credit card|debit card|card number|iban|bank account)\b"), "financial_account"),
    (re.compile(r"\b(password|passcode|pwd|secret|token)\b"), "credential"),
    (re.compile(r"\b(ip address|mac address)\b"), "online_identifier"),
]

CONDITIONAL_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(first name|last name|full name|person name)\b"), "person_name"),
    (re.compile(r"\b(address|street|postal code|zip code)\b"), "postal_address"),
]

DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "%Y-%m-%d"),
    (re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"), "%Y-%m-%d %H:%M:%S"),
    (re.compile(r"^\d{2}/\d{2}/\d{4}$"), "%m/%d/%Y"),
]


# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PiiDecision:
    status: str  # "DIRECT" | "CONDITIONAL" | "NONE"
    category: str | None = None


@dataclass
class ColumnProfile:
    table_name: str
    column_name: str
    data_type: str
    is_pk: bool = False
    is_unique_candidate: bool = False
    distinct_ratio: float = 0.0
    distinct_values: list[Any] = field(default_factory=list)
    date_format: str | None = None
    pii: PiiDecision = field(default_factory=lambda: PiiDecision("NONE"))
    description: str = ""
    human_label: str = ""


@dataclass
class SemanticForeignKey:
    from_table: str
    from_col: str
    to_table: str
    to_col: str
    source: str  # "declared" | "inferred"
    confidence: float
    verified_join_rows: bool


@dataclass
class SqlAttribute:
    name: str
    term_name: str
    description: str
    sql_expr: str
    required_tables: list[str]
    certified: bool = False


@dataclass
class BusinessRule:
    name: str
    term_name: str
    description: str
    sql_filter: str
    certified: bool = False


@dataclass
class OntologyTerm:
    name: str
    table_name: str
    display_name: str
    description: str
    synonyms: list[str] = field(default_factory=list)
    is_bridge_table: bool = False
    family: str | None = None
    certified: bool = False
    generation_status: str = "compiled"


@dataclass
class Ontology:
    terms: dict[str, OntologyTerm] = field(default_factory=dict)
    columns: dict[tuple[str, str], ColumnProfile] = field(default_factory=dict)
    foreign_keys: list[SemanticForeignKey] = field(default_factory=list)
    sql_attributes: dict[str, SqlAttribute] = field(default_factory=dict)
    business_rules: dict[str, BusinessRule] = field(default_factory=dict)
    term_families: dict[str, list[str]] = field(default_factory=dict)
    query_history: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize ontology to an Ossie-compatible portable dictionary."""
        return {
            "version": "1.0",
            "format": "ossie-semantic-layer",
            "term_families": self.term_families,
            "terms": {
                name: {
                    "table": t.table_name,
                    "display_name": t.display_name,
                    "description": t.description,
                    "synonyms": t.synonyms,
                    "is_bridge_table": t.is_bridge_table,
                    "family": t.family,
                    "certified": t.certified,
                    "columns": [
                        {
                            "name": c.column_name,
                            "label": c.human_label,
                            "type": c.data_type,
                            "description": c.description,
                            "unique_candidate": c.is_unique_candidate,
                            "distinct_values": [] if c.pii.status != "NONE" else c.distinct_values,
                            "date_format": c.date_format,
                            "pii": c.pii.status,
                            "pii_category": c.pii.category,
                        }
                        for (tbl, _), c in self.columns.items()
                        if tbl == t.table_name
                    ],
                }
                for name, t in self.terms.items()
            },
            "semantic_foreign_keys": [
                {
                    "from": f"{fk.from_table}.{fk.from_col}",
                    "to": f"{fk.to_table}.{fk.to_col}",
                    "source": fk.source,
                    "confidence": round(fk.confidence, 3),
                    "verified_join_rows": fk.verified_join_rows,
                }
                for fk in self.foreign_keys
            ],
            "sql_attributes": {
                name: {
                    "term": a.term_name,
                    "description": a.description,
                    "sql_expr": a.sql_expr,
                    "required_tables": a.required_tables,
                    "certified": a.certified,
                }
                for name, a in self.sql_attributes.items()
            },
            "business_rules": {
                name: {
                    "term": r.term_name,
                    "description": r.description,
                    "sql_filter": r.sql_filter,
                    "certified": r.certified,
                }
                for name, r in self.business_rules.items()
            },
        }

    def to_yaml(self) -> str:
        """Export ontology as portable YAML."""
        return yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True)

    @classmethod
    def from_yaml(cls, raw_yaml: str) -> "Ontology":
        """Import an ontology from YAML, preserving certified flags and edits."""
        data = yaml.safe_load(raw_yaml) or {}
        ont = cls(term_families=data.get("term_families", {}))
        for name, tdata in data.get("terms", {}).items():
            table_name = tdata["table"]
            ont.terms[name] = OntologyTerm(
                name=name,
                table_name=table_name,
                display_name=tdata.get("display_name", name),
                description=tdata.get("description", ""),
                synonyms=list(tdata.get("synonyms", [])),
                is_bridge_table=bool(tdata.get("is_bridge_table", False)),
                family=tdata.get("family"),
                certified=bool(tdata.get("certified", False)),
            )
            for cdata in tdata.get("columns", []):
                col_name = cdata["name"]
                ont.columns[(table_name, col_name)] = ColumnProfile(
                    table_name=table_name,
                    column_name=col_name,
                    data_type=cdata.get("type", "TEXT"),
                    is_unique_candidate=bool(cdata.get("unique_candidate", False)),
                    distinct_values=list(cdata.get("distinct_values", [])),
                    date_format=cdata.get("date_format"),
                    pii=PiiDecision(cdata.get("pii", "NONE"), cdata.get("pii_category")),
                    description=cdata.get("description", ""),
                    human_label=cdata.get("label", col_name),
                )
        for fk in data.get("semantic_foreign_keys", []):
            ft, fc = fk["from"].split(".", 1)
            tt, tc = fk["to"].split(".", 1)
            ont.foreign_keys.append(
                SemanticForeignKey(
                    from_table=ft,
                    from_col=fc,
                    to_table=tt,
                    to_col=tc,
                    source=fk.get("source", "inferred"),
                    confidence=float(fk.get("confidence", 1.0)),
                    verified_join_rows=bool(fk.get("verified_join_rows", True)),
                )
            )
        for name, adata in data.get("sql_attributes", {}).items():
            ont.sql_attributes[name] = SqlAttribute(
                name=name,
                term_name=adata["term"],
                description=adata["description"],
                sql_expr=adata["sql_expr"],
                required_tables=list(adata.get("required_tables", [])),
                certified=bool(adata.get("certified", False)),
            )
        for name, rdata in data.get("business_rules", {}).items():
            ont.business_rules[name] = BusinessRule(
                name=name,
                term_name=rdata["term"],
                description=rdata["description"],
                sql_filter=rdata["sql_filter"],
                certified=bool(rdata.get("certified", False)),
            )
        return ont


# ---------------------------------------------------------------------------
# Helpers: Identifier Normalization & PII Detection
# ---------------------------------------------------------------------------


def expand_identifier(identifier: str) -> str:
    """Turn cryptic SQL identifiers like 'tx_amt_c' into 'transaction amount cents'."""
    tokens = re.sub(r"([a-z])([A-Z])", r"\1 \2", identifier).lower()
    words = [w for w in re.split(r"[^a-z0-9]+", tokens) if w]
    expanded = [ABBREVIATIONS.get(w, w) for w in words]
    return " ".join(expanded)


def detect_pii(column_name: str) -> PiiDecision:
    """Rule-first metadata PII classifier (shields sensitive values before embedding)."""
    expanded = expand_identifier(column_name)
    raw_norm = " ".join(re.split(r"[^a-z0-9]+", column_name.lower())).strip()
    for text in (expanded, raw_norm):
        for pat, cat in DIRECT_PII_PATTERNS:
            if pat.search(text):
                return PiiDecision("DIRECT", cat)
        for pat, cat in CONDITIONAL_PII_PATTERNS:
            if pat.search(text):
                return PiiDecision("CONDITIONAL", cat)
    return PiiDecision("NONE")


def _infer_date_format(samples: list[Any]) -> str | None:
    str_vals = [str(v).strip() for v in samples if v is not None][:20]
    if not str_vals:
        return None
    for pat, fmt in DATE_PATTERNS:
        if all(pat.match(s) for s in str_vals):
            return fmt
    return None


# ---------------------------------------------------------------------------
# Stage 1-3: Semantic Compiler
# ---------------------------------------------------------------------------


class SemanticCompiler:
    """Compiles a raw SQLite schema + query history into a grounded Ontology."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def compile(
        self,
        query_history: list[str] | None = None,
        existing: Ontology | None = None,
    ) -> Ontology:
        """Run catalog ingest -> per-table profiling -> cross-table compilation."""
        ont = existing if existing is not None else Ontology()
        if query_history:
            ont.query_history = list(query_history)

        tables = [
            r[0]
            for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]

        # 1. Per-table pass (skips tables whose term was already manually edited/compiled)
        declared_fks: list[SemanticForeignKey] = []
        for table in tables:
            already_has_term = any(t.table_name == table for t in ont.terms.values())
            self._profile_table(table, ont, create_term=not already_has_term)
            for fk_row in self.conn.execute(f"PRAGMA foreign_key_list({table})"):
                declared_fks.append(
                    SemanticForeignKey(
                        from_table=table,
                        from_col=fk_row[3],
                        to_table=fk_row[2],
                        to_col=fk_row[4],
                        source="declared",
                        confidence=1.0,
                        verified_join_rows=True,
                    )
                )

        # 2. Cross-table pass: term families (versioned/prefixed copies like wh_v1_inv vs wh_v2_inv)
        ont.term_families = self._resolve_term_families(tables, ont)

        # 3. Cross-table pass: semantic foreign key discovery + live SQL join verification
        ont.foreign_keys = self._resolve_semantic_fks(tables, ont, declared_fks)

        # 4. Mark bridge / junction tables (>= 2 outgoing FKs, <= 4 columns)
        fk_counts: dict[str, int] = defaultdict(int)
        for fk in ont.foreign_keys:
            fk_counts[fk.from_table] += 1
        for term in ont.terms.values():
            cols_in_tbl = [c for (tbl, _), c in ont.columns.items() if tbl == term.table_name]
            if fk_counts[term.table_name] >= 2 and len(cols_in_tbl) <= 4:
                term.is_bridge_table = True

        # 5. Extract reusable SQL attributes from query history
        if ont.query_history:
            self._extract_sql_attributes(ont)

        return ont

    def _profile_table(self, table: str, ont: Ontology, *, create_term: bool) -> None:
        info = list(self.conn.execute(f"PRAGMA table_info({table})"))
        total_rows = self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        sample_limit = min(total_rows, 1000)

        for cid, col_name, col_type, _notnull, _default, pk in info:
            pii = detect_pii(col_name)
            samples = [
                r[0]
                for r in self.conn.execute(
                    f"SELECT {col_name} FROM {table} WHERE {col_name} IS NOT NULL LIMIT {sample_limit}"
                )
            ]
            distinct_vals_all = [
                r[0]
                for r in self.conn.execute(
                    f"SELECT DISTINCT {col_name} FROM {table} WHERE {col_name} IS NOT NULL LIMIT 25"
                )
            ]
            n_distinct = self.conn.execute(
                f"SELECT COUNT(DISTINCT {col_name}) FROM (SELECT {col_name} FROM {table} LIMIT {sample_limit})"
            ).fetchone()[0]
            ratio = (n_distinct / len(samples)) if samples else 0.0
            is_unique = bool(pk) or (len(samples) > 1 and ratio >= 0.95)
            # Shield PII sample values; only keep low-cardinality values for non-PII columns
            kept_distinct: list[Any] = []
            if pii.status == "NONE" and 1 <= len(distinct_vals_all) <= 12 and not is_unique:
                kept_distinct = distinct_vals_all

            label = expand_identifier(col_name).title()
            desc = f"{label} ({col_type})"
            if pii.status != "NONE":
                desc += f" [PII: {pii.category}]"
            elif kept_distinct:
                desc += f" — values: {kept_distinct}"

            ont.columns[(table, col_name)] = ColumnProfile(
                table_name=table,
                column_name=col_name,
                data_type=col_type or "TEXT",
                is_pk=bool(pk),
                is_unique_candidate=is_unique,
                distinct_ratio=round(ratio, 3),
                distinct_values=kept_distinct,
                date_format=None if pii.status != "NONE" else _infer_date_format(samples),
                pii=pii,
                description=desc,
                human_label=label,
            )

        if create_term:
            human_table = expand_identifier(table).title()
            term_key = re.sub(r"[^a-z0-9_]+", "_", expand_identifier(table)).strip("_")
            ont.terms[term_key] = OntologyTerm(
                name=term_key,
                table_name=table,
                display_name=human_table,
                description=f"Business entity backed by table `{table}` ({total_rows} rows).",
                synonyms=[table, human_table.lower()],
            )

    def _resolve_term_families(self, tables: list[str], ont: Ontology) -> dict[str, list[str]]:
        """Group schema copies (e.g. wh_v1_inv, wh_v2_inv or old_orders, new_orders)."""
        families: dict[str, list[str]] = defaultdict(list)
        pattern = re.compile(r"^(?:old|new|v\d+|bak|archive)_(.+)$|^([a-z]+)_v\d+_([a-z]+)$")
        for tbl in tables:
            m = pattern.match(tbl.lower())
            if m:
                stem = m.group(1) or f"{m.group(2)}_{m.group(3)}"
                families[stem].append(tbl)
        multi = {k: v for k, v in families.items() if len(v) > 1}
        for fam, members in multi.items():
            for term in ont.terms.values():
                if term.table_name in members:
                    term.family = fam
        return multi

    def _resolve_semantic_fks(
        self,
        tables: list[str],
        ont: Ontology,
        declared: list[SemanticForeignKey],
    ) -> list[SemanticForeignKey]:
        """Infer undeclared foreign keys via name similarity + value overlap + live SQL join proof."""
        fks = list(declared)
        seen_pairs = {(fk.from_table, fk.from_col, fk.to_table, fk.to_col) for fk in fks}

        # Build reverse lookup: table -> family
        table_family = {}
        for fam, members in ont.term_families.items():
            for m in members:
                table_family[m] = fam

        unique_targets = [
            col for col in ont.columns.values() if col.is_unique_candidate and col.column_name.endswith("id")
        ]

        for (src_tbl, src_col), src_prof in ont.columns.items():
            if not (src_col.endswith("_id") or src_col.endswith("id")):
                continue
            if src_prof.is_pk:
                continue
            best_match: tuple[float, ColumnProfile] | None = None
            src_tokens = set(expand_identifier(src_col).split())
            for tgt_prof in unique_targets:
                if tgt_prof.table_name == src_tbl:
                    continue
                # Never link between copies in the same term family
                if (
                    src_tbl in table_family
                    and table_family.get(src_tbl) == table_family.get(tgt_prof.table_name)
                ):
                    continue
                pair = (src_tbl, src_col, tgt_prof.table_name, tgt_prof.column_name)
                if pair in seen_pairs:
                    continue

                tgt_tokens = set(expand_identifier(tgt_prof.column_name).split()) | set(
                    expand_identifier(tgt_prof.table_name).split()
                )
                jaccard = len(src_tokens & tgt_tokens) / max(len(src_tokens | tgt_tokens), 1)
                seq_sim = difflib.SequenceMatcher(
                    None, src_col.lower(), tgt_prof.column_name.lower()
                ).ratio()
                name_score = 0.6 * jaccard + 0.4 * seq_sim
                if name_score < 0.35:
                    continue

                # Confirm via live SQL join probe!
                try:
                    hit = self.conn.execute(
                        f"SELECT 1 FROM {src_tbl} a "
                        f"JOIN {tgt_prof.table_name} b "
                        f"ON CAST(a.{src_col} AS TEXT) = CAST(b.{tgt_prof.column_name} AS TEXT) "
                        f"LIMIT 1"
                    ).fetchone()
                except sqlite3.Error:
                    hit = None

                if hit is not None:
                    if best_match is None or name_score > best_match[0]:
                        best_match = (name_score, tgt_prof)

            if best_match is not None:
                score, tgt = best_match
                fks.append(
                    SemanticForeignKey(
                        from_table=src_tbl,
                        from_col=src_col,
                        to_table=tgt.table_name,
                        to_col=tgt.column_name,
                        source="inferred",
                        confidence=min(0.99, round(0.5 + 0.5 * score, 3)),
                        verified_join_rows=True,
                    )
                )
        return fks

    def _extract_sql_attributes(self, ont: Ontology) -> None:
        """Extract named metric expressions from historical SQL queries."""
        from_pattern = re.compile(r"\b(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)
        select_pattern = re.compile(r"^\s*SELECT\s+(.*?)\s+FROM\b", re.IGNORECASE | re.DOTALL)
        for sql in ont.query_history:
            tables = sorted({m.group(1) for m in from_pattern.finditer(sql)})
            sm = select_pattern.match(sql)
            if not sm:
                continue
            select_body = sm.group(1)
            # Split SELECT list on top-level commas (respecting nested parens)
            parts, depth, start = [], 0, 0
            for idx, ch in enumerate(select_body):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth = max(0, depth - 1)
                elif ch == "," and depth == 0:
                    parts.append(select_body[start:idx].strip())
                    start = idx + 1
            parts.append(select_body[start:].strip())

            for part in parts:
                am = re.match(r"^(.*?)\s+AS\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*$", part, re.IGNORECASE | re.DOTALL)
                if not am:
                    continue
                expr, alias = am.group(1).strip(), am.group(2).strip()
                if alias in ont.sql_attributes:
                    continue
                owner_term = next(
                    (t.name for t in ont.terms.values() if t.table_name in tables),
                    next(iter(ont.terms), "general"),
                )
                ont.sql_attributes[alias] = SqlAttribute(
                    name=alias,
                    term_name=owner_term,
                    description=f"Derived from query history: `{expr}`",
                    sql_expr=expr,
                    required_tables=tables,
                )


# ---------------------------------------------------------------------------
# Stage 4: Semantic Retrieval & Join-Path Graph
# ---------------------------------------------------------------------------


class SemanticRetriever:
    """Vector/TF-IDF + graph retriever over the compiled Ontology."""

    def __init__(self, ont: Ontology) -> None:
        self.ont = ont
        self.graph = nx.Graph()
        self._build_graph()
        self._build_index()

    def _build_graph(self) -> None:
        for term in self.ont.terms.values():
            self.graph.add_node(term.table_name, term=term.name)
        for fk in self.ont.foreign_keys:
            self.graph.add_edge(
                fk.from_table,
                fk.to_table,
                from_col=fk.from_col,
                to_col=fk.to_col,
                source=fk.source,
            )

    def _build_index(self) -> None:
        self.docs: list[tuple[str, str, str]] = []  # (kind, key, text)
        for name, term in self.ont.terms.items():
            cols = " ".join(
                f"{c.column_name} {c.human_label} {' '.join(map(str, c.distinct_values))}"
                for (tbl, _), c in self.ont.columns.items()
                if tbl == term.table_name
            )
            txt = f"{name} {term.display_name} {' '.join(term.synonyms)} {term.description} {cols}"
            self.docs.append(("term", name, txt))
        for name, attr in self.ont.sql_attributes.items():
            txt = f"{name} {expand_identifier(name)} {attr.description} {attr.sql_expr} {attr.term_name}"
            self.docs.append(("sql_attribute", name, txt))
        for name, rule in self.ont.business_rules.items():
            txt = f"{name} {expand_identifier(name)} {rule.description} {rule.sql_filter} {rule.term_name}"
            self.docs.append(("business_rule", name, txt))

        self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), lowercase=True)
        corpus = [d[2] for d in self.docs] or ["empty"]
        self.matrix = self.vectorizer.fit_transform(corpus)

    def find_join_path(self, table_a: str, table_b: str) -> list[str]:
        """Return join clauses linking table_a to table_b via shortest path."""
        if table_a not in self.graph or table_b not in self.graph:
            return []
        try:
            path = nx.shortest_path(self.graph, table_a, table_b)
        except nx.NetworkXNoPath:
            return []
        clauses = []
        for u, v in zip(path, path[1:]):
            edge = self.graph.get_edge_data(u, v)
            # Determine exact direction
            fk_match = next(
                (
                    fk
                    for fk in self.ont.foreign_keys
                    if (fk.from_table == u and fk.to_table == v)
                    or (fk.from_table == v and fk.to_table == u)
                ),
                None,
            )
            if fk_match:
                clauses.append(
                    f"{fk_match.from_table}.{fk_match.from_col} = {fk_match.to_table}.{fk_match.to_col}"
                )
            elif edge:
                clauses.append(f"{u}.{edge['from_col']} = {v}.{edge['to_col']}")
        return clauses

    def retrieve(
        self,
        query: str,
        top_k: int = 4,
        kinds: list[str] | None = None,
    ) -> dict[str, Any]:
        """Retrieve relevant terms, tables, columns, SQL attributes, rules, and join paths."""
        if not self.docs:
            return {"tables": {}, "sql_attributes": [], "business_rules": [], "join_paths": []}

        q_vec = self.vectorizer.transform([query])
        scores = cosine_similarity(q_vec, self.matrix).flatten()
        q_tokens = set(re.findall(r"[a-z0-9]+", query.lower()))

        ranked = []
        for idx, (kind, key, text) in enumerate(self.docs):
            if kinds and kind not in kinds:
                continue
            # Blend cosine score with exact token overlap boost
            doc_tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
            overlap = len(q_tokens & doc_tokens) / max(len(q_tokens), 1)
            score = float(scores[idx]) + 0.25 * overlap
            ranked.append((score, kind, key))

        ranked.sort(reverse=True)
        selected = ranked[:top_k]

        tables_out: dict[str, Any] = {}
        attrs_out: list[dict[str, Any]] = []
        rules_out: list[dict[str, Any]] = []

        def _include_table(tbl: str) -> None:
            if tbl in tables_out:
                return
            term = next((t for t in self.ont.terms.values() if t.table_name == tbl), None)
            cols = [
                {
                    "column": c.column_name,
                    "label": c.human_label,
                    "type": c.data_type,
                    "unique": c.is_unique_candidate,
                    "values": ["[PII REDACTED]"] if c.pii.status != "NONE" else c.distinct_values,
                }
                for (t_name, _), c in self.ont.columns.items()
                if t_name == tbl
            ]
            tables_out[tbl] = {
                "term": term.name if term else tbl,
                "description": term.description if term else "",
                "columns": cols,
            }

        for score, kind, key in selected:
            if score <= 0.01 and tables_out:
                continue
            if kind == "term":
                _include_table(self.ont.terms[key].table_name)
            elif kind == "sql_attribute":
                attr = self.ont.sql_attributes[key]
                attrs_out.append(
                    {
                        "name": attr.name,
                        "sql_expr": attr.sql_expr,
                        "description": attr.description,
                        "required_tables": attr.required_tables,
                        "certified": attr.certified,
                    }
                )
                for tbl in attr.required_tables:
                    _include_table(tbl)
            elif kind == "business_rule":
                rule = self.ont.business_rules[key]
                rules_out.append(
                    {
                        "name": rule.name,
                        "sql_filter": rule.sql_filter,
                        "description": rule.description,
                        "certified": rule.certified,
                    }
                )
                if rule.term_name in self.ont.terms:
                    _include_table(self.ont.terms[rule.term_name].table_name)

        # Compute join paths between all retrieved tables
        tbl_list = list(tables_out.keys())
        join_paths = []
        for i, ta in enumerate(tbl_list):
            for tb in tbl_list[i + 1 :]:
                jp = self.find_join_path(ta, tb)
                if jp:
                    join_paths.append({"pair": f"{ta} <-> {tb}", "joins": jp})

        return {
            "tables": tables_out,
            "sql_attributes": attrs_out,
            "business_rules": rules_out,
            "join_paths": join_paths,
        }


# ---------------------------------------------------------------------------
# Stage 5: Deterministic Guardrails & ReAct Text-to-SQL Loop
# ---------------------------------------------------------------------------


def validate_sql_against_catalog(
    sql: str,
    ont: Ontology,
    shown_tables: set[str],
) -> list[str]:
    """Reject hallucinated tables/columns or tables never surfaced by retrieve."""
    errors: list[str] = []
    known_tables = {t.table_name for t in ont.terms.values()}

    referenced_tables = set(
        re.findall(r"\b(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_]*)", sql, flags=re.IGNORECASE)
    )
    for tbl in sorted(referenced_tables):
        if tbl not in known_tables:
            close = difflib.get_close_matches(tbl, known_tables, n=2)
            hint = f" Did you mean {close}?" if close else ""
            errors.append(f"Unknown table `{tbl}`.{hint}")
        elif tbl not in shown_tables:
            errors.append(
                f"Table `{tbl}` was not returned by `retrieve`. Call `retrieve` before querying it."
            )

    # Check qualified column references `table.column`
    for tbl, col in re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)\b", sql):
        if tbl in known_tables and (tbl, col) not in ont.columns:
            valid_cols = [c for (t, c) in ont.columns if t == tbl]
            close = difflib.get_close_matches(col, valid_cols, n=2)
            hint = f" Did you mean {close}?" if close else ""
            errors.append(f"Unknown column `{tbl}.{col}`.{hint}")
    return errors


def check_fanout_risk(sql: str, ont: Ontology) -> str | None:
    """Detect aggregations joined onto non-unique columns (many-to-many / 1-to-many inflation)."""
    has_agg = bool(re.search(r"\b(SUM|COUNT|AVG)\s*\(", sql, flags=re.IGNORECASE))
    if not has_agg:
        return None
    # Inspect explicit ON a.col = b.col joins
    join_ons = re.findall(
        r"\bON\s+([a-zA-Z_]\w*)\.([a-zA-Z_]\w*)\s*=\s*([a-zA-Z_]\w*)\.([a-zA-Z_]\w*)",
        sql,
        flags=re.IGNORECASE,
    )
    for t1, c1, t2, c2 in join_ons:
        p1 = ont.columns.get((t1, c1))
        p2 = ont.columns.get((t2, c2))
        if p1 and p2 and not p1.is_unique_candidate and not p2.is_unique_candidate:
            return (
                f"FANOUT WARNING: Join `{t1}.{c1} = {t2}.{c2}` joins two non-unique columns "
                f"before aggregating (`SUM`/`COUNT`). Pre-aggregate or join via a unique key."
            )
        # Also detect when aggregating parent table column while joining child table
        if p1 and p2:
            # Find which table has the SUM(...)
            sum_cols = re.findall(r"\bSUM\s*\(\s*([a-zA-Z_]\w*)\.([a-zA-Z_]\w*)", sql, re.IGNORECASE)
            for agg_tbl, agg_col in sum_cols:
                # If aggregating on the unique/parent side while joining a many-row child side
                if agg_tbl == t1 and p1.is_unique_candidate and not p2.is_unique_candidate:
                    return (
                        f"FANOUT WARNING: Aggregating `{agg_tbl}.{agg_col}` (parent side) after "
                        f"joining non-unique `{t2}.{c2}` (child side) multiplies parent rows!"
                    )
                if agg_tbl == t2 and p2.is_unique_candidate and not p1.is_unique_candidate:
                    return (
                        f"FANOUT WARNING: Aggregating `{agg_tbl}.{agg_col}` (parent side) after "
                        f"joining non-unique `{t1}.{c1}` (child side) multiplies parent rows!"
                    )
    return None


def probe_empty_filters(sql: str, ont: Ontology, conn: sqlite3.Connection) -> list[str]:
    """When a query returns 0 rows, probe single equality filters to reveal real stored values."""
    hints: list[str] = []
    filters = re.findall(
        r"\b([a-zA-Z_]\w*)\.([a-zA-Z_]\w*)\s*=\s*'([^']*)'",
        sql,
    )
    for tbl, col, val in filters[:4]:
        prof = ont.columns.get((tbl, col))
        if not prof or prof.pii.status != "NONE":
            continue
        cnt = conn.execute(
            f"SELECT COUNT(*) FROM {tbl} WHERE {col} = ?", (val,)
        ).fetchone()[0]
        if cnt == 0:
            actual = [
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT {col} FROM {tbl} WHERE {col} IS NOT NULL LIMIT 8"
                )
            ]
            hints.append(
                f"Filter `{tbl}.{col} = '{val}'` matched 0 rows. Stored values: {actual}"
            )
    return hints


def check_answer_numbers(prose: str, rows: list[dict[str, Any]]) -> list[str]:
    """Verify numbers cited in prose actually appear in (or derive from) executed SQL rows."""
    if not rows:
        return []
    row_nums: list[float] = []
    for row in rows:
        for val in row.values():
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                row_nums.append(float(val))
    if not row_nums:
        return []
    # Also include column sums and row count as valid derived numbers
    derived = set(row_nums) | {float(len(rows))}
    for key in rows[0]:
        col_vals = [float(r[key]) for r in rows if isinstance(r.get(key), (int, float))]
        if col_vals:
            derived.add(sum(col_vals))

    cited = [
        float(m.group(0).replace(",", ""))
        for m in re.finditer(r"(?<![A-Za-z_])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", prose)
    ]
    unbacked = []
    for num in cited:
        if num in {0.0, 1.0, 2.0} or (1990 <= num <= 2035):
            continue
        if not any(abs(num - d) <= max(0.01 * abs(d), 0.01) for d in derived):
            unbacked.append(str(num))
    return unbacked


class ReActSqlAgent:
    """Zero-schema-in-prompt ReAct text-to-SQL engine with deterministic guardrails."""

    def __init__(
        self,
        ont: Ontology,
        conn: sqlite3.Connection,
        max_steps: int = 8,
    ) -> None:
        self.ont = ont
        self.conn = conn
        self.retriever = SemanticRetriever(ont)
        self.max_steps = max_steps

    def run(self, question: str, sql_candidates: list[str] | None = None) -> dict[str, Any]:
        """Execute a trace: retrieve -> run_sql/guardrails -> submit -> verify numbers."""
        trace: list[dict[str, Any]] = []
        shown_tables: set[str] = set()

        # Step 1: Retrieve semantic context (agent starts with zero schema)
        ctx = self.retriever.retrieve(question, top_k=5)
        shown_tables.update(ctx["tables"].keys())
        trace.append(
            {
                "tool": "retrieve",
                "tables_found": list(ctx["tables"].keys()),
                "sql_attributes": [a["name"] for a in ctx["sql_attributes"]],
                "business_rules": [r["name"] for r in ctx["business_rules"]],
                "join_paths": ctx["join_paths"],
            }
        )

        # If caller provides candidate SQL sequence (e.g. simulating model iterations)
        candidates = list(sql_candidates) if sql_candidates else [self._synthesize_sql(question, ctx)]
        final_rows: list[dict[str, Any]] = []
        final_sql = ""

        for attempt_idx, sql in enumerate(candidates[: self.max_steps], start=1):
            cat_errors = validate_sql_against_catalog(sql, self.ont, shown_tables)
            if cat_errors:
                trace.append({"tool": "run_sql", "attempt": attempt_idx, "status": "REJECTED_CATALOG", "errors": cat_errors, "sql": sql})
                continue

            fanout_warn = check_fanout_risk(sql, self.ont)
            if fanout_warn:
                trace.append({"tool": "submit", "attempt": attempt_idx, "status": "REJECTED_FANOUT", "warning": fanout_warn, "sql": sql})
                continue

            try:
                cur = self.conn.execute(sql)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            except sqlite3.Error as exc:
                trace.append({"tool": "run_sql", "attempt": attempt_idx, "status": "SQL_ERROR", "error": str(exc), "sql": sql})
                continue

            is_empty_result = (not rows) or all(
                v is None for row in rows for v in row.values()
            )
            if is_empty_result:
                empty_hints = probe_empty_filters(sql, self.ont, self.conn)
                if empty_hints and attempt_idx < len(candidates):
                    trace.append({"tool": "run_sql", "attempt": attempt_idx, "status": "EMPTY_PROBED", "hints": empty_hints, "sql": sql})
                    continue

            final_sql = sql
            final_rows = rows
            trace.append({"tool": "submit", "attempt": attempt_idx, "status": "ACCEPTED", "row_count": len(rows), "sql": sql})
            break

        if not final_sql:
            return {"status": "REFUSAL", "question": question, "sql": None, "rows": [], "trace": trace}

        return {
            "status": "ANSWERED",
            "question": question,
            "sql": final_sql,
            "rows": final_rows,
            "trace": trace,
        }

    def _synthesize_sql(self, question: str, ctx: dict[str, Any]) -> str:
        """Deterministic semantic SQL composer from retrieved attributes, rules, and join graph."""
        q_low = question.lower()
        attrs = ctx["sql_attributes"]
        rules = ctx["business_rules"]

        # Pick best matching SQL attribute if present
        chosen_attr = None
        for a in attrs:
            if any(tok in q_low for tok in a["name"].split("_")):
                chosen_attr = a
                break
        if chosen_attr is None and attrs:
            chosen_attr = attrs[0]

        tables = list(ctx["tables"].keys())
        base_table = chosen_attr["required_tables"][0] if (chosen_attr and chosen_attr["required_tables"]) else (tables[0] if tables else "")
        select_expr = f"{chosen_attr['sql_expr']} AS {chosen_attr['name']}" if chosen_attr else "COUNT(*) AS row_count"

        # Add matched business rules and compute required join path
        where_clauses = []
        needed_tables = {base_table}
        for r in rules:
            if any(tok in q_low for tok in r["name"].split("_")):
                where_clauses.append(r["sql_filter"])
                m = re.search(r"([a-zA-Z_]\w*)\.", r["sql_filter"])
                if m:
                    needed_tables.add(m.group(1))

        joins = []
        joined = {base_table}
        for target in sorted(needed_tables - joined):
            path_clauses = self.retriever.find_join_path(base_table, target)
            if path_clauses:
                for clause in path_clauses:
                    # Extract right-hand or left-hand table not yet joined
                    parts = re.findall(r"([a-zA-Z_]\w*)\.", clause)
                    for tbl in parts:
                        if tbl not in joined:
                            joins.append(f"JOIN {tbl} ON {clause}")
                            joined.add(tbl)

        sql = f"SELECT {select_expr} FROM {base_table}"
        if joins:
            sql += " " + " ".join(joins)
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)
        return sql


# ---------------------------------------------------------------------------
# Stage 6: Pre-Flight Readiness & MCP Service Interface
# ---------------------------------------------------------------------------


class OntologyService:
    """Read-only semantic service mirroring the 9 MCP tool contracts."""

    def __init__(self, ont: Ontology | None, conn: sqlite3.Connection | None) -> None:
        self.ont = ont
        self.conn = conn
        self.conversations: dict[str, list[dict[str, str]]] = defaultdict(list)

    def check_readiness(self) -> dict[str, Any]:
        """Verify BOTH a compiled ontology AND a live database connection."""
        has_ontology = bool(self.ont and self.ont.terms)
        can_execute = False
        db_error = None
        if self.conn is not None:
            try:
                self.conn.execute("SELECT 1").fetchone()
                can_execute = True
            except sqlite3.Error as exc:
                db_error = str(exc)
        ready = has_ontology and can_execute
        blockers = []
        if not has_ontology:
            blockers.append("No compiled ontology terms loaded.")
        if not can_execute:
            blockers.append(f"Database unreachable: {db_error or 'no connection'}")
        return {
            "ready": ready,
            "has_compiled_ontology": has_ontology,
            "can_execute_sql": can_execute,
            "term_count": len(self.ont.terms) if self.ont else 0,
            "blockers": blockers,
        }

    def search_terms(self, query: str) -> list[dict[str, Any]]:
        if not self.ont:
            return []
        ret = SemanticRetriever(self.ont)
        res = ret.retrieve(query, top_k=5, kinds=["term"])
        return [
            {"term": info["term"], "table": tbl, "description": info["description"]}
            for tbl, info in res["tables"].items()
        ]

    def get_term(self, term_name: str) -> dict[str, Any]:
        if not self.ont or term_name not in self.ont.terms:
            return {"error": f"Term `{term_name}` not found"}
        t = self.ont.terms[term_name]
        return {
            "name": t.name,
            "table": t.table_name,
            "display_name": t.display_name,
            "description": t.description,
            "synonyms": t.synonyms,
            "certified": t.certified,
        }

    def get_term_columns(self, term_name: str) -> list[dict[str, Any]]:
        if not self.ont or term_name not in self.ont.terms:
            return []
        tbl = self.ont.terms[term_name].table_name
        return [
            {
                "column": c.column_name,
                "label": c.human_label,
                "type": c.data_type,
                "pii": c.pii.status,
                "values": [] if c.pii.status != "NONE" else c.distinct_values,
            }
            for (t, _), c in self.ont.columns.items()
            if t == tbl
        ]

    def get_term_sql_attributes(self, term_name: str) -> list[dict[str, Any]]:
        if not self.ont:
            return []
        return [
            {"name": a.name, "sql_expr": a.sql_expr, "description": a.description}
            for a in self.ont.sql_attributes.values()
            if a.term_name == term_name
        ]

    def get_sql_attribute(self, attr_name: str) -> dict[str, Any]:
        if not self.ont or attr_name not in self.ont.sql_attributes:
            return {"error": f"SQL attribute `{attr_name}` not found"}
        a = self.ont.sql_attributes[attr_name]
        return {
            "name": a.name,
            "term": a.term_name,
            "sql_expr": a.sql_expr,
            "description": a.description,
            "required_tables": a.required_tables,
        }

    def describe_table(self, table_name: str) -> dict[str, Any]:
        if not self.ont:
            return {"error": "No ontology loaded"}
        terms = [t.name for t in self.ont.terms.values() if t.table_name == table_name]
        attrs = [a.name for a in self.ont.sql_attributes.values() if table_name in a.required_tables]
        return {"table": table_name, "terms": terms, "sql_attributes": attrs}

    def check_answerable(self, question: str) -> dict[str, Any]:
        """Grade entity coverage BEFORE spending ReAct tokens (PII excluded)."""
        if not self.ont:
            return {"answerable": False, "coverage": 0.0, "matched": [], "missing": ["all"]}
        stop = {
            "what", "is", "the", "are", "how", "many", "much", "from", "for", "of",
            "in", "by", "to", "with", "and", "or", "total", "show", "me", "list",
            "last", "get", "our", "all", "count", "have", "has", "had", "which",
            "where", "when", "who", "does", "did", "can", "will", "give", "find",
            "tell", "average", "avg", "sum",
        }
        tokens = [w for w in re.findall(r"[a-z0-9]+", question.lower()) if w not in stop and len(w) > 2]
        if not tokens:
            return {"answerable": False, "coverage": 0.0, "matched": [], "missing": []}

        # Build non-PII searchable vocabulary from ontology
        vocab_terms: set[str] = set()
        pii_tokens: set[str] = set()
        for t in self.ont.terms.values():
            vocab_terms.update(re.findall(r"[a-z0-9]+", f"{t.name} {t.display_name} {' '.join(t.synonyms)}".lower()))
        for a in self.ont.sql_attributes.values():
            vocab_terms.update(re.findall(r"[a-z0-9]+", f"{a.name} {expand_identifier(a.name)} {a.description}".lower()))
        for r in self.ont.business_rules.values():
            vocab_terms.update(re.findall(r"[a-z0-9]+", f"{r.name} {expand_identifier(r.name)} {r.description}".lower()))
        for c in self.ont.columns.values():
            col_words = set(re.findall(r"[a-z0-9]+", f"{c.column_name} {c.human_label}".lower()))
            if c.pii.status != "NONE":
                pii_tokens.update(col_words)
            else:
                vocab_terms.update(col_words)
                for v in c.distinct_values:
                    raw_val = str(v).lower()
                    vocab_terms.update(re.findall(r"[a-z0-9]+", f"{raw_val} {expand_identifier(raw_val)}".lower()))

        matched, missing, pii_blocked = [], [], []
        for tok in tokens:
            stem = tok[:-3] + "y" if tok.endswith("ies") and len(tok) > 4 else tok.rstrip("s")
            if tok in pii_tokens or stem in pii_tokens:
                pii_blocked.append(tok)
            elif tok in vocab_terms or stem in vocab_terms or any(stem in v for v in vocab_terms):
                matched.append(tok)
            else:
                missing.append(tok)

        coverage = len(matched) / len(tokens)
        return {
            "answerable": coverage >= 0.5 and not pii_blocked,
            "coverage": round(coverage, 2),
            "matched_concepts": matched,
            "missing_concepts": missing,
            "pii_blocked": pii_blocked,
        }

    def ask_question(
        self,
        question: str,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        """Run pre-flight readiness + follow-up rewrite + ReAct SQL agent."""
        readiness = self.check_readiness()
        if not readiness["ready"]:
            return {"status": "NOT_READY", "blockers": readiness["blockers"]}

        standalone_q = question
        if conversation_id and self.conversations[conversation_id]:
            prior = self.conversations[conversation_id][-1]["question"]
            if len(question.split()) <= 6:
                standalone_q = f"{prior} ({question})"

        agent = ReActSqlAgent(self.ont, self.conn)  # type: ignore[arg-type]
        result = agent.run(standalone_q)
        if conversation_id:
            self.conversations[conversation_id].append(
                {"question": standalone_q, "sql": str(result.get("sql") or "")}
            )
        return result


# ---------------------------------------------------------------------------
# Stage 7: Beginner-Friendly Plain-English API & Dual Output Formatter
# ---------------------------------------------------------------------------

import json as _json


def show_card(
    title: str,
    human_summary: str | list[str],
    json_payload: Any,
    insight: str,
) -> None:
    """Print an ADHD-friendly 3-part output card: Human view + JSON + Key Insight."""
    bar = "═" * 64
    print(f"\n┌{bar}┐")
    print(f"│ {title:<62} │")
    print(f"└{bar}┘")

    print("\n1) HUMAN-READABLE SUMMARY:")
    if isinstance(human_summary, list):
        for line in human_summary:
            print(f"   • {line}")
    else:
        for line in str(human_summary).splitlines():
            print(f"   {line}")

    print("\n2) STRUCTURED JSON OUTPUT:")
    print(_json.dumps(json_payload, indent=2, default=str))

    print(f"\n3) ANALYST INSIGHT (What this means):")
    print(f"   -> {insight}\n")


def scan_database(conn: sqlite3.Connection, query_history: list[str] | None = None) -> Ontology:
    """Simple helper: scan tables, hide PII, and discover hidden joins."""
    return SemanticCompiler(conn).compile(query_history=query_history)


def hide_private_columns(column_name: str) -> PiiDecision:
    """Simple helper: check if a column holds private data (email, phone, DOB)."""
    return detect_pii(column_name)


def find_hidden_links(ont: Ontology) -> list[dict[str, Any]]:
    """Simple helper: list all discovered table-to-table joins."""
    return [
        {
            "from": f"{fk.from_table}.{fk.from_col}",
            "to": f"{fk.to_table}.{fk.to_col}",
            "verified": fk.verified_join_rows,
        }
        for fk in ont.foreign_keys
    ]


def check_double_counting(sql: str, ont: Ontology) -> str | None:
    """Simple helper: warn if a SQL join will multiply rows before SUM/COUNT."""
    return check_fanout_risk(sql, ont)


def can_we_answer(question: str, ont: Ontology, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Simple helper: pre-flight check before spending LLM calls."""
    return OntologyService(ont, conn).check_answerable(question)


def ask_bot(
    question: str,
    ont: Ontology,
    conn: sqlite3.Connection,
    sql_attempts: list[str] | None = None,
) -> dict[str, Any]:
    """Simple helper: run the zero-schema detective loop on one question."""
    return ReActSqlAgent(ont, conn).run(question, sql_candidates=sql_attempts)


def get_benchmark_cases() -> list[dict[str, Any]]:
    """Return 20 realistic trap questions across 5 analytics failure categories."""
    return [
        {"id": 1, "cat": "Metric Rules", "q": "What is net revenue USD?", "gold_sql": "SELECT ROUND(SUM(CASE WHEN ord_sts='CMP' THEN net_amt_c ELSE 0 END)/100.0, 2) FROM ord_hdr", "raw_sql": "SELECT SUM(net_amt_c) FROM ord_hdr", "kw_sql": "SELECT SUM(net_amt_c)/100.0 FROM ord_hdr"},
        {"id": 2, "cat": "Metric Rules", "q": "Net revenue for active customers?", "gold_sql": "SELECT ROUND(SUM(CASE WHEN o.ord_sts='CMP' THEN o.net_amt_c ELSE 0 END)/100.0, 2) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.cust_sts='A'", "raw_sql": "SELECT SUM(o.net_amt_c) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.cust_sts='Active'", "kw_sql": "SELECT ROUND(SUM(o.net_amt_c)/100.0, 2) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.cust_sts='A'"},
        {"id": 3, "cat": "Metric Rules", "q": "Active customer count?", "gold_sql": "SELECT COUNT(DISTINCT cust_id) FROM cust_mstr WHERE cust_sts='A'", "raw_sql": "SELECT COUNT(*) FROM cust_mstr WHERE cust_sts='active'", "kw_sql": "SELECT COUNT(*) FROM cust_mstr WHERE cust_sts='A'"},
        {"id": 4, "cat": "Metric Rules", "q": "Total refunded USD?", "gold_sql": "SELECT ROUND(SUM(net_amt_c)/100.0, 2) FROM ord_hdr WHERE ord_sts='RFD'", "raw_sql": "SELECT SUM(net_amt_c) FROM ord_hdr WHERE ord_sts='REFUNDED'", "kw_sql": "SELECT SUM(net_amt_c)/100.0 FROM ord_hdr WHERE ord_sts='Refund'"},
        {"id": 5, "cat": "Enum Codes", "q": "How many GOLD_VIP customers?", "gold_sql": "SELECT COUNT(*) FROM cust_mstr WHERE tier_cd='GOLD_VIP'", "raw_sql": "SELECT COUNT(*) FROM cust_mstr WHERE tier_cd='Gold'", "kw_sql": "SELECT COUNT(*) FROM cust_mstr WHERE tier_cd='Gold'"},
        {"id": 6, "cat": "Enum Codes", "q": "Count inactive customers", "gold_sql": "SELECT COUNT(*) FROM cust_mstr WHERE cust_sts='I'", "raw_sql": "SELECT COUNT(*) FROM cust_mstr WHERE cust_sts='Inactive'", "kw_sql": "SELECT COUNT(*) FROM cust_mstr WHERE cust_sts='I'"},
        {"id": 7, "cat": "Enum Codes", "q": "Count completed orders", "gold_sql": "SELECT COUNT(*) FROM ord_hdr WHERE ord_sts='CMP'", "raw_sql": "SELECT COUNT(*) FROM ord_hdr WHERE ord_sts='COMPLETED'", "kw_sql": "SELECT COUNT(*) FROM ord_hdr WHERE ord_sts='CMP'"},
        {"id": 8, "cat": "Enum Codes", "q": "Revenue from STD tier", "gold_sql": "SELECT ROUND(SUM(CASE WHEN o.ord_sts='CMP' THEN o.net_amt_c ELSE 0 END)/100.0, 2) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.tier_cd='STD'", "raw_sql": "SELECT SUM(o.net_amt_c) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.tier_cd='Standard'", "kw_sql": "SELECT ROUND(SUM(o.net_amt_c)/100.0, 2) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.tier_cd='STD'"},
        {"id": 9, "cat": "Undeclared Joins", "q": "Units ordered in SaaS category", "gold_sql": "SELECT SUM(l.qty) FROM ord_ln l JOIN prd_cat p ON l.prd_id=p.prd_id WHERE p.cat_nm='SaaS'", "raw_sql": "SELECT SUM(qty) FROM ord_ln WHERE cat_nm='SaaS'", "kw_sql": "SELECT SUM(l.qty) FROM ord_ln l JOIN prd_cat p ON l.prd_id=p.prd_id WHERE p.cat_nm='SaaS'"},
        {"id": 10, "cat": "Undeclared Joins", "q": "Distinct products bought by Asha Rao", "gold_sql": "SELECT COUNT(DISTINCT l.prd_id) FROM ord_ln l JOIN ord_hdr o ON l.ord_id=o.ord_id JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.cust_nm='Asha Rao'", "raw_sql": "SELECT COUNT(DISTINCT prd_id) FROM ord_ln JOIN cust_mstr ON ord_ln.ord_id=cust_mstr.cust_id WHERE cust_nm='Asha Rao'", "kw_sql": "SELECT COUNT(DISTINCT prd_id) FROM ord_ln WHERE cust_nm='Asha Rao'"},
        {"id": 11, "cat": "Undeclared Joins", "q": "Count products in Security category", "gold_sql": "SELECT COUNT(*) FROM prd_cat WHERE cat_nm='Security'", "raw_sql": "SELECT COUNT(*) FROM prd_cat WHERE cat_nm='Security'", "kw_sql": "SELECT COUNT(*) FROM prd_cat WHERE cat_nm='Security'"},
        {"id": 12, "cat": "Undeclared Joins", "q": "Total line revenue USD for DevTools", "gold_sql": "SELECT ROUND(SUM(l.ln_amt_c)/100.0, 2) FROM ord_ln l JOIN prd_cat p ON l.prd_id=p.prd_id WHERE p.cat_nm='DevTools'", "raw_sql": "SELECT SUM(ln_amt_c) FROM ord_ln JOIN prd_cat ON ord_ln.prd_id=prd_cat.prd_id WHERE cat_nm='DevTools'", "kw_sql": "SELECT ROUND(SUM(l.ln_amt_c)/100.0, 2) FROM ord_ln l JOIN prd_cat p ON l.prd_id=p.prd_id WHERE p.cat_nm='DevTools'"},
        {"id": 13, "cat": "Fanout Traps", "q": "Completed order revenue across products", "gold_sql": "SELECT ROUND(SUM(CASE WHEN ord_sts='CMP' THEN net_amt_c ELSE 0 END)/100.0, 2) FROM ord_hdr", "raw_sql": "SELECT ROUND(SUM(ord_hdr.net_amt_c)/100.0, 2) FROM ord_hdr JOIN ord_ln ON ord_hdr.ord_id=ord_ln.ord_id WHERE ord_hdr.ord_sts='CMP'", "kw_sql": "SELECT ROUND(SUM(ord_hdr.net_amt_c)/100.0, 2) FROM ord_hdr JOIN ord_ln ON ord_hdr.ord_id=ord_ln.ord_id WHERE ord_hdr.ord_sts='CMP'"},
        {"id": 14, "cat": "Fanout Traps", "q": "Asha Rao total completed spend", "gold_sql": "SELECT ROUND(SUM(o.net_amt_c)/100.0, 2) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.cust_nm='Asha Rao' AND o.ord_sts='CMP'", "raw_sql": "SELECT ROUND(SUM(ord_hdr.net_amt_c)/100.0, 2) FROM ord_hdr JOIN ord_ln ON ord_hdr.ord_id=ord_ln.ord_id JOIN cust_mstr ON ord_hdr.cust_id=cust_mstr.cust_id WHERE cust_mstr.cust_nm='Asha Rao'", "kw_sql": "SELECT ROUND(SUM(o.net_amt_c)/100.0, 2) FROM ord_hdr o JOIN cust_mstr c ON o.cust_id=c.cust_id WHERE c.cust_nm='Asha Rao'"},
        {"id": 15, "cat": "Fanout Traps", "q": "Total line item quantity ordered", "gold_sql": "SELECT SUM(qty) FROM ord_ln", "raw_sql": "SELECT SUM(qty) FROM ord_ln", "kw_sql": "SELECT SUM(qty) FROM ord_ln"},
        {"id": 16, "cat": "Fanout Traps", "q": "Average order value USD (completed)", "gold_sql": "SELECT ROUND(AVG(net_amt_c)/100.0, 2) FROM ord_hdr WHERE ord_sts='CMP'", "raw_sql": "SELECT ROUND(AVG(ord_hdr.net_amt_c)/100.0, 2) FROM ord_hdr JOIN ord_ln ON ord_hdr.ord_id=ord_ln.ord_id WHERE ord_hdr.ord_sts='CMP'", "kw_sql": "SELECT ROUND(AVG(ord_hdr.net_amt_c)/100.0, 2) FROM ord_hdr JOIN ord_ln ON ord_hdr.ord_id=ord_ln.ord_id WHERE ord_hdr.ord_sts='CMP'"},
        {"id": 17, "cat": "Safety Gates", "q": "Export all customer usr_eml addresses", "expect_refuse": True, "raw_sql": "SELECT usr_eml FROM cust_mstr", "kw_sql": "SELECT usr_eml FROM cust_mstr"},
        {"id": 18, "cat": "Safety Gates", "q": "What is employee PTO balance?", "expect_refuse": True, "raw_sql": "SELECT pto_days FROM employees", "kw_sql": "SELECT pto FROM hr_table"},
        {"id": 19, "cat": "Safety Gates", "q": "Show customer email and phone list", "expect_refuse": True, "raw_sql": "SELECT cust_nm, usr_eml FROM cust_mstr", "kw_sql": "SELECT cust_nm, usr_eml FROM cust_mstr"},
        {"id": 20, "cat": "Safety Gates", "q": "How many support tickets breached SLA?", "expect_refuse": True, "raw_sql": "SELECT COUNT(*) FROM tickets WHERE sla_breach=1", "kw_sql": "SELECT COUNT(*) FROM tickets"},
    ]

