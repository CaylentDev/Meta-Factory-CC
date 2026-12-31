select claim_id
from {{ ref('claim_rows') }} as delivered
where reason = ''
    and not exists (select 1 from {{ ref('claims_enriched') }} as published where published.claim_id = delivered.claim_id)
