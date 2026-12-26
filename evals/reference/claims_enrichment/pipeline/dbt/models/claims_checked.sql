{{ config(materialized='ephemeral') }}
-- Every raw row with its partition day and, if it is invalid, the first reason that applies.
select
    c.*,
    coalesce(c.service_date, c.submitted_date) as partition_day,
    case
        when c.claim_id is null then 'missing_claim_id'
        when c.service_date is null then 'missing_service_date'
        when c.billed_amount is null then 'missing_amount'
        when c.billed_amount <= 0 then 'non_positive_amount'
        when c.submitted_date < c.service_date then 'submitted_before_service'
        when d.diagnosis_code is null then 'unknown_diagnosis'
    end as reason,
    d.category as diagnosis_category
from {{ source('raw', 'claims') }} c
left join {{ source('raw', 'diagnosis_codes') }} d on d.diagnosis_code = c.diagnosis_code
