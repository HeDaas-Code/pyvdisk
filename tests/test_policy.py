"""Tests for the Agent Core policy and permission engine."""
import pytest

from pyvdisk.core.policy import Decision, PolicyEngine, PolicyError, Rule


def test_permissive_default_allows():
    engine = PolicyEngine.permissive()
    decision = engine.check("browser.navigate")
    assert decision.decision == "allow"
    assert decision.allowed is True
    engine.require("browser.navigate")


def test_strict_denies_medium_risk_as_approve():
    engine = PolicyEngine.strict()
    decision = engine.check("browser.navigate", risk="medium")
    assert decision.decision == "approve"
    assert decision.allowed is False
    assert decision.reason == "risk_exceeds_rule"

    low = engine.check("browser.navigate", risk="low")
    assert low.decision == "allow"


def test_strict_write_requires_approve():
    engine = PolicyEngine.strict()
    decision = engine.check("fs.write", risk="low")
    assert decision.decision == "approve"
    assert decision.allowed is False
    assert decision.rule is not None
    assert decision.rule.capability == "*.write"


def test_wildcard_matches_browser_star():
    engine = PolicyEngine(rules=[
        Rule(capability="browser.*", decision="allow", max_risk="high"),
    ], default="deny")
    assert engine.check("browser.navigate").decision == "allow"
    assert engine.check("browser.download.file").decision == "allow"
    assert engine.check("browser").decision == "allow"
    assert engine.check("shell.exec").decision == "deny"


def test_device_exact_match_beats_generic():
    engine = PolicyEngine(rules=[
        Rule(capability="cam.snap", decision="allow", max_risk="high"),
        Rule(capability="cam.snap", device_id="phone-1", decision="deny", max_risk="high"),
    ])
    assert engine.check("cam.snap", device_id="phone-1").decision == "deny"
    assert engine.check("cam.snap", device_id="laptop-2").decision == "allow"
    assert engine.check("cam.snap").decision == "allow"


def test_specificity_wins_over_registration_order():
    engine = PolicyEngine(rules=[
        Rule(capability="*", decision="deny", max_risk="high"),
        Rule(capability="browser.*", decision="allow", max_risk="high"),
    ])
    assert engine.check("browser.navigate").decision == "allow"
    assert engine.check("shell.exec").decision == "deny"


def test_same_level_registration_order():
    engine = PolicyEngine(rules=[
        Rule(capability="browser.*", device_id="d1", decision="deny", max_risk="high"),
        Rule(capability="browser.*", device_id="d1", decision="allow", max_risk="high"),
    ])
    assert engine.check("browser.navigate", device_id="d1").decision == "deny"


def test_require_raises_policy_error_on_deny():
    engine = PolicyEngine(rules=[Rule(capability="*", decision="deny", max_risk="high")])
    with pytest.raises(PolicyError) as exc:
        engine.require("shell.exec")
    assert "shell.exec" in str(exc.value)
    assert "rule_deny" in str(exc.value)


def test_require_raises_on_approve():
    engine = PolicyEngine(rules=[Rule(capability="*", decision="approve", max_risk="high")])
    with pytest.raises(PolicyError):
        engine.require("shell.exec")


def test_time_window_blocks_and_allows():
    engine = PolicyEngine(rules=[
        Rule(capability="net.fetch", decision="allow", max_risk="high",
             conditions={"time_window": [9, 18]}),
    ])
    assert engine.check("net.fetch", risk="high", context={"hour": 12}).decision == "allow"
    blocked = engine.check("net.fetch", risk="high", context={"hour": 22})
    assert blocked.decision == "deny"
    assert blocked.reason == "outside_window"
    # window edges: start inclusive, end exclusive
    assert engine.check("net.fetch", context={"hour": 9}).decision == "allow"
    assert engine.check("net.fetch", context={"hour": 18}).decision == "deny"


def test_time_window_wraps_midnight():
    engine = PolicyEngine(rules=[
        Rule(capability="cam.snap", decision="allow", max_risk="high",
             conditions={"time_window": [22, 6]}),
    ])
    assert engine.check("cam.snap", context={"hour": 23}).decision == "allow"
    assert engine.check("cam.snap", context={"hour": 2}).decision == "allow"
    assert engine.check("cam.snap", context={"hour": 12}).decision == "deny"


def test_require_context_missing_returns_approve():
    engine = PolicyEngine(rules=[
        Rule(capability="fs.write", decision="allow", max_risk="high",
             conditions={"require_context": ["user_confirmed"]}),
    ])
    missing = engine.check("fs.write")
    assert missing.decision == "approve"
    assert missing.reason == "missing_context"
    ok = engine.check("fs.write", context={"user_confirmed": True})
    assert ok.decision == "allow"


def test_max_calls_exceeded_denies():
    engine = PolicyEngine(rules=[
        Rule(capability="net.fetch", decision="allow", max_risk="high",
             conditions={"max_calls": 5}),
    ])
    assert engine.check("net.fetch", context={"calls": 5}).decision == "allow"
    over = engine.check("net.fetch", context={"calls": 6})
    assert over.decision == "deny"
    assert over.reason == "budget_exceeded"


def test_budget_extracts_from_conditions():
    engine = PolicyEngine(rules=[
        Rule(capability="llm.*", decision="allow", max_risk="high",
             conditions={"budget": {"tokens": 8000}, "max_calls": 20}),
    ])
    assert engine.budget("llm.chat") == {"tokens": 8000, "max_calls": 20}
    assert engine.budget("shell.exec") == {}


def test_to_dict_from_dict_roundtrip():
    engine = PolicyEngine(rules=[
        Rule(capability="browser.*", device_id="phone-1", decision="allow",
             max_risk="medium", conditions={"time_window": [0, 86400]}),
        Rule(capability="*", decision="deny", max_risk="high"),
    ], default="deny")
    data = engine.to_dict()
    restored = PolicyEngine.from_dict(data)
    assert restored.to_dict() == data
    assert restored.default == "deny"
    assert restored.check("browser.navigate", device_id="phone-1").decision == "allow"
    assert restored.check("shell.exec").decision == "deny"
    # JSON-compat: plain dicts/lists only
    import json
    assert PolicyEngine.from_dict(json.loads(json.dumps(data))).to_dict() == data


def test_from_dict_rejects_unknown_fields():
    with pytest.raises(PolicyError):
        PolicyEngine.from_dict({"default": "allow", "rules": [], "bogus": 1})
    with pytest.raises(PolicyError):
        Rule.from_dict({"capability": "*", "bogus": 1})


def test_no_rules_default_deny_applies():
    engine = PolicyEngine(default="deny")
    decision = engine.check("browser.navigate")
    assert decision.decision == "deny"
    assert decision.reason == "default_deny"
    assert decision.rule is None
    assert decision.allowed is False


def test_decision_to_dict_fields_complete():
    rule = Rule(capability="browser.*", decision="allow", max_risk="low")
    engine = PolicyEngine(rules=[rule])
    decision = engine.check("browser.navigate", risk="high")
    payload = decision.to_dict()
    assert set(payload) == {"decision", "reason", "rule"}
    assert payload["decision"] == "approve"
    assert payload["reason"] == "risk_exceeds_rule"
    assert payload["rule"] == {
        "capability": "browser.*",
        "device_id": None,
        "decision": "allow",
        "max_risk": "low",
        "conditions": {},
    }
    unmatched = PolicyEngine(default="deny").check("x.y").to_dict()
    assert unmatched == {"decision": "deny", "reason": "default_deny", "rule": None}


def test_add_rule_and_validation():
    engine = PolicyEngine()
    engine.add_rule(Rule(capability="fs.*", decision="approve", max_risk="medium"))
    assert engine.check("fs.write", risk="low").decision == "approve"
    with pytest.raises(PolicyError):
        Rule(capability="*", decision="maybe")
    with pytest.raises(PolicyError):
        Rule(capability="*", max_risk="extreme")
    with pytest.raises(PolicyError):
        engine.check("fs.write", risk="extreme")
    with pytest.raises(PolicyError):
        PolicyEngine(default="perhaps")


def test_deny_rule_not_softened_by_risk():
    engine = PolicyEngine(rules=[Rule(capability="*", decision="deny", max_risk="low")])
    decision = engine.check("shell.exec", risk="high")
    assert decision.decision == "deny"
    assert decision.reason == "rule_deny"
