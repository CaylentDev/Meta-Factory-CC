{{ config(unique_key='row_key', partitioned_by=['day(service_date)']) }}

-- Identical raw rows share a row_key and become one row.
with invalid as (
    select distinct
        row_key,
        claim_id,
        partition_day as service_date,
        reason
    from {{ ref('claim_rows') }}
    where reason <> ''
)

select * from invalid
{% if is_incremental() %}
where service_date = cast('{{ var("partition_date") }}' as date)
    -- Catch up on late arrivals from any other day.
    or not exists (select 1 from {{ this }} as held where held.row_key = invalid.row_key)
{% endif %}
