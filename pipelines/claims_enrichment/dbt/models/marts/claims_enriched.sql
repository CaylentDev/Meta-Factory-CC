{{ config(unique_key='claim_id', partitioned_by=['day(service_date)']) }}

-- The winner is picked from all raw rows of a claim, so it does not depend on which day runs or on arrival order.
with versions as (
    select
        *,
        row_number() over (
            partition by claim_id
            -- Every raw value that affects the output, so rows still tied give the same output.
            order by submitted_date desc, service_date desc, billed_amount desc, provider_id, diagnosis_code, member_id
        ) as version_rank
    from {{ ref('claim_rows') }}
    where reason = ''
),

winners as (
    select
        versions.claim_id,
        keyed_hash(versions.member_id) as member_key,
        versions.provider_id,
        providers.specialty as provider_specialty,
        providers.state as provider_state,
        versions.diagnosis_code,
        versions.diagnosis_category,
        versions.service_date,
        versions.submitted_date,
        versions.billed_amount,
        cast(date_diff('day', versions.service_date, versions.submitted_date) as integer) as claim_age_days,
        versions.billed_amount >= 10000.00 as is_high_cost
    from versions
    left join {{ source('raw', 'providers') }} as providers
        on versions.provider_id = providers.provider_id
    where versions.version_rank = 1
)

select * from winners
{% if is_incremental() %}
where claim_id in (
        select claim_id from {{ ref('claim_rows') }}
        where partition_day = cast('{{ var("partition_date") }}' as date) and claim_id is not null
    )
    -- Catch up on late arrivals: anything from any day that the mart does not yet reflect.
    or not exists (
        select 1 from {{ this }} as published
        where published.claim_id = winners.claim_id
            {%- for column in ['member_key', 'provider_id', 'diagnosis_code', 'service_date', 'submitted_date', 'billed_amount'] %}
            and published.{{ column }} is not distinct from winners.{{ column }}
            {%- endfor %}
    )
{% endif %}
