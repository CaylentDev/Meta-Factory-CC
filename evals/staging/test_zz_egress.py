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
    assert any("reached the production store" in p for p in g5.network(network))
