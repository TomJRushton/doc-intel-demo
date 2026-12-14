"""Gold: Silver elements -> retrieval-ready chunks with page traceability.

Reads <catalog>.silver.document_elements in reading order and builds chunks of ~350 words
(about 450-500 tokens) with ~50 words of overlap. Each chunk keeps:
  doc_id, title, publisher, source_url, licence   -> where it came from
  page_start, page_end                            -> which pages it covers (for citations)
  section_heading                                 -> the nearest heading above it
  chunk_text                                      -> the passage shown to users / Claude
  embed_text                                      -> title + section + passage, used for embeddings

Search-quality choices:
  - "References" / "Bibliography" sections are skipped (citation lists, not guidance).
  - Tables arrive as HTML from the parser; they are flattened to "cell | cell" rows.
  - Page headers, footers, page numbers and footnotes are left out.
  - A new chunk starts at each section heading once the current chunk has some substance.

Incremental: only documents parsed (or re-parsed) since their chunks were last built are processed.
Rebuilding a document replaces its chunks; chunk_id = <doc_id prefix>-<index> is stable.
"""

import argparse
import html
import re
from datetime import datetime, timezone

from pyspark.sql import SparkSession

parser = argparse.ArgumentParser()
parser.add_argument("--catalog", default="doc_intel")
parser.add_argument("--reprocess", default="false")
parser.add_argument("--target-words", type=int, default=350)
parser.add_argument("--overlap-words", type=int, default=50)
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()
C = args.catalog
TARGET, OVERLAP = args.target_words, args.overlap_words

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {C}.gold.chunks (
  chunk_id STRING NOT NULL, doc_id STRING, chunk_index INT,
  title STRING, publisher STRING, source_url STRING, licence STRING, file_name STRING,
  section_heading STRING, page_start INT, page_end INT,
  chunk_text STRING, embed_text STRING, word_count INT, updated_at TIMESTAMP
) COMMENT 'Gold: retrieval chunks with source and page references'
TBLPROPERTIES (delta.enableChangeDataFeed = true)""")

# ---------- Which documents need (re)chunking ----------
if args.reprocess.lower() == "true":
    todo_sql = f"SELECT doc_id FROM {C}.silver.documents WHERE status = 'parsed'"
else:
    todo_sql = f"""
    SELECT s.doc_id FROM {C}.silver.documents s
    LEFT JOIN (SELECT doc_id, max(updated_at) AS built FROM {C}.gold.chunks GROUP BY doc_id) g
      ON s.doc_id = g.doc_id
    WHERE s.status = 'parsed' AND (g.built IS NULL OR s.processed_at > g.built)"""
todo = [r.doc_id for r in spark.sql(todo_sql).collect()]
print(f"Documents to chunk: {len(todo)}")

SKIP_TYPES = {"page_header", "page_footer", "page_number", "footnote"}
HEADING_TYPES = {"section_header", "title"}
REFERENCE_HEADINGS = re.compile(r"^\s*(references|bibliography|references and further reading)\s*$", re.I)


def table_to_text(s: str) -> str:
    """Flatten parser HTML tables to readable rows: 'a | b | c'."""
    if "<t" not in s:
        return s
    s = re.sub(r"</t[hd]>\s*", " | ", s, flags=re.I)
    s = re.sub(r"</tr>\s*", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    lines = [re.sub(r"\s*\|\s*$", "", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def build_chunks(meta: dict, elements: list) -> list:
    chunks, buf, pages = [], [], []
    heading, in_refs = None, False
    only_overlap = False  # True while buf holds just the tail carried from the previous chunk

    def words(parts):
        return sum(len(p.split()) for p in parts)

    def flush():
        nonlocal buf, pages, only_overlap
        if not buf or words(buf) < 15:  # drop fragments
            buf, pages = [], []
            return
        text = "\n\n".join(buf).strip()
        i = len(chunks)
        embed = f"{meta['title'] or meta['file_name']}\nSection: {heading or 'General'}\n\n{text}"
        chunks.append(dict(
            chunk_id=f"{meta['doc_id'][:16]}-{i:04d}", doc_id=meta["doc_id"], chunk_index=i,
            title=meta["title"], publisher=meta["publisher"], source_url=meta["source_url"],
            licence=meta["licence"], file_name=meta["file_name"], section_heading=heading,
            page_start=min(pages), page_end=max(pages), chunk_text=text, embed_text=embed,
            word_count=len(text.split()),
        ))
        # carry an overlap tail into the next chunk for context continuity
        tail = " ".join(text.split()[-OVERLAP:]) if OVERLAP else ""
        buf, pages = ([tail], [max(pages)]) if tail else ([], [])
        only_overlap = bool(tail)

    for el in elements:
        etype, content, page = el["element_type"], (el["content"] or "").strip(), el["page_number"]
        if not content or etype in SKIP_TYPES:
            continue
        if etype in HEADING_TYPES:
            if REFERENCE_HEADINGS.match(content):
                flush(); in_refs = True; heading = content
                continue
            in_refs = False
            if only_overlap:
                buf, pages, only_overlap = [], [], False  # no overlap across a new section
            elif words(buf) >= TARGET * 0.4:
                flush()
                buf, pages, only_overlap = [], [], False
            heading = content
            continue
        if in_refs:
            continue
        if etype == "table":
            content = table_to_text(content)
        else:
            content = html.unescape(re.sub(r"</?(u|b|i|em|strong|sup|sub|span)[^>]*>", "", content, flags=re.I))
        buf.append(content)
        pages.append(page)
        only_overlap = False
        if words(buf) >= TARGET:
            flush()
    flush()
    return chunks


if todo:
    id_list = ", ".join(f"'{i}'" for i in todo)
    metas = {r.doc_id: r.asDict() for r in spark.sql(f"""
        SELECT doc_id, title, publisher, source_url, licence, file_name
        FROM {C}.silver.documents WHERE doc_id IN ({id_list})""").collect()}
    rows = spark.sql(f"""
        SELECT doc_id, element_id, page_number, element_type, content
        FROM {C}.silver.document_elements WHERE doc_id IN ({id_list})
        ORDER BY doc_id, element_id""").collect()

    by_doc = {}
    for r in rows:
        by_doc.setdefault(r.doc_id, []).append(r.asDict())

    now = datetime.now(timezone.utc)
    all_chunks = []
    for doc_id in todo:
        cs = build_chunks(metas[doc_id], by_doc.get(doc_id, []))
        for c in cs:
            c["updated_at"] = now
        all_chunks.extend(cs)
        print(f"  {metas[doc_id]['file_name']}: {len(cs)} chunks")

    spark.sql(f"DELETE FROM {C}.gold.chunks WHERE doc_id IN ({id_list})")
    if all_chunks:
        df = spark.createDataFrame(all_chunks, schema=spark.table(f"{C}.gold.chunks").schema)
        df.write.mode("append").saveAsTable(f"{C}.gold.chunks")
    print(f"Wrote {len(all_chunks)} chunks for {len(todo)} documents")
else:
    print("Nothing to do: every parsed document already has current chunks.")

r = spark.sql(f"SELECT count(*) AS n, count(DISTINCT doc_id) AS d, round(avg(word_count)) AS w FROM {C}.gold.chunks").first()
print(f"Gold total: {r.n} chunks across {r.d} documents, avg {r.w} words")
