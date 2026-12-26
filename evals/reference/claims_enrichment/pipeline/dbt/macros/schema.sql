{# Use the schema name as written. dbt's default would turn marts into main_marts. #}
{% macro generate_schema_name(custom_schema_name, node) -%}
{{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
