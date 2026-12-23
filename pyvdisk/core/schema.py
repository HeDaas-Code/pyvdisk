"""Machine-checkable schemas for Agent Core objects.

A deliberately small JSON-Schema subset (stdlib only): enough for external tools,
wire contracts and CI to validate payloads without pulling a dependency.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .records import (
    LIFECYCLE_TRANSITIONS,
    MEMORY_TYPES,
    NODE_LIFECYCLE,
    SCHEMA_VERSION,
    STEP_STATES,
    TASK_STATES,
)

_PROP = lambda type_, **kw: dict({"type": type_}, **kw)

_STR = _PROP("string")
_STR_NE = _PROP("string", minLength=1)
_INT = _PROP("integer")
_NUM = _PROP("number")
_BOOL = _PROP("boolean")
_ARR_STR = _PROP("array", items={"type": "string"})


def _obj(title: str, properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": title,
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": dict(properties),
    }


AGENT_IDENTITY = _obj(
    "AgentIdentity",
    {
        "schema_version": _INT,
        "agent_id": _STR_NE,
        "continuity_id": _STR_NE,
        "display_name": _STR_NE,
        "created_at_ns": _INT,
        "updated_at_ns": _INT,
        "version": _PROP("integer", minimum=1),
        "persona_ref": _STR_NE,
        "source": _STR_NE,
    },
    ["agent_id", "continuity_id", "display_name", "version"],
)

PERSONA_STATE = _obj(
    "PersonaState",
    {
        "schema_version": _INT,
        "agent_id": _STR_NE,
        "version": _PROP("integer", minimum=1),
        "language": _STR_NE,
        "style": _PROP("string", enum=["direct", "warm", "neutral", "formal"]),
        "detail_level": _PROP("string", enum=["low", "medium", "high"]),
        "planning_style": _PROP("string", enum=["structured", "exploratory", "minimal"]),
        "values": _ARR_STR,
        "updated_at_ns": _INT,
        "source_event": _STR,
    },
    ["agent_id", "version", "language", "style"],
)

INTENT_STATE = _obj(
    "IntentState",
    {
        "schema_version": _INT,
        "agent_id": _STR_NE,
        "intent_id": _STR_NE,
        "goal": _STR_NE,
        "status": _PROP("string", enum=["active", "paused", "satisfied", "abandoned"]),
        "priority": _PROP("integer", minimum=0, maximum=100),
        "task_id": _PROP("string"),
        "created_at_ns": _INT,
        "updated_at_ns": _INT,
        "version": _PROP("integer", minimum=1),
        "source_event": _STR,
    },
    ["agent_id", "intent_id", "goal", "status"],
)

DEVICE_RECORD = _obj(
    "DeviceRecord",
    {
        "schema_version": _INT,
        "device_id": _STR_NE,
        "agent_id": _STR_NE,
        "device_type": _STR_NE,
        "platform": _STR,
        "lifecycle": _PROP("string", enum=list(NODE_LIFECYCLE)),
        "capabilities": _ARR_STR,
        "sensors": _ARR_STR,
        "actuators": _ARR_STR,
        "last_event_seq": _PROP("integer", minimum=0),
        "last_heartbeat_ns": _INT,
        "node_version": _STR,
        "registered_at_ns": _INT,
        "updated_at_ns": _INT,
        "version": _PROP("integer", minimum=1),
        "metadata": _PROP("object"),
    },
    ["device_id", "agent_id", "device_type", "lifecycle", "capabilities"],
)

MEMORY_RECORD = _obj(
    "MemoryRecord",
    {
        "schema_version": _INT,
        "agent_id": _STR_NE,
        "memory_id": _STR_NE,
        "type": _PROP("string", enum=list(MEMORY_TYPES)),
        "subject": _STR_NE,
        "predicate": _STR_NE,
        "object": _STR_NE,
        "content": _STR_NE,
        "source_event": _STR,
        "source_device": _STR,
        "valid_from_ns": _INT,
        "valid_to_ns": _PROP("integer"),
        "version": _PROP("integer", minimum=1),
        "supersedes": _PROP("string"),
        "superseded_by": _PROP("string"),
        "embedding_ref": _PROP("string"),
        "confidence": _PROP("number", minimum=0, maximum=1),
        "created_at_ns": _INT,
        "updated_at_ns": _INT,
    },
    ["agent_id", "memory_id", "type", "subject", "predicate", "object", "content", "confidence"],
)

TASK_STEP = _obj(
    "TaskStep",
    {
        "step_id": _STR_NE,
        "capability": _STR_NE,
        "target_device": _PROP("string"),
        "status": _PROP("string", enum=list(STEP_STATES)),
        "depends_on": _ARR_STR,
        "input": _PROP("object"),
        "output_ref": _PROP("string"),
        "run_id": _PROP("string"),
        "attempts": _PROP("integer", minimum=0),
        "max_retries": _PROP("integer", minimum=0),
        "timeout_ms": _PROP("integer"),
    },
    ["step_id", "capability", "status"],
)

TASK_RECORD = _obj(
    "TaskRecord",
    {
        "schema_version": _INT,
        "agent_id": _STR_NE,
        "task_id": _STR_NE,
        "goal": _STR_NE,
        "status": _PROP("string", enum=list(TASK_STATES)),
        "steps": _PROP("array", items=TASK_STEP),
        "checkpoint": _PROP("string"),
        "artifacts": _ARR_STR,
        "priority": _PROP("integer", minimum=0, maximum=100),
        "created_at_ns": _INT,
        "updated_at_ns": _INT,
        "version": _PROP("integer", minimum=1),
        "source_event": _STR,
    },
    ["agent_id", "task_id", "goal", "status", "steps"],
)

RUN_ATTEMPT = _obj(
    "RunAttempt",
    {
        "schema_version": _INT,
        "run_id": _STR_NE,
        "task_id": _STR_NE,
        "step_id": _STR_NE,
        "device_id": _PROP("string"),
        "status": _PROP("string", enum=["pending", "running", "succeeded", "failed", "cancelled"]),
        "attempt": _PROP("integer", minimum=0),
        "idempotency_key": _PROP("string"),
        "request_id": _PROP("string"),
        "result_ref": _PROP("string"),
        "error_ref": _PROP("string"),
        "feedback": _PROP("array"),
        "created_at_ns": _INT,
        "started_at_ns": _PROP("integer"),
        "finished_at_ns": _PROP("integer"),
        "updated_at_ns": _INT,
        "version": _PROP("integer", minimum=1),
    },
    ["run_id", "task_id", "step_id", "status"],
)

EVENT_ENVELOPE = _obj(
    "EventEnvelope",
    {
        "schema_version": _INT,
        "event_id": _STR_NE,
        "sequence": _PROP("integer", minimum=0),
        "topic": _STR_NE,
        "type": _STR_NE,
        "source_node": _STR_NE,
        "agent_id": _STR_NE,
        "device_id": _PROP("string"),
        "task_id": _PROP("string"),
        "step_id": _PROP("string"),
        "causation_id": _PROP("string"),
        "timestamp_ns": _INT,
        "payload": _PROP("object"),
    },
    ["event_id", "sequence", "topic", "type", "source_node", "agent_id"],
)

REQUEST_ENVELOPE = _obj(
    "RequestEnvelope",
    {
        "schema_version": _INT,
        "request_id": _STR_NE,
        "capability": _STR_NE,
        "agent_id": _STR_NE,
        "device_id": _PROP("string"),
        "task_id": _PROP("string"),
        "step_id": _PROP("string"),
        "run_id": _PROP("string"),
        "input": _PROP("object"),
        "context_version": _PROP("integer", minimum=0),
        "deadline_ns": _PROP("integer"),
        "idempotency_key": _PROP("string"),
    },
    ["request_id", "capability", "agent_id"],
)

RESPONSE_ENVELOPE = _obj(
    "ResponseEnvelope",
    {
        "schema_version": _INT,
        "request_id": _STR_NE,
        "status": _PROP("string", enum=["completed", "failed", "cancelled", "rejected"]),
        "output": _PROP("object"),
        "observations": _PROP("array"),
        "artifacts": _ARR_STR,
        "error": _PROP("object"),
        "metrics": _PROP("object"),
        "event_seq": _PROP("integer", minimum=0),
        "device_id": _PROP("string"),
    },
    ["request_id", "status"],
)

SCHEMAS: Dict[str, Dict[str, Any]] = {
    "agent_identity": AGENT_IDENTITY,
    "persona_state": PERSONA_STATE,
    "intent_state": INTENT_STATE,
    "device_record": DEVICE_RECORD,
    "memory_record": MEMORY_RECORD,
    "task_step": TASK_STEP,
    "task_record": TASK_RECORD,
    "run_attempt": RUN_ATTEMPT,
    "event_envelope": EVENT_ENVELOPE,
    "request_envelope": REQUEST_ENVELOPE,
    "response_envelope": RESPONSE_ENVELOPE,
}

_TYPE_MAP = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def validate(instance: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    """Return a list of human-readable violations; empty list means valid."""
    errors: List[str] = []

    expected = schema.get("type")
    if expected:
        python_type = _TYPE_MAP.get(expected)
        if python_type is None:
            errors.append("{0}: unsupported schema type {1}".format(path, expected))
        elif expected in ("integer", "number") and isinstance(instance, bool):
            errors.append("{0}: expected {1}, got boolean".format(path, expected))
        elif not isinstance(instance, python_type):
            errors.append("{0}: expected {1}, got {2}".format(path, expected, type(instance).__name__))
            return errors

    if "enum" in schema and instance not in schema["enum"]:
        errors.append("{0}: {1!r} not in {2}".format(path, instance, schema["enum"]))

    if "minLength" in schema and isinstance(instance, str) and len(instance) < schema["minLength"]:
        errors.append("{0}: shorter than minLength {1}".format(path, schema["minLength"]))

    if "minimum" in schema and isinstance(instance, (int, float)) and instance < schema["minimum"]:
        errors.append("{0}: below minimum {1}".format(path, schema["minimum"]))

    if "maximum" in schema and isinstance(instance, (int, float)) and instance > schema["maximum"]:
        errors.append("{0}: above maximum {1}".format(path, schema["maximum"]))

    if isinstance(instance, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in instance:
                errors.append("{0}.{1}: required".format(path, name))
        required = set(schema.get("required", []))
        for name, value in instance.items():
            if name in properties:
                # An optional field carrying None is "absent", not a type error.
                if value is None and name not in required:
                    continue
                errors.extend(validate(value, properties[name], "{0}.{1}".format(path, name)))
            elif schema.get("additionalProperties") is False and properties:
                errors.append("{0}.{1}: unexpected property".format(path, name))

    if isinstance(instance, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(instance):
            errors.extend(validate(item, schema["items"], "{0}[{1}]".format(path, index)))

    return errors


def validate_named(name: str, instance: Any) -> List[str]:
    if name not in SCHEMAS:
        raise KeyError("unknown schema: {0}".format(name))
    return validate(instance, SCHEMAS[name])


def schema_version() -> int:
    return SCHEMA_VERSION


def lifecycle_table() -> Dict[str, List[str]]:
    return {state: sorted(targets) for state, targets in LIFECYCLE_TRANSITIONS.items()}


__all__ = ["SCHEMAS", "validate", "validate_named", "schema_version", "lifecycle_table"]
