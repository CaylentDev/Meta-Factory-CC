# T1 spike: does the whole stack fit on one runner?

Starts a kind cluster with Postgres, SeaweedFS, Lakekeeper and Dagster, writes an Iceberg table with dbt three times,
rolls it back, tests the network policy, and records time and peak memory. Throwaway: T8 replaces it.

Run by `.github/workflows/t1-spike.yml`, or `./run.sh` on a Linux host with Docker, kind and kubectl. The passwords in
these files belong to a cluster that lives for a few minutes and holds only generated numbers.

Every pod sets `enableServiceLinks: false`. Kubernetes otherwise gives pods variables such as `S3_PORT=tcp://...` for each
service, and SeaweedFS reads that one as its own `s3.port` setting and exits. T8's manifests need the same line.
