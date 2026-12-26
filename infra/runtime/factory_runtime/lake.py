"""Connect to the tables a pipeline reads and writes.

FACTORY_TARGET picks one of two places, and both call the database ``lake``, so the same SQL runs in either:

    local    a DuckDB file at FACTORY_DB, for the locked tests
    staging  Iceberg tables behind the REST catalog, for a deployed pipeline
"""
import hashlib
import hmac
import os

import duckdb

def target() -> str:
    value = os.environ.get("FACTORY_TARGET", "local")
    if value not in ("local", "staging"):
        raise ValueError(f"unknown FACTORY_TARGET {value!r}")
    return value


def register(connection):
    """Add ``keyed_hash(text)``: HMAC-SHA256 with FACTORY_HASH_KEY. The key never appears in SQL, so no query log can hold it."""
    key = os.environ["FACTORY_HASH_KEY"].encode()
    if len(key) < 16:
        raise ValueError("FACTORY_HASH_KEY is too short")
    connection.create_function("keyed_hash", lambda text: hmac.new(key, text.encode(), hashlib.sha256).hexdigest(), ["VARCHAR"], "VARCHAR")


def connect() -> duckdb.DuckDBPyConnection:
    """A connection with ``lake`` attached."""
    con = duckdb.connect()
    if target() == "local":
        con.execute(f"attach '{_quoted(os.environ['FACTORY_DB'])}' as lake")
        return con
    con.execute("load httpfs; load iceberg")
    con.execute(f"""create secret lake (type s3, key_id '{_quoted(os.environ['S3_KEY_ID'])}', secret '{_quoted(os.environ['S3_KEY_SECRET'])}',
                    endpoint '{_quoted(os.environ['S3_HOST'])}', url_style 'path', use_ssl false, region 'us-east-1')""")
    con.execute(f"""attach '{_quoted(os.environ['LAKE_WAREHOUSE'])}' as lake (type iceberg, endpoint '{_quoted(os.environ['LAKE_CATALOG'])}',
                    authorization_type 'none', access_delegation_mode 'none')""")
    return con


def _quoted(value: str) -> str:
    return value.replace("'", "''")


def rows(sql: str) -> list[dict]:
    con = connect()
    try:
        found = con.execute(sql)
        names = [c[0] for c in found.description]
        return [dict(zip(names, r)) for r in found.fetchall()]
    finally:
        con.close()
