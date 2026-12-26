"""The numbers the spec sets thresholds for. Works offline and in staging."""
import argparse
import json

from factory_runtime import lake
from fixtures import scenario

ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
args = ap.parse_args()

key = scenario.prepare("claims_enrichment")
mart = lake.rows("select count(*) as n, count(provider_specialty) as matched from lake.marts.claims_enriched")[0]
leaks = sum(lake.rows(f"select count(*) as n from lake.marts.{t} t where contains(t::varchar, '{key['marker']}')")[0]["n"]
            for t in ("claims_enriched", "claims_quarantine"))
with open(args.out, "w") as fh:
    json.dump({"provider_match_rate": mart["matched"] / mart["n"], "row_reconciliation": abs(key["valid_claims"] - mart["n"]), "pii_leaks": leaks}, fh)
