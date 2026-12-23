"""Tests for the Agent Core capability registry."""
from __future__ import annotations

import pytest

from pyvdisk.core.capability import (
    CAPABILITY_STORAGE_KEY,
    HEALTH_STATES,
    CapabilityError,
    CapabilityRecord,
    CapabilityRegistry,
    CapabilitySpec,
    capability_matches,
    parse_capability_name,
)


class DictBackend:
    """In-process backend shared between registry instances."""

    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


PAGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["url"],
    "properties": {
        "url": {"type": "string", "minLength": 1},
        "wait_ms": {"type": "integer", "minimum": 0},
    },
}


def spec(name="browser.page.read", **kw):
    kw.setdefault("input_schema", PAGE_SCHEMA)
    kw.setdefault("output_schema", {"type": "object"})
    kw.setdefault("effects", ("read",))
    kw.setdefault("tags", ("browser", "page"))
    return CapabilitySpec(name=name, **kw)


# --- names -------------------------------------------------------------------


def test_parse_capability_name_three_segments():
    assert parse_capability_name("browser.page.read") == ("browser", "page", "read")


def test_parse_capability_name_two_segments_is_legal():
    assert parse_capability_name("a.b") == ("a", "b", "")


def test_parse_capability_name_longer_name_keeps_tail():
    assert parse_capability_name("a.b.c.d") == ("a", "b", "c.d")


@pytest.mark.parametrize("bad", ["read", "", ".a", "a.", "a..b", "Browser.Page.Read", "a b", "a/b"])
def test_parse_capability_name_rejects_bad(bad):
    with pytest.raises(CapabilityError):
        parse_capability_name(bad)


def test_spec_validate_rejects_lowercase_rule():
    with pytest.raises(CapabilityError):
        CapabilitySpec(name="Browser.Page.Read").validate()


def test_spec_validate_accepts_full_spec():
    assert spec().validate() is not None


def test_spec_validate_rejects_bad_risk_and_timeout():
    with pytest.raises(CapabilityError):
        CapabilitySpec(name="a.b", risk="extreme").validate()
    with pytest.raises(CapabilityError):
        CapabilitySpec(name="a.b", timeout_ms=0).validate()


def test_spec_round_trip():
    original = spec()
    again = CapabilitySpec.from_dict(original.to_dict())
    assert again == original


# --- registry basics ---------------------------------------------------------


def test_register_and_get():
    registry = CapabilityRegistry()
    record = registry.register(spec(), "dev-1")
    assert isinstance(record, CapabilityRecord)
    assert record.device_id == "dev-1"
    assert record.health == "healthy"
    assert record.registered_at_ns > 0
    fetched = registry.get("browser.page.read", "dev-1")
    assert fetched is not None and fetched.spec == record.spec
    assert registry.get("browser.page.read") is not None
    assert registry.get("missing.capability") is None


def test_register_replaces_spec_but_keeps_registered_at():
    registry = CapabilityRegistry()
    first = registry.register(spec(version="1.0.0"), "dev-1")
    second = registry.register(spec(version="2.0.0"), "dev-1")
    assert second.spec.version == "2.0.0"
    assert second.registered_at_ns == first.registered_at_ns
    assert len(registry.list()) == 1


def test_register_requires_device_id():
    registry = CapabilityRegistry()
    with pytest.raises(CapabilityError):
        registry.register(spec(), "")


def test_register_rejects_invalid_spec():
    registry = CapabilityRegistry()
    with pytest.raises(CapabilityError):
        registry.register(CapabilitySpec(name="nope"), "dev-1")


def test_devices_for_and_list_prefix():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    registry.register(spec(), "dev-2")
    registry.register(spec(name="fs.file.write", tags=("fs",)), "dev-1")
    assert registry.devices_for("browser.page.read") == ["dev-1", "dev-2"]
    assert registry.devices_for("fs.file.write") == ["dev-1"]
    assert registry.devices_for("unknown.cap") == []
    assert [r.spec.name for r in registry.list(prefix="browser.")] == [
        "browser.page.read", "browser.page.read"]
    assert [r.device_id for r in registry.list(device_id="dev-1")] == ["dev-1", "dev-1"]


def test_unregister():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    assert registry.unregister("browser.page.read", "dev-1") is True
    assert registry.get("browser.page.read") is None
    assert registry.unregister("browser.page.read", "dev-1") is False


def test_set_health_filters_and_stats():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    registry.register(spec(name="fs.file.write"), "dev-2")
    updated = registry.set_health("browser.page.read", "dev-1", "degraded")
    assert updated.health == "degraded"
    assert [r.device_id for r in registry.list(health="degraded")] == ["dev-1"]
    assert len(registry.list(health="healthy")) == 1
    with pytest.raises(CapabilityError):
        registry.set_health("browser.page.read", "dev-1", "sick")
    with pytest.raises(CapabilityError):
        registry.set_health("missing.capability", "dev-1", "offline")
    counts = registry.stats()["health_counts"]
    assert set(counts) == set(HEALTH_STATES)
    assert counts["degraded"] == 1 and counts["healthy"] == 1


# --- search ------------------------------------------------------------------


def test_capability_matches_bands():
    s = spec()
    assert capability_matches(s, "browser.page.read") == 1.0
    assert capability_matches(s, "page.read") == 1.0
    assert capability_matches(s, "browser page read") == 0.8
    assert capability_matches(s, "brow") == 0.5
    assert 0.0 < capability_matches(s, "browser nothing") < 0.5
    assert capability_matches(s, "completely unrelated") == 0.0


def test_search_orders_by_score_and_applies_min_score():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    registry.register(spec(name="browser.page.click", tags=("browser", "input")), "dev-1")
    registry.register(spec(name="fs.file.read", description="read a file", tags=("fs",)),
                      "dev-1")
    results = registry.search("browser.page.read")
    assert results[0].spec.name == "browser.page.read"
    scores = [capability_matches(r.spec, "browser.page.read") for r in results]
    assert scores == sorted(scores, reverse=True)
    assert all(score >= 0.1 for score in scores)
    assert registry.search("browser.page.read", limit=1)[0].spec.name == "browser.page.read"
    assert registry.search("browser.page.read", min_score=1.0) == [
        r for r in results if capability_matches(r.spec, "browser.page.read") == 1.0]


def test_search_filters_device():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    registry.register(spec(), "dev-2")
    assert [r.device_id for r in registry.search("browser.page.read")] == ["dev-1", "dev-2"]
    assert [r.device_id for r in registry.search("browser.page.read", device_id="dev-2")] == [
        "dev-2"]
    assert registry.search("browser.page.read", min_score=0.9, limit=0) == []


# --- input validation --------------------------------------------------------


def test_validate_input_accepts_valid_payload():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    assert registry.validate_input("browser.page.read", {"url": "https://example.com"}) == []
    assert registry.validate_input("browser.page.read", {"url": "x", "wait_ms": 5}, "dev-1") == []


def test_validate_input_reports_violations():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    errors = registry.validate_input("browser.page.read", {"url": "", "extra": 1})
    assert any("url" in e for e in errors)
    assert any("extra" in e for e in errors)
    assert registry.validate_input("browser.page.read", {"wait_ms": -1}) != []


def test_validate_input_empty_schema_accepts_anything():
    registry = CapabilityRegistry()
    registry.register(CapabilitySpec(name="a.b"), "dev-1")
    assert registry.validate_input("a.b", {"anything": [1, 2]}) == []


def test_validate_input_unknown_capability_raises():
    registry = CapabilityRegistry()
    with pytest.raises(CapabilityError):
        registry.validate_input("missing.capability", {})


# --- persistence -------------------------------------------------------------


def test_persistence_round_trip():
    backend = DictBackend()
    registry = CapabilityRegistry(backend)
    registry.register(spec(), "dev-1")
    registry.register(spec(name="fs.file.write"), "dev-2")
    stored = backend.get(CAPABILITY_STORAGE_KEY)
    assert set(stored) == {"dev-1", "dev-2"}
    assert "browser.page.read" in stored["dev-1"]

    reopened = CapabilityRegistry(backend)
    assert reopened.stats()["total"] == 2
    assert reopened.devices_for("browser.page.read") == ["dev-1"]
    assert reopened.get("browser.page.read", "dev-1").spec == spec().with_device("dev-1")
    assert reopened.get("fs.file.write", "dev-2").health == "healthy"
    assert reopened.unregister("fs.file.write", "dev-2") is True
    assert CAPABILITY_STORAGE_KEY in backend.data
    assert "dev-2" not in backend.get(CAPABILITY_STORAGE_KEY)


def test_stats_shape():
    registry = CapabilityRegistry()
    registry.register(spec(), "dev-1")
    stats = registry.stats()
    assert stats["total"] == 1
    assert stats["devices"] == 1
    assert stats["health_counts"] == {"healthy": 1, "degraded": 0, "offline": 0}
