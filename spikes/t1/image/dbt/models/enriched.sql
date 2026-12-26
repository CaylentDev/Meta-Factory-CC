{{ config(materialized='incremental', incremental_strategy='merge', unique_key='claim_id', database='lake', schema='marts', partitioned_by=['day(service_date)']) }}
select i as claim_id, (date '2026-01-01' + (i % 5)::int)::date as service_date, ({{ var('v', 1) }} * i)::bigint as amount
from range(1000) t(i)
