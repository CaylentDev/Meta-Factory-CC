# Classification and data-handling policy. Input: {"manifest": ..., "spec": ...}
# `allow` is true only when every fact needed was present and no rule denied, so missing data is a refusal.
package factory.classification

rank := {"public": 0, "internal": 1, "confidential": 2, "regulated": 3}

tier_rank := {"standard": 0, "elevated": 1, "regulated": 2}

default allow := false

allow if {
	complete
	count(deny) == 0
}

# Facts the rules rely on. Any gap leaves `complete` undefined and `allow` false.
complete if {
	rank[input.manifest.data_classification] >= 0
	rank[input.spec.data_classification] >= 0
	tier_rank[input.manifest.risk_tier] >= 0
	tier_rank[input.spec.risk_tier] >= 0
	input.manifest.staging_data in {"synthetic", "masked"}
	input.spec.staging_data in {"synthetic", "masked"}
	is_boolean(input.manifest.model_endpoint.zdr)
	count(input.spec.inputs) > 0
	count(input.spec.outputs) > 0
}

datasets contains {"kind": "input", "index": i, "value": d} if some i, d in input.spec.inputs

datasets contains {"kind": "output", "index": i, "value": d} if some i, d in input.spec.outputs

name(d) := object.get(d.value, "name", sprintf("%s #%d", [d.kind, d.index]))

deny contains "a required classification, tier, staging or endpoint field is missing or unknown" if not complete

deny contains msg if {
	some d in datasets
	not rank[object.get(d.value, "classification", "")]
	msg := sprintf("%s %s has a missing or unknown classification", [d.kind, name(d)])
}

# 1. Nothing may exceed the factory's classification.
deny contains msg if {
	some d in datasets
	rank[d.value.classification] > rank[input.manifest.data_classification]
	msg := sprintf("%s %s is %s, above the factory's %s", [d.kind, name(d), d.value.classification, input.manifest.data_classification])
}

deny contains msg if {
	rank[input.spec.data_classification] > rank[input.manifest.data_classification]
	msg := sprintf("spec is %s, above the factory's %s", [input.spec.data_classification, input.manifest.data_classification])
}

# The spec's own label must cover its datasets, or a reader would underrate it.
deny contains msg if {
	some d in datasets
	rank[d.value.classification] > rank[input.spec.data_classification]
	msg := sprintf("%s %s is %s, above the spec's own %s", [d.kind, name(d), d.value.classification, input.spec.data_classification])
}

# 2. An output keeps the highest input class unless the owner of data policy approved a named declassification.
highest_input := max({rank[d.classification] | some d in input.spec.inputs})

# Only the owner of data policy may lower a class or allow masked data. An owner of cost or security policy may not.
# The spec gives the name. gates/g0.py refuses one that policy/data/people.json does not list for data, and asks GitHub whether they approved.
data_owner := input.spec.owners.policy_owners.data

declassified(output) if {
	some e in input.spec.declassifications
	e.output == output
	e.approved_by == data_owner
}

deny contains msg if {
	some d in datasets
	d.kind == "output"
	rank[d.value.classification] < highest_input
	not declassified(d.value.name)
	msg := sprintf("output %s is classified below its highest input without an approved declassification", [name(d)])
}

# 3. Masked production extracts. Regulated factories, and anything they feed, use synthetic data.
masked if input.manifest.staging_data == "masked"

masked if input.spec.staging_data == "masked"

regulated if input.manifest.data_classification == "regulated"

regulated if input.spec.data_classification == "regulated"

masked_exception if {
	input.manifest.exceptions.masked_staging.approved_by == data_owner
	input.manifest.model_endpoint.zdr == true
}

deny contains "regulated work must use synthetic staging data unless the owner of data policy approved an exception and the model endpoint is ZDR" if {
	regulated
	masked
	not masked_exception
}

deny contains "spec uses masked staging data but the factory allows only synthetic" if {
	input.spec.staging_data == "masked"
	input.manifest.staging_data == "synthetic"
}

# 4. A spec cannot lower the factory's risk tier.
deny contains msg if {
	tier_rank[input.spec.risk_tier] < tier_rank[input.manifest.risk_tier]
	msg := sprintf("spec risk tier %s is below the factory's %s", [input.spec.risk_tier, input.manifest.risk_tier])
}

# Regulated data cannot travel in a lighter review tier.
deny contains "regulated data needs the regulated risk tier" if {
	regulated
	input.spec.risk_tier != "regulated"
}

# 5. Above internal, prompts may only go to an endpoint with zero data retention.
deny contains "work above internal needs a model endpoint with zero data retention" if {
	rank[input.spec.data_classification] > rank.internal
	not input.manifest.model_endpoint.zdr == true
}
