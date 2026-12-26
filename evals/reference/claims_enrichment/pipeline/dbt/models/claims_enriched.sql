{{ config(materialized='incremental', incremental_strategy='merge', unique_key='claim_id', database='lake', schema='marts', partitioned_by=['day(service_date)']) }}
-- The latest version is chosen across all days before the partition is picked, so rerunning an old day cannot undo a correction.
with latest as (
    select * from {{ ref('claims_checked') }}
    where reason is null
    qualify row_number() over (partition by claim_id order by submitted_date desc, billed_amount desc) = 1
)
select
    c.claim_id,
    keyed_hash(c.member_id) as member_key,
    c.provider_id,
    p.specialty as provider_specialty,
    p.state as provider_state,
    c.diagnosis_code,
    c.diagnosis_category,
    c.service_date,
    c.submitted_date,
    c.billed_amount,
    date_diff('day', c.service_date, c.submitted_date)::integer as claim_age_days,
    c.billed_amount >= 10000 as is_high_cost
from latest c
left join {{ source('raw', 'providers') }} p on p.provider_id = c.provider_id
where c.service_date = date '{{ var("partition_date") }}'
