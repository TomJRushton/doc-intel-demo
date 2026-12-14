"""Gold: create (once) and sync the Vector Search index over <catalog>.gold.chunks.

- Endpoint: a Vector Search endpoint (created if missing; first creation takes several minutes).
- Index: Delta Sync index with Databricks-managed embeddings (databricks-gte-large-en, available
  pay-per-token in eu-west-2). Databricks computes embeddings from `embed_text` and keeps the index
  in step with the table via Change Data Feed.
- Every run triggers a sync, so new, changed or deleted chunks reach the index.
Idempotent: safe to run any number of times.
"""

import argparse
import time

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.vectorsearch import (
    DeltaSyncVectorIndexSpecRequest,
    EmbeddingSourceColumn,
    EndpointType,
    PipelineType,
    VectorIndexType,
)

parser = argparse.ArgumentParser()
parser.add_argument("--catalog", default="doc_intel")
parser.add_argument("--endpoint", default="doc-intel-vs")
parser.add_argument("--embedding-model", default="databricks-gte-large-en")
args = parser.parse_args()

w = WorkspaceClient()
SOURCE = f"{args.catalog}.gold.chunks"
INDEX = f"{args.catalog}.gold.chunks_index"
COLUMNS = ["chunk_id", "doc_id", "title", "publisher", "source_url", "file_name",
           "section_heading", "page_start", "page_end", "chunk_text"]


def wait(check, what, timeout_s=1800, every_s=20):
    start = time.time()
    while True:
        done, state = check()
        print(f"  {what}: {state}")
        if done:
            return
        if time.time() - start > timeout_s:
            raise TimeoutError(f"{what} not ready after {timeout_s}s (last state: {state})")
        time.sleep(every_s)


# ---------- Endpoint ----------
existing = {e.name for e in w.vector_search_endpoints.list_endpoints()}
if args.endpoint not in existing:
    print(f"Creating Vector Search endpoint {args.endpoint} (first time only, can take ~10 min)")
    w.vector_search_endpoints.create_endpoint(name=args.endpoint, endpoint_type=EndpointType.STANDARD)


def endpoint_ready():
    e = w.vector_search_endpoints.get_endpoint(args.endpoint)
    state = str(e.endpoint_status.state.value if e.endpoint_status and e.endpoint_status.state else "UNKNOWN")
    if state == "OFFLINE":
        raise RuntimeError(f"Endpoint {args.endpoint} is OFFLINE: {e.endpoint_status.message}")
    return state == "ONLINE", state


wait(endpoint_ready, f"endpoint {args.endpoint}")

# ---------- Index ----------
try:
    w.vector_search_indexes.get_index(INDEX)
    exists = True
except Exception:
    exists = False

if not exists:
    print(f"Creating Delta Sync index {INDEX} on {SOURCE} (embeddings: {args.embedding_model})")
    w.vector_search_indexes.create_index(
        name=INDEX,
        endpoint_name=args.endpoint,
        primary_key="chunk_id",
        index_type=VectorIndexType.DELTA_SYNC,
        delta_sync_index_spec=DeltaSyncVectorIndexSpecRequest(
            source_table=SOURCE,
            pipeline_type=PipelineType.TRIGGERED,
            embedding_source_columns=[
                EmbeddingSourceColumn(name="embed_text", embedding_model_endpoint_name=args.embedding_model)
            ],
            columns_to_sync=COLUMNS,
        ),
    )
else:
    print(f"Index {INDEX} exists: triggering sync")
    for attempt in range(10):
        try:
            w.vector_search_indexes.sync_index(INDEX)
            break
        except Exception as e:  # a previous sync may still be running
            print(f"  sync not accepted yet ({e}); retrying in 30s")
            time.sleep(30)


def index_ready():
    i = w.vector_search_indexes.get_index(INDEX)
    st = i.status
    ready = bool(st and st.ready)
    msg = (st.message or "") if st else ""
    rows = st.indexed_row_count if st else None
    return ready, f"ready={ready} rows={rows} {msg[:80]}"


wait(index_ready, f"index {INDEX}")
print(f"Index {INDEX} is ready")
