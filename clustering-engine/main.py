from fastapi import FastAPI
import polars as pl
from core import run_similarity_clustering, classify_clusters, FEATURE_COLUMNS
from dataobjects import SessionData
import torch
import os
from pathlib import Path
import time

engine = FastAPI()

COLD_START_MIN_REQUESTS = 10
DATA_FILE = Path("data.parquet")
# Keep Redis optional until nginx/policy enforcement is wired in.
# The clustering API still returns labels even when this is false.
WRITE_CAPABILITIES_TO_REDIS = os.getenv("WRITE_CAPABILITIES_TO_REDIS", "false").lower() in {"1", "true", "yes"}
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379")
EXPECTED_COLUMNS = ["session_id", *FEATURE_COLUMNS]
EXPECTED_SCHEMA = {
    "session_id": pl.String,
    **{col: pl.Float32 for col in FEATURE_COLUMNS},
}


def empty_dataset() -> pl.DataFrame:
    return pl.DataFrame(schema=EXPECTED_SCHEMA)


def has_expected_schema(data: pl.DataFrame) -> bool:
    return data.columns == EXPECTED_COLUMNS and all(
        data.schema.get(column) == dtype for column, dtype in EXPECTED_SCHEMA.items()
    )


def normalize_dataset(data: pl.DataFrame) -> tuple[pl.DataFrame, bool]:
    if has_expected_schema(data):
        return data, False

    # Old/stale parquet files from previous schema versions may only have
    # unnamed numeric columns ("0", "1", ...). Reset to a clean dataset.
    if "session_id" not in data.columns:
        return empty_dataset(), True

    normalized = data.select(
        [pl.col("session_id").cast(pl.String).alias("session_id")]
        + [
            (pl.col(col) if col in data.columns else pl.lit(0.0))
            .cast(pl.Float32)
            .alias(col)
            for col in FEATURE_COLUMNS
        ]
    )
    return normalized, True


def load_session_data() -> pl.DataFrame:
    if not DATA_FILE.exists():
        return empty_dataset()

    data = pl.read_parquet(DATA_FILE)
    normalized, changed = normalize_dataset(data)
    if changed:
        # Keep a backup for debugging and immediately replace with clean schema.
        backup = DATA_FILE.with_name(f"data.invalid.{int(time.time())}.parquet")
        DATA_FILE.replace(backup)
        normalized.write_parquet(DATA_FILE)
    return normalized


def session_to_dataframe(session: SessionData) -> pl.DataFrame:
    row = {
        "session_id": session.session_id,
        **dict(zip(FEATURE_COLUMNS, session.to_feature_vector().tolist())),
    }
    normalized, _ = normalize_dataset(pl.DataFrame([row]))
    return normalized


def write_capabilities_to_redis(session_and_label: dict[str, str]) -> tuple[bool, str | None]:
    if not WRITE_CAPABILITIES_TO_REDIS or not session_and_label:
        return False, None

    try:
        import redis

        client = redis.Redis.from_url(REDIS_URL)
        for session_id, capability in session_and_label.items():
            client.set(name=session_id, value=capability)
        return True, None
    except Exception as exc:
        return False, str(exc)


def cluster_sessions() -> dict:
    # This is the main "clustering phase" entry point.
    # It reads stored vectors, runs DBSCAN, and returns labels to the caller.
    data = load_session_data()
    if data.height == 0:
        return {
            "session_count": 0,
            "redis_written": False,
            "redis_error": None,
            "sessions": {},
        }

    X = torch.tensor(data.select(FEATURE_COLUMNS).to_numpy(), dtype=torch.float32)

    raw_labels = run_similarity_clustering(X=X)
    classifications = classify_clusters(X.numpy(), raw_labels)

    session_and_label = {
        session_id: classifications.get(label, "suspicious")
        for session_id, label in zip(data["session_id"].to_list(), raw_labels.tolist())
    }

    redis_written, redis_error = write_capabilities_to_redis(session_and_label)
    return {
        "session_count": data.height,
        "redis_written": redis_written,
        "redis_error": redis_error,
        "sessions": session_and_label,
    }


@engine.get("/health")
async def get_health():
    return {"message": "Clustering Engine is Healthy."}


@engine.post("/update-sessions")
async def update_session(session: SessionData):
    # server.py calls this frequently with the latest summary for each session.
    # Existing session rows are replaced so the parquet file stores current state.
    data = load_session_data()

    new_row = session_to_dataframe(session)

    existing = data.filter(pl.col("session_id") == session.session_id)
    if len(existing) == 0:
        data = pl.concat([data, new_row])
    else:
        data = data.filter(pl.col("session_id") != session.session_id)
        data = pl.concat([data, new_row])

    data.write_parquet(DATA_FILE)

    is_cold_start = session.total_requests < COLD_START_MIN_REQUESTS

    return {
        "session_id": session.session_id,
        "updated": len(existing) > 0,
        "is_mature": not is_cold_start,
    }


@engine.post("/token-assignment")
async def assign_tokens():
    # Kept for compatibility with the original design.
    # For now it returns labels; Redis writes are optional.
    return cluster_sessions()


@engine.post("/cluster-sessions")
async def cluster_session_data():
    # Same behavior as /token-assignment, but named for what it currently does.
    return cluster_sessions()


def main():
    print("Hello from clustering-engine!")


if __name__ == "__main__":
    main()
