"""Bronze ingestion: original PDFs in the raw_docs volume -> doc_intel.bronze.documents.

One row per unique file content (doc_id = sha256 of the bytes). Re-runs never duplicate:
rows are MERGEd on doc_id. Problem files are recorded with status='error' instead of failing the job.
"""

import argparse

from delta.tables import DeltaTable
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

parser = argparse.ArgumentParser()
parser.add_argument("--catalog", default="doc_intel")
args = parser.parse_args()

spark = SparkSession.builder.getOrCreate()

CATALOG = args.catalog
VOLUME = f"/Volumes/{CATALOG}/bronze/raw_docs"
TABLE = f"{CATALOG}.bronze.documents"

spark.sql(f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  doc_id         STRING    COMMENT 'sha256 of file content',
  file_path      STRING,
  file_name      STRING,
  size_bytes     BIGINT,
  modified_at    TIMESTAMP,
  content        BINARY    COMMENT 'original PDF bytes',
  source_url     STRING,
  publisher      STRING,
  title          STRING,
  licence        STRING,
  ingested_at    TIMESTAMP,
  status         STRING    COMMENT 'ingested | missing_source_metadata | error',
  error_message  STRING
) COMMENT 'Bronze: original source documents and ingestion metadata'
TBLPROPERTIES (delta.enableChangeDataFeed = true)
""")

# ---- 1. Read every PDF in the volume ----
files = (
    spark.read.format("binaryFile")
    .option("pathGlobFilter", "*.pdf")
    .option("recursiveFileLookup", "true")
    .load(VOLUME)
    .select(
        F.col("path").alias("file_path"),
        F.element_at(F.split("path", "/"), -1).alias("file_name"),
        F.col("length").alias("size_bytes"),
        F.col("modificationTime").alias("modified_at"),
        F.col("content"),
    )
    .withColumn("doc_id", F.sha2("content", 256))
)

# ---- 2. Attach source metadata from sources.csv (if present) ----
try:
    sources = (
        spark.read.option("header", True).csv(f"{VOLUME}/sources.csv")
        .select("file_name", "source_url", "publisher", "title", "licence")
        .dropDuplicates(["file_name"])
    )
except Exception as e:  # missing CSV is not fatal; rows are flagged instead
    print(f"sources.csv not readable ({e}); continuing without source metadata")
    sources = spark.createDataFrame(
        [], "file_name STRING, source_url STRING, publisher STRING, title STRING, licence STRING"
    )

docs = files.join(sources, on="file_name", how="left")

# ---- 3. Validate and set status ----
is_pdf = F.substring(F.col("content"), 1, 4) == F.lit("%PDF").cast("binary")
docs = (
    docs.withColumn(
        "error_message",
        F.when(F.col("size_bytes") == 0, F.lit("empty file"))
        .when(~is_pdf, F.lit("not a valid PDF (missing %PDF header)")),
    )
    .withColumn(
        "status",
        F.when(F.col("error_message").isNotNull(), F.lit("error"))
        .when(F.col("source_url").isNull(), F.lit("missing_source_metadata"))
        .otherwise(F.lit("ingested")),
    )
    .withColumn("ingested_at", F.current_timestamp())
    .dropDuplicates(["doc_id"])
)

# ---- 4. MERGE: insert new documents, refresh metadata on existing ones ----
target = DeltaTable.forName(spark, TABLE)
(
    target.alias("t")
    .merge(docs.alias("s"), "t.doc_id = s.doc_id")
    .whenMatchedUpdate(set={
        "file_path": "s.file_path",
        "file_name": "s.file_name",
        "source_url": "s.source_url",
        "publisher": "s.publisher",
        "title": "s.title",
        "licence": "s.licence",
        "status": "s.status",
        "error_message": "s.error_message",
    })
    .whenNotMatchedInsertAll()
    .execute()
)

summary = spark.table(TABLE).groupBy("status").count().collect()
print("Bronze summary:", {r["status"]: r["count"] for r in summary})
