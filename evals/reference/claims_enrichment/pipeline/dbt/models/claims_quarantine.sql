{{ config(materialized='incremental', incremental_strategy='merge', unique_key='row_key', database='lake', schema='marts', partitioned_by=['day(service_date)']) }}
select distinct
    keyed_hash(concat_ws('|', coalesce(claim_id, ''), coalesce(member_id, ''), coalesce(provider_id, ''), coalesce(diagnosis_code, ''),
                         coalesce(service_date::varchar, ''), coalesce(submitted_date::varchar, ''), coalesce(billed_amount::varchar, ''))) as row_key,
    claim_id,
    partition_day as service_date,
    reason
from {{ ref('claims_checked') }}
where reason is not null and partition_day = date '{{ var("partition_date") }}'
