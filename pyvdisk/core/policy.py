"""Capability / risk policy engine for the Agent Core.

Stdlib-only. A rule set is evaluated with a fixed precedence: device-exact
matches beat wildcard-device matches, more specific capability patterns beat
less specific ones, and registration order breaks ties. Risk above a rule's
ceiling downgrades ``allow`` to ``approve`` (never to ``deny``), and conditional
guards (``time_window``, ``require_context``, ``max_calls``) can deny or ask for
approval before the base decision stands.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Dict, List, Optional, Tuple

DECISIONS = ("allow", "deny", "approve")
RISK_LEVELS = ("low", "medium", "high")
_RISK_RANK = {"low": 0, "medium": 1, "high": 2}

_BUDGET_KEYS = ("max_calls", "max_tokens", "max_bytes", "max_cost")


class PolicyError(RuntimeError):
    """Raised when a capability is not allowed by the policy engine."""


def _segments(pattern: str) -> int:
    return pattern.count(".") + 1


def _capability_matches(pattern: str, capability: str) -> bool:
    if pattern == "*":
        return True
    if pattern == capability:
        return True
    if pattern.endswith(".*"):
        prefix = pattern[:-2]
        return capability == prefix or capability.startswith(prefix + ".")
    if pattern.startswith("*."):
        suffix = pattern[1:]
        return capability == suffix[1:] or capability.endswith(suffix)
    return False


@dataclass(frozen=True)
class Rule:
    """One policy rule; the first matching rule in precedence order wins."""

    capability: str
    device_id: Optional[str] = None
    decision: str = "allow"
    max_risk: str = "low"
    conditions: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.capability:
            raise PolicyError("rule capability must be a non-empty string")
        if self.decision not in DECISIONS:
            raise PolicyError("rule decision must be one of {0}, got {1!r}".format(
                ", ".join(DECISIONS), self.decision))
        if self.max_risk not in RISK_LEVELS:
            raise PolicyError("rule max_risk must be one of {0}, got {1!r}".format(
                ", ".join(RISK_LEVELS), self.max_risk))

    def matches(self, capability: str, device_id: Optional[str]) -> bool:
        if self.device_id is not None and self.device_id != device_id:
            return False
        return _capability_matches(self.capability, capability)

    @property
    def specificity(self) -> int:
        return _segments(self.capability)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "capability": self.capability,
            "device_id": self.device_id,
            "decision": self.decision,
            "max_risk": self.max_risk,
            "conditions": dict(self.conditions),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Rule":
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise PolicyError("Rule got unknown fields: {0}".format(", ".join(sorted(unknown))))
        payload = {key: data[key] for key in data if key != "conditions"}
        conditions = data.get("conditions") or {}
        if not isinstance(conditions, dict):
            raise PolicyError("Rule conditions must be a mapping")
        return cls(conditions=dict(conditions), **payload)


@dataclass
class Decision:
    """Outcome of one policy check."""

    decision: str
    reason: str
    rule: Optional[Rule] = None

    @property
    def allowed(self) -> bool:
        return self.decision == "allow"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "rule": self.rule.to_dict() if self.rule is not None else None,
        }


class PolicyEngine:
    """Ordered rule set with a default decision for unmatched capabilities."""

    def __init__(self, rules: Optional[List[Rule]] = None, default: str = "allow") -> None:
        if default not in DECISIONS:
            raise PolicyError("default must be one of {0}, got {1!r}".format(
                ", ".join(DECISIONS), default))
        self.default = default
        self._rules: List[Rule] = []
        for rule in rules or []:
            self.add_rule(rule)

    # --- rule management -----------------------------------------------------
    @property
    def rules(self) -> Tuple[Rule, ...]:
        return tuple(self._rules)

    def add_rule(self, rule: Rule) -> None:
        if not isinstance(rule, Rule):
            raise PolicyError("add_rule expects a Rule instance")
        self._rules.append(rule)

    # --- evaluation ----------------------------------------------------------
    def _ordered_matches(self, capability: str, device_id: Optional[str]) -> List[Tuple[int, Rule]]:
        hits = [(index, rule) for index, rule in enumerate(self._rules)
                if rule.matches(capability, device_id)]
        hits.sort(key=lambda pair: (
            0 if pair[1].device_id == device_id and device_id is not None else 1,
            -pair[1].specificity,
            pair[0],
        ))
        return hits

    def check(self, capability: str, *, device_id: Optional[str] = None,
              risk: str = "low", context: Optional[Dict[str, Any]] = None) -> Decision:
        if risk not in RISK_LEVELS:
            raise PolicyError("risk must be one of {0}, got {1!r}".format(
                ", ".join(RISK_LEVELS), risk))
        ctx = dict(context or {})
        hits = self._ordered_matches(capability, device_id)
        if not hits:
            return Decision(self.default, "default_{0}".format(self.default))
        rule = hits[0][1]

        guarded = self._evaluate_conditions(rule, ctx)
        if guarded is not None:
            return Decision(guarded[0], guarded[1], rule)

        decision = rule.decision
        reason = "rule_{0}".format(decision)
        if decision == "allow" and _RISK_RANK[risk] > _RISK_RANK[rule.max_risk]:
            decision, reason = "approve", "risk_exceeds_rule"
        return Decision(decision, reason, rule)

    @staticmethod
    def _evaluate_conditions(rule: Rule, context: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        conditions = rule.conditions or {}

        window = conditions.get("time_window")
        if window is not None:
            bounds = list(window)
            if len(bounds) != 2:
                raise PolicyError("time_window must be [start, end]")
            start, end = int(bounds[0]), int(bounds[1])
            hour = context.get("hour")
            if hour is not None:
                hour = int(hour)
                if start <= end:
                    inside = start <= hour < end
                else:
                    inside = hour >= start or hour < end
                if not inside:
                    return ("deny", "outside_window")

        required = conditions.get("require_context") or []
        if required:
            missing = [key for key in required if key not in context]
            if missing:
                return ("approve", "missing_context")

        max_calls = conditions.get("max_calls")
        if max_calls is not None:
            calls = context.get("calls")
            if calls is not None and int(calls) > int(max_calls):
                return ("deny", "budget_exceeded")

        return None

    def require(self, capability: str, **kw: Any) -> None:
        decision = self.check(capability, **kw)
        if not decision.allowed:
            base = "{0} not allowed: {1}".format(capability, decision.reason)
            if decision.rule is not None:
                base += " (rule={0}, device={1})".format(
                    decision.rule.capability, decision.rule.device_id)
            raise PolicyError(base)

    def budget(self, capability: str) -> Dict[str, Any]:
        hits = self._ordered_matches(capability, None)
        if not hits:
            return {}
        conditions = hits[0][1].conditions or {}
        result: Dict[str, Any] = {}
        nested = conditions.get("budget")
        if isinstance(nested, dict):
            result.update(nested)
        for key in _BUDGET_KEYS:
            if key in conditions:
                result[key] = conditions[key]
        return result

    # --- serialization -------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "default": self.default,
            "rules": [rule.to_dict() for rule in self._rules],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PolicyEngine":
        if not isinstance(data, dict):
            raise PolicyError("PolicyEngine payload must be a mapping")
        unknown = set(data) - {"default", "rules"}
        if unknown:
            raise PolicyError("PolicyEngine got unknown fields: {0}".format(
                ", ".join(sorted(unknown))))
        default = data.get("default", "allow")
        raw_rules = data.get("rules") or []
        if not isinstance(raw_rules, list):
            raise PolicyError("rules must be a list")
        return cls(rules=[Rule.from_dict(item) for item in raw_rules], default=default)

    # --- presets -------------------------------------------------------------
    @classmethod
    def permissive(cls) -> "PolicyEngine":
        return cls(rules=[Rule(capability="*", decision="allow", max_risk="high")],
                   default="allow")

    @classmethod
    def strict(cls) -> "PolicyEngine":
        """Only low-risk actions pass silently; mutations need approval."""
        return cls(
            rules=[
                Rule(capability="*.write", decision="approve", max_risk="high"),
                Rule(capability="*.delete", decision="approve", max_risk="high"),
                Rule(capability="*.admin", decision="approve", max_risk="high"),
                Rule(capability="*", decision="allow", max_risk="low"),
            ],
            default="deny",
        )


__all__ = ["PolicyError", "Rule", "Decision", "PolicyEngine", "DECISIONS", "RISK_LEVELS"]
