{#
    Every raw claim row with the rules it breaks. Ephemeral, so no table or view holds raw identifiers.
    reason is empty for a valid row. It is fixed text and never holds a value from the row.
#}
{%- set raw_columns = ['claim_id', 'member_id', 'member_name', 'ssn', 'date_of_birth', 'provider_id', 'diagnosis_code',
                       'service_date', 'submitted_date', 'billed_amount'] %}

with checked as (
    select
        claims.*,
        codes.category as diagnosis_category,
        coalesce(claims.service_date, claims.submitted_date) as partition_day,
        concat_ws('; ',
            case when coalesce(trim(claims.claim_id), '') = '' then 'claim_id is missing' end,
            case when claims.service_date is null then 'service_date is missing' end,
            case when claims.billed_amount is null or claims.billed_amount <= 0 then 'billed_amount is missing or not above zero' end,
            case when claims.submitted_date < claims.service_date then 'submitted_date is before service_date' end,
            case when codes.diagnosis_code is null then 'diagnosis_code is not in the reference table' end
        ) as reason
    from {{ source('raw', 'claims') }} as claims
    left join {{ source('raw', 'diagnosis_codes') }} as codes
        on claims.diagnosis_code = codes.diagnosis_code
)

select
    *,
    -- A keyed hash of the whole raw row. Each value is length-prefixed and a null is "-", so no two rows give the same text.
    case when reason <> '' then keyed_hash(concat(
        {%- for column in raw_columns %}
        coalesce(length(cast({{ column }} as varchar)) || ':' || cast({{ column }} as varchar), '-'){{ ',' if not loop.last }}
        {%- endfor %}
    )) end as row_key
from checked
