select row_key
from {{ ref('claim_rows') }} as delivered
where reason <> ''
    and not exists (select 1 from {{ ref('claims_quarantine') }} as held where held.row_key = delivered.row_key)
