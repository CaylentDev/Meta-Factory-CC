"""AC-13: staging cannot reach the production store. Runs last, because it takes the protection away."""
from gates import g5


def test_new_staging_pods_never_reached_production(done):
    network = done["seen"]["network"]
    print(network)
    assert not g5.network(network)


def test_the_check_fails_when_the_rules_are_gone(done):
    done["cluster"].k("-n", "prod-sim", "delete", "networkpolicy", "prod-ingress")
    done["cluster"].k("-n", "staging", "delete", "networkpolicy", "staging-egress")
    network = done["cluster"].network()
    print(network)
    # Each check has to notice by itself, the one with a restarting production pod included.
    problems = g5.network(network)
    assert any("new staging pods reached" in p for p in problems)
    assert any("as it started" in p for p in problems) and network["restart"].endswith("RRRRR")
    assert not any("proves nothing" in p for p in problems), problems
