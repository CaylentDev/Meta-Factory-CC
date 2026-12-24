FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS lakekeeper
ADD --checksum=sha256:86fb47407709dcd8950b44061836a2ed1fd21880fbfcfaf51dd493820cd46783 https://github.com/lakekeeper/lakekeeper/releases/download/v0.15.3/lakekeeper-x86_64-unknown-linux-gnu.tar.gz /tmp/lk.tgz
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && tar xzf /tmp/lk.tgz -C /usr/local/bin && rm /tmp/lk.tgz
USER 65534
ENTRYPOINT ["lakekeeper"]

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS pipeline
ENV PYTHONUNBUFFERED=1 DBT_SEND_ANONYMOUS_USAGE_STATS=false HOME=/app DAGSTER_HOME=/app/dagster
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
# DuckDB otherwise downloads these at run time, which the staging network policy blocks.
ADD https://extensions.duckdb.org/v2.0.1/linux_amd64/avro.duckdb_extension.gz /tmp/ext/
ADD https://extensions.duckdb.org/v2.0.1/linux_amd64/httpfs.duckdb_extension.gz /tmp/ext/
ADD https://extensions.duckdb.org/v2.0.1/linux_amd64/iceberg.duckdb_extension.gz /tmp/ext/
COPY extensions.py ./
RUN python extensions.py /tmp/ext && rm -r /tmp/ext
COPY . ./
RUN mkdir -p dagster && cp dagster.yaml dagster/ && chown -R 65534:65534 /app
USER 65534
