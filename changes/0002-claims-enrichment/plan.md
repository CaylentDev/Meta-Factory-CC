---
schema_version: "1.0"
spec_id: "0002-claims-enrichment"
paths:
  - pipelines/claims_enrichment/definitions.py
  - pipelines/claims_enrichment/dbt/dbt_project.yml
  - pipelines/claims_enrichment/dbt/macros/generate_schema_name.sql
  - pipelines/claims_enrichment/dbt/models/sources.yml
  - pipelines/claims_enrichment/dbt/models/schema.yml
  - pipelines/claims_enrichment/dbt/models/staging/claim_rows.sql
  - pipelines/claims_enrichment/dbt/models/marts/claims_enriched.sql
  - pipelines/claims_enrichment/dbt/models/marts/claims_quarantine.sql
  - pipelines/claims_enrichment/dbt/tests/every_valid_claim_is_published.sql
  - pipelines/claims_enrichment/dbt/tests/every_invalid_row_is_quarantined.sql
  - pipelines/claims_enrichment/dbt/tests/derived_columns_are_consistent.sql
  - tests/unit/test_claims_enrichment_catch_up.py
criteria:
  AC-01:
    - evals/claims_enrichment/test_acceptance.py::test_ac01_every_valid_claim_appears_exactly_once
    - evals/claims_enrichment/test_acceptance.py::test_ac01_rows_carry_the_claim_and_its_diagnosis_category
    - evals/claims_enrichment/test_acceptance.py::test_ac01_mart_matches_its_contract
    - evals/claims_enrichment/test_acceptance.py::test_ac01_the_same_delivery_twice_gives_one_row
  AC-02:
    - evals/claims_enrichment/test_acceptance.py::test_ac02_invalid_claims_are_quarantined_and_kept_out_of_the_mart
    - evals/claims_enrichment/test_acceptance.py::test_ac02_each_rule_at_its_edge
    - evals/claims_enrichment/test_acceptance.py::test_ac02_row_key_is_one_per_distinct_raw_row
    - evals/claims_enrichment/test_acceptance.py::test_ac02_row_key_depends_on_the_secret_key
    - evals/claims_enrichment/test_acceptance.py::test_ac02_quarantine_matches_its_contract
  AC-03:
    - evals/claims_enrichment/test_acceptance.py::test_ac03_specialty_and_state_come_from_providers
    - evals/claims_enrichment/test_acceptance.py::test_ac03_a_claim_with_an_unknown_provider_stays_in_the_mart
  AC-04:
    - evals/claims_enrichment/test_acceptance.py::test_ac04_claim_age_days_over_the_scenario
    - evals/claims_enrichment/test_acceptance.py::test_ac04_claim_age_days_at_the_edges
  AC-05:
    - evals/claims_enrichment/test_acceptance.py::test_ac05_high_cost_starts_at_exactly_ten_thousand
    - evals/claims_enrichment/test_acceptance.py::test_ac05_high_cost_over_the_scenario
  AC-06:
    - evals/claims_enrichment/test_acceptance.py::test_ac06_member_key_is_the_keyed_hash_of_member_id
    - evals/claims_enrichment/test_acceptance.py::test_ac06_no_identifier_or_name_is_written_to_the_lake
    - evals/claims_enrichment/test_acceptance.py::test_ac06_no_identifier_or_name_reaches_the_dbt_log
    - evals/claims_enrichment/test_acceptance.py::test_ac06_no_identifier_or_name_reaches_the_dagster_log
  AC-07:
    - evals/claims_enrichment/test_acceptance.py::test_ac07_running_partitions_again_changes_nothing
    - evals/claims_enrichment/test_acceptance.py::test_ac07_a_backfill_from_nothing_in_reverse_order_gives_the_same_rows
    - evals/claims_enrichment/test_acceptance.py::test_ac07_the_daily_asset_can_backfill_from_the_first_partition
    - evals/claims_enrichment/test_acceptance.py::test_ac07_versions_with_the_same_submitted_date_always_resolve_the_same_way
  AC-08:
    - evals/claims_enrichment/test_acceptance.py::test_ac08_late_corrections_win_over_the_scenario
    - evals/claims_enrichment/test_acceptance.py::test_ac08_a_correction_replaces_the_whole_earlier_version
    - evals/claims_enrichment/test_acceptance.py::test_ac08_an_older_version_that_arrives_late_does_not_win
    - evals/claims_enrichment/test_acceptance.py::test_ac08_an_invalid_correction_leaves_the_latest_valid_version
    - evals/claims_enrichment/test_acceptance.py::test_ac08_a_correction_to_the_service_date_leaves_one_row
design:
  reruns: >-
    Both outputs are merged, on claim_id and on row_key. The winning version of a claim is picked from all its raw rows by a
    fixed order, so a rerun writes the same values and adds no duplicates.
  partitions: >-
    A raw row belongs to service_date, or to submitted_date if it has no service_date. A run for day D recomputes every claim
    with a row in D, looking at all that claim's versions in any partition, and every invalid row of D. It also publishes any
    claim or invalid row, from any day, that the outputs do not yet reflect.
  backfill: >-
    One run per day from 2026-01-01, in any order, one at a time. Every run picks each winner from all raw rows, so order does
    not change the result. The first run into empty outputs publishes everything that has arrived.
  late_data: >-
    Every run compares raw with the outputs and publishes what is new or changed, whatever day it belongs to. The next
    scheduled run therefore picks up late and corrected claims without anyone rerunning old days. The latest submitted_date
    wins, so an older version that arrives late changes nothing.
  failures: >-
    Reference table tests run before the models and block them. Output tests run after the merge, so a failing run can leave
    rows already published. The two tables are not written atomically. Both are safe to rerun, which converges on the correct
    rows once the cause is fixed. Errors carry model and test names only.
---

# Plan: claims enrichment ELT

A dbt project with two incremental merge models over one shared ephemeral model, plus one daily-partitioned Dagster asset.

## Models

**`claim_rows`** (ephemeral, so no table or view holds raw identifiers)
- Reads every row of `raw.claims` and left joins `raw.diagnosis_codes` for `category`.
- Adds `partition_day = coalesce(service_date, submitted_date)`.
- Adds `reason`, a list of the rules the row breaks. It is empty for a valid row. The wording is fixed text with no values:
  - `claim_id` missing or blank
  - `service_date` missing
  - `billed_amount` missing or not above zero
  - `submitted_date` before `service_date`
  - `diagnosis_code` not in the reference table

**`claims_enriched`** (`lake.marts`, merge on `claim_id`, `partitioned_by=['day(service_date)']`)
- Keeps valid rows only, one per `claim_id`, ordered by `submitted_date` descending.
- Ties are broken by `service_date`, `billed_amount`, `provider_id`, `diagnosis_code` and `member_id`. These are all the raw
  values that affect the output, so rows still tied give the same output. The order does not depend on arrival or on the hash key.
- Left joins `raw.providers` for specialty and state. An unknown provider keeps nulls and stays in the mart.
- `member_key = keyed_hash(member_id)`, `claim_age_days = submitted_date - service_date` in days, and
  `is_high_cost = billed_amount >= 10000.00`.
- Outputs exactly the contract columns, with the contract types.

**`claims_quarantine`** (`lake.marts`, merge on `row_key`, `partitioned_by=['day(service_date)']`)
- Keeps invalid rows only. `service_date` is `partition_day`.
- `row_key` is `keyed_hash` over all ten raw columns in a fixed order. Each value is length-prefixed and a null has its own
  marker, so different rows cannot serialize to the same text.
- Identical raw rows are collapsed to one.

## What a run writes

On the first run each model writes its whole result. After that:

| Model | Rows written by the run for day D |
| --- | --- |
| `claims_enriched` | Winners for claims that have any raw row in D. Also winners that are missing from the mart, or whose `member_key`, `provider_id`, `diagnosis_code`, `service_date`, `submitted_date` or `billed_amount` differ from it. |
| `claims_quarantine` | Invalid rows of D. Also invalid rows whose `row_key` is not in the table. |

A claim with a row in D has its winner published even if that winner belongs to another day. That covers a correction that
moves `service_date`: the merge on `claim_id` replaces the whole row.

## Orchestration

`definitions.py` has one asset with `DailyPartitionsDefinition(start_date="2026-01-01")` that calls
`run_partition("claims_enrichment", partition_key)`, a job for it, and one daily schedule that is on by default.

## Data tests

- Sources: `not_null` and `unique` on `provider_id` and `diagnosis_code`, so a bad reference table cannot duplicate claims.
- Outputs: `unique` and `not_null` on the keys, and `not_null` on every column the contracts mark as required.
- Every valid `claim_id` in raw is in the mart, and every invalid raw row is in quarantine.
- `claim_age_days` is not negative and matches the dates, and `is_high_cost` matches `billed_amount`.

No test stores failures, and none selects a sensitive column into a result.

## Unit test

`tests/unit/test_claims_enrichment_catch_up.py` covers what the locked tests do not: a claim or invalid row for one day is
published by a run for a different day. Member fields come from the fixtures while the test runs.

## Choices where the spec is open

- **Late arrivals.** The spec does not say when a row arrives relative to the daily run. Claims can be submitted days after
  their service date, so running only the scheduled day would lose rows. Every run therefore also publishes whatever is
  missing or changed elsewhere. The cost is that each run reads all of `raw.claims` and both outputs. That is small at this
  volume and grows with history.
- **Blank `claim_id`** counts as missing, so blank claims are not merged into one mart row.
- **Delay.** With one daily schedule, a row that arrives just after a run waits for the next one. A person can run any day to
  publish it sooner.

## Limits a reviewer should know

- Merge never deletes. If a corrected reference table changes whether a claim is valid, rerunning does not remove the old
  row from the mart or from quarantine. A removed diagnosis code would leave its claims in the mart, and an added one would
  leave their old quarantine rows. A person has to remove those. Deleting from a pre-hook has not been tried on Iceberg.
- Corrected specialty, state or category values apply only to the days a person reruns, as the spec describes.
- Changing the hash key would update `member_key` in the mart but add a second set of quarantine rows.
