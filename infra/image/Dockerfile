# The only image recipe in the factory. A Builder supplies the pipeline folder and nothing else, so it cannot add a package,
# a download or a build step. gates/staging.py builds from an export of the verified commit.

FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS lakekeeper
ADD --checksum=sha256:86fb47407709dcd8950b44061836a2ed1fd21880fbfcfaf51dd493820cd46783 https://github.com/lakekeeper/lakekeeper/releases/download/v0.15.3/lakekeeper-x86_64-unknown-linux-gnu.tar.gz /tmp/lk.tgz
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && tar xzf /tmp/lk.tgz -C /usr/local/bin && rm /tmp/lk.tgz
USER 65534
ENTRYPOINT ["lakekeeper"]

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DBT_SEND_ANONYMOUS_USAGE_STATS=false HOME=/app DAGSTER_HOME=/app/dagster \
    PYTHONPATH=/app:/app/runtime FACTORY_PIPELINES=/app/pipelines FACTORY_TARGET=staging
WORKDIR /app
COPY infra/image/requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
# DuckDB otherwise downloads these at run time, which the staging network policy blocks.
ADD https://extensions.duckdb.org/v2.0.1/linux_amd64/avro.duckdb_extension.gz /tmp/ext/
ADD https://extensions.duckdb.org/v2.0.1/linux_amd64/httpfs.duckdb_extension.gz /tmp/ext/
ADD https://extensions.duckdb.org/v2.0.1/linux_amd64/iceberg.duckdb_extension.gz /tmp/ext/
COPY infra/image/extensions.py ./
RUN python extensions.py /tmp/ext && rm -r /tmp/ext extensions.py
COPY infra/image/dagster.yaml dagster/
COPY infra/runtime runtime

# What is deployed.
FROM runtime AS pipeline
ARG REVISION
ARG PIPELINE
LABEL org.opencontainers.image.revision=$REVISION org.opencontainers.image.source=https://github.com/CaylentDev/Meta-Factory-CC
ENV FACTORY_REVISION=$REVISION
COPY pipelines/$PIPELINE pipelines/$PIPELINE
USER 65534

# The same, plus the tests' data and measurements. Runs the acceptance checks and is never deployed.
FROM pipeline AS acceptance
ARG PIPELINE
COPY fixtures fixtures
COPY evals/$PIPELINE evals/$PIPELINE
COPY infra/staging/accept.py ./
