"""doc-intel MCP server: search tools over the Gold layer, hosted as a Databricks App.

Tools
  semantic_search  - meaning-based search over the Vector Search index (optionally hybrid)
  keyword_search   - exact phrase / all-words search over gold.chunks via SQL
  list_documents   - the indexed documents, publishers and source URLs

Every result carries a citation: title, publisher, section, page range and source URL.

Security model
  - Callers reach this server only through Databricks Apps OAuth and need CAN USE on the app.
  - Data is read as the app's own service principal, which is granted read-only access to the
    gold schema (USE CATALOG / USE SCHEMA / SELECT) and CAN USE on one SQL warehouse. Nothing else.
  - All tools are read-only; SQL uses bound parameters, never string concatenation of user input.
"""

import html
import json
import os
import re

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import Disposition, Format, StatementParameterListItem
from mcp.server.fastmcp import FastMCP

INDEX = os.environ.get("VS_INDEX", "doc_intel.gold.chunks_index")
CHUNKS = os.environ.get("CHUNKS_TABLE", "doc_intel.gold.chunks")
WAREHOUSE_ID = os.environ.get("DATABRICKS_WAREHOUSE_ID", "")
PORT = int(os.environ.get("DATABRICKS_APP_PORT", "8000"))
MAX_RESULTS = 20
EXCERPT_CHARS = 900
PUBLISHERS = {"NICE", "National Cancer Institute"}

w = WorkspaceClient()  # authenticates as the app's service principal (env injected by Databricks Apps)

mcp = FastMCP(
    "doc-intel-search",
    instructions=(
        "Search tools over a curated set of public cancer diagnosis and treatment documents: "
        "10 NICE (UK) clinical guidelines and 9 NCI PDQ (US) health professional treatment summaries. "
        "Use semantic_search for questions in natural language, keyword_search for exact drug names, "
        "codes or phrases, and list_documents to see what is covered. Always cite title and pages."
    ),
    host="0.0.0.0",
    port=PORT,
    stateless_http=True,
)

COLUMNS = ["chunk_id", "title", "publisher", "source_url", "section_heading",
           "page_start", "page_end", "chunk_text"]


# ---------------- helpers ----------------
def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")  # strip leftover formatting tags from the parser
    return re.sub(r"[ \t]+", " ", html.unescape(text)).strip()


def _excerpt(text: str, focus: str | None = None) -> str:
    text = _clean(text)
    if len(text) <= EXCERPT_CHARS:
        return text
    if focus:
        i = text.lower().find(focus.lower())
        if i > 0:
            start = max(0, i - EXCERPT_CHARS // 3)
            return ("…" if start else "") + text[start:start + EXCERPT_CHARS] + "…"
    return text[:EXCERPT_CHARS] + "…"


def _pages(start, end) -> str:
    start, end = int(start), int(end)
    return f"p. {start}" if start == end else f"pp. {start}–{end}"


def _result(row: dict, score=None, focus=None) -> dict:
    out = {
        "citation": f"{row['title']} ({row['publisher']}), {row['section_heading'] or 'General'}, "
                    f"{_pages(row['page_start'], row['page_end'])}",
        "title": row["title"],
        "publisher": row["publisher"],
        "section": row["section_heading"],
        "page_start": int(row["page_start"]),
        "page_end": int(row["page_end"]),
        "source_url": row["source_url"],
        "chunk_id": row["chunk_id"],
        "excerpt": _excerpt(row["chunk_text"], focus),
    }
    if score is not None:
        out["relevance_score"] = round(float(score), 4)
    return out


def _check_publisher(publisher: str | None) -> str | None:
    if publisher and publisher not in PUBLISHERS:
        raise ValueError(f"publisher must be one of {sorted(PUBLISHERS)} or omitted")
    return publisher


def _sql(statement: str, params: dict) -> list[dict]:
    if not WAREHOUSE_ID:
        raise RuntimeError("No SQL warehouse configured for keyword search")
    resp = w.statement_execution.execute_statement(
        warehouse_id=WAREHOUSE_ID,
        statement=statement,
        parameters=[StatementParameterListItem(name=k, value=str(v)) for k, v in params.items()],
        wait_timeout="30s",
        format=Format.JSON_ARRAY,
        disposition=Disposition.INLINE,
    )
    state = resp.status.state.value if resp.status and resp.status.state else "UNKNOWN"
    if state != "SUCCEEDED":
        msg = resp.status.error.message if resp.status and resp.status.error else state
        raise RuntimeError(f"Query failed: {msg}")
    cols = [c.name for c in resp.manifest.schema.columns]
    return [dict(zip(cols, r)) for r in (resp.result.data_array or [])] if resp.result else []


# ---------------- tools ----------------
@mcp.tool()
def semantic_search(query: str, top_k: int = 5, publisher: str | None = None, hybrid: bool = False) -> dict:
    """Find passages that answer a natural-language question, ranked by meaning.

    Use for clinical questions such as "first-line treatment for HER2-positive metastatic breast cancer"
    or "when to refer suspected lung cancer". Returns excerpts with a ready-made citation
    (title, publisher, section, page range) and the source URL.

    Args:
        query: The question or topic in plain English.
        top_k: Number of passages to return (1-20, default 5).
        publisher: Optional filter: "NICE" (UK guidelines) or "National Cancer Institute" (US PDQ summaries).
        hybrid: If true, combine meaning-based and keyword matching (useful when the query contains
                specific drug names or terms that must also appear).
    """
    if not query or not query.strip():
        raise ValueError("query must not be empty")
    top_k = max(1, min(int(top_k), MAX_RESULTS))
    kwargs = dict(index_name=INDEX, columns=COLUMNS, query_text=query.strip(), num_results=top_k)
    if _check_publisher(publisher):
        kwargs["filters_json"] = json.dumps({"publisher": publisher})
    if hybrid:
        kwargs["query_type"] = "HYBRID"
    resp = w.vector_search_indexes.query_index(**kwargs)
    names = [c.name for c in resp.manifest.columns]
    rows = [dict(zip(names, r)) for r in (resp.result.data_array or [])] if resp.result else []
    results = [_result(r, score=r.get("score")) for r in rows]
    return {"query": query, "mode": "hybrid" if hybrid else "semantic", "count": len(results), "results": results}


@mcp.tool()
def keyword_search(phrase: str, exact: bool = True, top_k: int = 10, publisher: str | None = None) -> dict:
    """Find passages containing specific words, such as drug names, gene names, stage codes or guideline numbers.

    Use when the exact wording matters: "trastuzumab deruxtecan", "EGFR", "T2N0", "NG12", "1.1.1".
    Matching is case-insensitive.

    Args:
        phrase: The word or phrase to find.
        exact: If true (default), match the phrase exactly as written. If false, match passages that
               contain all of the words in any order.
        top_k: Number of passages to return (1-20, default 10).
        publisher: Optional filter: "NICE" or "National Cancer Institute".
    """
    phrase = (phrase or "").strip()
    if len(phrase) < 2:
        raise ValueError("phrase must be at least 2 characters")
    top_k = max(1, min(int(top_k), MAX_RESULTS))
    params, where = {}, []
    if exact:
        params["p0"] = f"%{phrase}%"
        where.append("chunk_text ILIKE :p0")
    else:
        for i, word in enumerate(phrase.split()[:8]):
            params[f"p{i}"] = f"%{word}%"
            where.append(f"chunk_text ILIKE :p{i}")
    if _check_publisher(publisher):
        params["pub"] = publisher
        where.append("publisher = :pub")
    sql = (f"SELECT {', '.join(COLUMNS)} FROM {CHUNKS} WHERE {' AND '.join(where)} "
           f"ORDER BY title, page_start LIMIT {top_k}")  # top_k is a validated int, not user text
    rows = _sql(sql, params)
    focus = phrase if exact else phrase.split()[0]
    results = [_result(r, focus=focus) for r in rows]
    return {"phrase": phrase, "mode": "exact" if exact else "all_words", "count": len(results), "results": results}


@mcp.tool()
def list_documents() -> dict:
    """List every indexed document with its publisher, source URL and size.

    Use to answer "what sources do you have?" or to check whether a topic is covered before searching.
    """
    rows = _sql(
        f"SELECT title, publisher, source_url, count(*) AS chunks, max(page_end) AS pages "
        f"FROM {CHUNKS} GROUP BY title, publisher, source_url ORDER BY publisher, title", {})
    docs = [{"title": r["title"], "publisher": r["publisher"], "source_url": r["source_url"],
             "pages": int(r["pages"]), "chunks": int(r["chunks"])} for r in rows]
    return {"count": len(docs), "documents": docs}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")  # serves MCP at /mcp
