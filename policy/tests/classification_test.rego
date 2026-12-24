package factory.classification_test

import data.factory.classification

manifest := {
	"data_classification": "internal", "risk_tier": "standard", "staging_data": "synthetic",
	"model_endpoint": {"name": "m", "zdr": false},
}

spec := {
	"data_classification": "internal", "risk_tier": "standard", "staging_data": "synthetic",
	"owners": {"policy_owners": {"data": "Dana"}},
	"inputs": [{"name": "raw.a", "classification": "internal"}, {"name": "raw.b", "classification": "public"}],
	"outputs": [{"name": "marts.c", "classification": "internal"}],
}

regulated_manifest := object.union(manifest, {"data_classification": "regulated", "risk_tier": "regulated", "model_endpoint": {"name": "m", "zdr": true}})

regulated_spec := object.union(spec, {"data_classification": "regulated", "risk_tier": "regulated"})

result(m, s) := r if r := classification with input as {"manifest": m, "spec": s}

mentions(r, text) if {
	some msg in r.deny
	contains(msg, text)
}

test_sample_allowed if {
	r := result(manifest, spec)
	r.allow
	count(r.deny) == 0
}

test_overclassified_input_denied if {
	s := object.union(spec, {"inputs": [{"name": "raw.a", "classification": "confidential"}]})
	r := result(manifest, s)
	not r.allow
	mentions(r, "input raw.a is confidential, above the factory's internal")
}

test_overclassified_output_denied if {
	s := object.union(spec, {"outputs": [{"name": "marts.c", "classification": "regulated"}]})
	r := result(manifest, s)
	not r.allow
	mentions(r, "output marts.c is regulated, above the factory's internal")
}

test_overclassified_spec_denied if {
	r := result(manifest, object.union(spec, {"data_classification": "confidential"}))
	not r.allow
	mentions(r, "spec is confidential, above the factory's internal")
}

test_missing_class_denied if {
	r := result(manifest, object.union(spec, {"inputs": [{"name": "raw.a"}]}))
	not r.allow
	mentions(r, "missing or unknown classification")
}

test_unknown_class_denied if {
	r := result(manifest, object.union(spec, {"outputs": [{"name": "marts.c", "classification": "secret"}]}))
	not r.allow
	mentions(r, "missing or unknown classification")
}

test_missing_manifest_class_denied if {
	r := result(object.remove(manifest, ["data_classification"]), spec)
	not r.allow
	mentions(r, "missing or unknown")
}

test_empty_input_denied if {
	r := classification with input as {}
	not r.allow
	count(r.deny) > 0
}

test_spec_label_below_dataset_denied if {
	not result(manifest, object.union(spec, {"data_classification": "public"})).allow
}

test_silent_declassification_denied if {
	r := result(manifest, object.union(spec, {"outputs": [{"name": "marts.c", "classification": "public"}]}))
	not r.allow
	mentions(r, "without an approved declassification")
}

test_declassification_by_owner_allowed if {
	s := object.union(spec, {
		"outputs": [{"name": "marts.c", "classification": "public"}],
		"declassifications": [{"output": "marts.c", "approved_by": "Dana", "reason": "aggregate"}],
	})
	result(manifest, s).allow
}

test_declassification_by_stranger_denied if {
	s := object.union(spec, {
		"outputs": [{"name": "marts.c", "classification": "public"}],
		"declassifications": [{"output": "marts.c", "approved_by": "Sam", "reason": "aggregate"}],
	})
	not result(manifest, s).allow
}

test_regulated_synthetic_allowed if result(regulated_manifest, regulated_spec).allow

test_regulated_masked_denied if {
	m := object.union(regulated_manifest, {"staging_data": "masked"})
	r := result(m, object.union(regulated_spec, {"staging_data": "masked"}))
	not r.allow
	mentions(r, "synthetic staging data")
}

test_masked_exception_needs_zdr if {
	exception := {"staging_data": "masked", "exceptions": {"masked_staging": {"approved_by": "Dana", "reason": "r"}}}
	s := object.union(regulated_spec, {"staging_data": "masked"})
	result(object.union(regulated_manifest, exception), s).allow
	not result(object.union(object.union(regulated_manifest, exception), {"model_endpoint": {"name": "m", "zdr": false}}), s).allow
}

test_masked_spec_in_synthetic_factory_denied if {
	not result(manifest, object.union(spec, {"staging_data": "masked"})).allow
}

test_lower_tier_denied if {
	r := result(object.union(manifest, {"risk_tier": "elevated"}), spec)
	not r.allow
	mentions(r, "below the factory's elevated")
}

test_regulated_data_in_standard_tier_denied if {
	r := result(object.union(regulated_manifest, {"risk_tier": "standard"}), object.union(regulated_spec, {"risk_tier": "standard"}))
	not r.allow
	mentions(r, "regulated risk tier")
}

test_confidential_without_zdr_denied if {
	m := object.union(manifest, {"data_classification": "confidential"})
	s := object.union(spec, {"data_classification": "confidential"})
	r := result(m, s)
	not r.allow
	mentions(r, "zero data retention")
	result(object.union(m, {"model_endpoint": {"name": "m", "zdr": true}}), object.union(s, {"outputs": [{"name": "marts.c", "classification": "confidential"}]})).allow
}
