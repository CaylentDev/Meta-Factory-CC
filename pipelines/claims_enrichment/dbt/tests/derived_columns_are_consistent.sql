select claim_id
from {{ ref('claims_enriched') }}
where claim_age_days < 0
    or claim_age_days <> date_diff('day', service_date, submitted_date)
    or is_high_cost <> (billed_amount >= 10000.00)
