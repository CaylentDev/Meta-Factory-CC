"""Unpack DuckDB extensions fetched by the Dockerfile, refusing any whose contents are not the pinned ones."""
import gzip
import hashlib
import pathlib
import sys

VERSION = "v2.0.1"
SHA256 = {
    "avro": "a6ba0dc733b78f5a7541fa59ed7b72edb6ae205d93e2f471b2935191e51b9e21",
    "httpfs": "b66f800b84197768a9cc4d65c293d824c94f37f04b3d640c970d2e79aad8f7b0",
    "iceberg": "42d781e40bdb23f9c89e9b7218d2bbe17568449fa1cbdae3bf9d9e0f773ef2b0",
}
folder = pathlib.Path.home() / f".duckdb/extensions/{VERSION}/linux_amd64"
folder.mkdir(parents=True)
for name, want in SHA256.items():
    data = gzip.decompress(pathlib.Path(sys.argv[1], f"{name}.duckdb_extension.gz").read_bytes())
    got = hashlib.sha256(data).hexdigest()
    assert got == want, f"{name}: expected {want}, got {got}"
    (folder / f"{name}.duckdb_extension").write_bytes(data)
