"""Silver: Bronze PDFs -> structured, cleaned text with page references.

Uses Databricks' ai_parse_document (layout-aware parsing, OCR for scanned pages).
Writes three tables in <catalog>.silver:
  documents          one row per document: title, source, page/element counts, status
  document_elements  one row per content block: element type, page number, cleaned text
  document_pages     one row per page: all body text on that page, in reading order
  processing_errors  anything that failed, per document and stage

Incremental: only Bronze documents not yet parsed successfully are processed, so re-runs are cheap.
Re-processing a document replaces its rows (no duplicates).
"""

import argparse

from pyspark.sql import SparkSession

parser = argparse.ArgumentParser()
parser.add_argument("--catalog", default="doc_intel")
parser.add_argument("--max-docs", type=int, default=0, help="0 = all pending documents; >0 = test on a few")
parser.add_argument("--reprocess", default="false", help="true = re-parse every document")
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()
C = args.catalog

# ---------- Tables ----------
spark.sql(f"""
CREATE TABLE IF NOT EXISTS {C}.silver.documents (
  doc_id STRING, file_name STRING, title STRING, publisher STRING, source_url STRING, licence STRING,
  page_count INT, element_count INT, char_count BIGINT, status STRING, error_message STRING,
  processed_at TIMESTAMP
) COMMENT 'Silver: one row per parsed document' TBLPROPERTIES (delta.enableChangeDataFeed = true)""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {C}.silver.document_elements (
  doc_id STRING, element_id INT, page_number INT, element_type STRING, content STRING, processed_at TIMESTAMP
) COMMENT 'Silver: parsed content blocks with page numbers (1-based)' TBLPROPERTIES (delta.enableChangeDataFeed = true)""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {C}.silver.document_pages (
  doc_id STRING, page_number INT, text STRING, char_count INT, processed_at TIMESTAMP
) COMMENT 'Silver: body text per page, reading order' TBLPROPERTIES (delta.enableChangeDataFeed = true)""")

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {C}.silver.processing_errors (
  doc_id STRING, file_name STRING, stage STRING, page_number INT, error_message STRING, occurred_at TIMESTAMP
) COMMENT 'Silver: parse failures and page-level warnings'""")

# ---------- Which documents to process ----------
pending_filter = "" if args.reprocess.lower() == "true" else f"""
  AND b.doc_id NOT IN (SELECT doc_id FROM {C}.silver.documents WHERE status = 'parsed')"""
limit = f"LIMIT {args.max_docs}" if args.max_docs > 0 else ""

# Fix the batch as a list of IDs up front, so later steps see the same set even after Silver is updated.
ids = [r.doc_id for r in spark.sql(f"""
SELECT b.doc_id FROM {C}.bronze.documents b
WHERE b.status IN ('ingested', 'missing_source_metadata') {pending_filter}
ORDER BY b.file_name
{limit}""").collect()]

print(f"Documents to parse: {len(ids)}")


def process_batch(ids):

    id_list = ", ".join(f"'{i}'" for i in ids)  # sha256 hex strings: safe to inline
    spark.sql(f"""
    CREATE OR REPLACE TEMP VIEW pending AS
    SELECT doc_id, file_name, title, publisher, source_url, licence, content
    FROM {C}.bronze.documents WHERE doc_id IN ({id_list})""")

    # ---------- Parse (one AI call per document) ----------
    # Serverless can't cache DataFrames, so the parse result is written once to a staging Delta table
    # and every later step reads from that table: the (paid) parse runs exactly once per document.
    spark.sql(f"""
    CREATE OR REPLACE TABLE {C}.silver._parse_staging
    COMMENT 'Scratch: raw ai_parse_document output for the latest Silver batch'
    AS SELECT doc_id, file_name, title, publisher, source_url, licence,
              ai_parse_document(content, map('version', '2.0')) AS p
       FROM pending""")
    spark.sql(f"CREATE OR REPLACE TEMP VIEW parsed AS SELECT * FROM {C}.silver._parse_staging")

    # ---------- Elements: one row per content block, cleaned ----------
    spark.sql("""
    CREATE OR REPLACE TEMP VIEW elements AS
    SELECT doc_id,
           CAST(e.value:id AS INT)                   AS element_id,
           CAST(e.value:bbox[0]:page_id AS INT) + 1  AS page_number,
           CAST(e.value:type AS STRING)              AS element_type,
           trim(regexp_replace(                       -- collapse runs of spaces/tabs
                  regexp_replace(CAST(e.value:content AS STRING), '(\\\\w)-\\\\n(\\\\w)', '$1$2'),  -- re-join hyphenated words
                '[ \\\\t]+', ' '))                    AS content
    FROM parsed, LATERAL variant_explode(p:document:elements) AS e
    WHERE CAST(e.value:content AS STRING) IS NOT NULL
    """)

    body_types = "('page_header', 'page_footer', 'page_number')"  # layout furniture, not content

    # ---------- Write: replace rows for these documents only ----------
    spark.sql(f"DELETE FROM {C}.silver.document_elements WHERE doc_id IN (SELECT doc_id FROM pending)")
    spark.sql(f"DELETE FROM {C}.silver.document_pages    WHERE doc_id IN (SELECT doc_id FROM pending)")

    spark.sql(f"""
    INSERT INTO {C}.silver.document_elements
    SELECT doc_id, element_id, page_number, element_type, content, current_timestamp()
    FROM elements WHERE length(content) > 0""")

    spark.sql(f"""
    INSERT INTO {C}.silver.document_pages
    SELECT doc_id, page_number,
           array_join(transform(array_sort(collect_list(named_struct('id', element_id, 'c', content))), x -> x.c), '\\n\\n') AS text,
           CAST(sum(length(content)) AS INT),
           current_timestamp()
    FROM elements
    WHERE element_type NOT IN {body_types} AND length(content) > 0
    GROUP BY doc_id, page_number""")

    # ---------- Errors reported by the parser (per page) ----------
    spark.sql(f"""
    INSERT INTO {C}.silver.processing_errors
    SELECT doc_id, file_name, 'parse', CAST(err.value:page_id AS INT) + 1,
           CAST(err.value:error_message AS STRING), current_timestamp()
    FROM parsed, LATERAL variant_explode(p:error_status) AS err""")

    # ---------- Document summary + status ----------
    spark.sql(f"""
    CREATE OR REPLACE TEMP VIEW doc_summary AS
    SELECT pa.doc_id, pa.file_name, pa.title, pa.publisher, pa.source_url, pa.licence,
           CAST(coalesce(array_size(CAST(pa.p:document:pages AS ARRAY<VARIANT>)), 0) AS INT) AS page_count,
           CAST(coalesce(ec.n, 0) AS INT) AS element_count,
           coalesce(ec.chars, 0) AS char_count
    FROM parsed pa
    LEFT JOIN (SELECT doc_id, count(*) AS n, sum(length(content)) AS chars FROM elements GROUP BY doc_id) ec
      ON pa.doc_id = ec.doc_id""")

    spark.sql(f"""
    INSERT INTO {C}.silver.processing_errors
    SELECT doc_id, file_name, 'parse', NULL, 'no text extracted', current_timestamp()
    FROM doc_summary WHERE element_count = 0""")

    spark.sql(f"""
    MERGE INTO {C}.silver.documents t
    USING (
      SELECT *, CASE WHEN element_count > 0 THEN 'parsed' ELSE 'error' END AS status,
                CASE WHEN element_count > 0 THEN NULL ELSE 'no text extracted' END AS error_message
      FROM doc_summary) s
    ON t.doc_id = s.doc_id
    WHEN MATCHED THEN UPDATE SET
      file_name = s.file_name, title = s.title, publisher = s.publisher, source_url = s.source_url, licence = s.licence,
      page_count = s.page_count, element_count = s.element_count, char_count = s.char_count,
      status = s.status, error_message = s.error_message, processed_at = current_timestamp()
    WHEN NOT MATCHED THEN INSERT
      (doc_id, file_name, title, publisher, source_url, licence, page_count, element_count, char_count,
       status, error_message, processed_at)
      VALUES (s.doc_id, s.file_name, s.title, s.publisher, s.source_url, s.licence, s.page_count, s.element_count,
              s.char_count, s.status, s.error_message, current_timestamp())""")

    for r in spark.sql(f"""
        SELECT status, count(*) AS docs, sum(page_count) AS pages, sum(element_count) AS elements
        FROM {C}.silver.documents GROUP BY status""").collect():
        print(f"Silver {r['status']}: {r['docs']} docs, {r['pages']} pages, {r['elements']} elements")


# Databricks treats sys.exit() as a task failure, so "nothing to do" simply skips the work.
if ids:
    process_batch(ids)
else:
    print("Nothing to do: every Bronze document is already parsed.")
