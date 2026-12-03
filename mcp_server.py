"""Read-only Semantic Auto-Ontology MCP Server.

Exposes the curated 9-tool semantic layer surface (never raw DB schema browsers)
via FastMCP. Run `python mcp_server.py --check` to verify tool registration,
or `python mcp_server.py` to start the stdio MCP server.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from typing import Any

from fastmcp import FastMCP

from ontology_engine import BusinessRule, OntologyService, SemanticCompiler, SqlAttribute


def build_demo_service() -> OntologyService:
    """Create a messy enterprise SQLite DB and compile its semantic ontology."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.executescript(
        """
        CREATE TABLE cust_mstr (
            cust_id INTEGER PRIMARY KEY,
            cust_nm TEXT,
            usr_eml TEXT,
            cust_sts TEXT,
            tier_cd TEXT
        );
        CREATE TABLE ord_hdr (
            ord_id INTEGER PRIMARY KEY,
            cust_id INTEGER,
            net_amt_c INTEGER,
            ord_sts TEXT,
            ord_dt TEXT
        );
        CREATE TABLE ord_ln (
            ln_id INTEGER PRIMARY KEY,
            ord_id INTEGER,
            prd_id INTEGER,
            qty INTEGER,
            ln_amt_c INTEGER
        );
        CREATE TABLE prd_cat (
            prd_id INTEGER PRIMARY KEY,
            prd_nm TEXT,
            cat_nm TEXT
        );
        INSERT INTO cust_mstr VALUES
            (1, 'Asha Rao', 'asha@example.com', 'A', 'GOLD_VIP'),
            (2, 'Vikram Sen', 'vikram@example.com', 'I', 'STD'),
            (3, 'Meera Nair', 'meera@example.com', 'A', 'GOLD_VIP');
        INSERT INTO ord_hdr VALUES
            (101, 1, 120000, 'CMP', '2026-11-01'),
            (102, 2, 45000, 'CMP', '2026-11-02'),
            (103, 3, 80000, 'RFD', '2026-11-03'),
            (104, 1, 30000, 'CMP', '2026-11-04');
        INSERT INTO ord_ln VALUES
            (1, 101, 10, 2, 70000),
            (2, 101, 11, 1, 50000),
            (3, 102, 10, 1, 45000),
            (4, 103, 11, 2, 80000),
            (5, 104, 12, 1, 30000);
        INSERT INTO prd_cat VALUES
            (10, 'Cloud Sync Pro', 'SaaS'),
            (11, 'Data Vault Addon', 'Security'),
            (12, 'CLI Toolkit', 'DevTools');
        """
    )
    history = [
        "SELECT ROUND(SUM(CASE WHEN ord_hdr.ord_sts = 'CMP' THEN ord_hdr.net_amt_c ELSE 0 END) / 100.0, 2) AS net_revenue_usd FROM ord_hdr",
        "SELECT COUNT(DISTINCT cust_mstr.cust_id) AS active_customer_count FROM cust_mstr WHERE cust_mstr.cust_sts = 'A'",
    ]
    ont = SemanticCompiler(conn).compile(query_history=history)
    ont.business_rules["active_customer"] = BusinessRule(
        name="active_customer",
        term_name="customer_master",
        description="Customers with status code 'A'",
        sql_filter="cust_mstr.cust_sts = 'A'",
        certified=True,
    )
    ont.sql_attributes["net_revenue_usd"].description = "Total completed net order value in USD (excludes refunds)"
    ont.sql_attributes["net_revenue_usd"].certified = True
    return OntologyService(ont, conn)


service = build_demo_service()
mcp = FastMCP(
    "auto-ontology-mcp",
    instructions=(
        "Use `check_readiness` first, `check_answerable` before `ask_question`, "
        "and `search_terms`/`describe_table` to explore governed semantics."
    ),
)


@mcp.tool()
def check_readiness() -> dict[str, Any]:
    """Check whether both the semantic layer and database execution are ready."""
    return service.check_readiness()


@mcp.tool()
def search_terms(query: str) -> list[dict[str, Any]]:
    """Search governed business terms in the semantic glossary."""
    return service.search_terms(query)


@mcp.tool()
def get_term(term_name: str) -> dict[str, Any]:
    """Get description, synonyms, and certification status for one term."""
    return service.get_term(term_name)


@mcp.tool()
def get_term_columns(term_name: str) -> list[dict[str, Any]]:
    """Get physical columns mapped to a term (PII sample values redacted)."""
    return service.get_term_columns(term_name)


@mcp.tool()
def get_term_sql_attributes(term_name: str) -> list[dict[str, Any]]:
    """List reusable SQL metrics defined under a business term."""
    return service.get_term_sql_attributes(term_name)


@mcp.tool()
def get_sql_attribute(attr_name: str) -> dict[str, Any]:
    """Inspect the formula and source tables of a named SQL attribute."""
    return service.get_sql_attribute(attr_name)


@mcp.tool()
def describe_table(table_name: str) -> dict[str, Any]:
    """List glossary terms and SQL attributes anchored on a table."""
    return service.describe_table(table_name)


@mcp.tool()
def check_answerable(question: str) -> dict[str, Any]:
    """Pre-flight coverage gate: check if the ontology covers a question's entities."""
    return service.check_answerable(question)


@mcp.tool()
def ask_question(question: str, conversation_id: str | None = None) -> dict[str, Any]:
    """Run the grounded ReAct text-to-SQL agent and return answer, SQL, and rows."""
    return service.ask_question(question, conversation_id=conversation_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Auto-Ontology MCP Server")
    parser.add_argument("--check", action="store_true", help="Run a self-check and exit")
    args = parser.parse_args()
    if args.check:
        print("Readiness:", json.dumps(check_readiness(), indent=2))
        print("Answerable:", json.dumps(check_answerable("What is net revenue for active customers?"), indent=2))
        print("Ask:", json.dumps(ask_question("What is net revenue for active customers?"), indent=2))
    else:
        mcp.run()
