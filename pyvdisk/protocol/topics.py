"""Logical topic table and per-topic QoS for the Agent Core wire protocol.

Logical names are what code refers to; paths are what goes on the bus. Per-device
topics carry a ``{device_id}`` placeholder that :func:`topics_for_device` fills in.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

__all__ = [
    "QoS",
    "TOPICS",
    "TOPIC_QOS",
    "TOPIC_NAMES",
    "topic_for",
    "qos_for",
    "topics_for_device",
]

_DEVICE_PLACEHOLDER = "{device_id}"


@dataclass(frozen=True)
class QoS:
    """Delivery guarantees for one logical topic.

    ``reliable``   broker acknowledges / retries, no silent loss.
    ``durable``    survives broker restart (persisted).
    ``ordered``    per-publisher order is preserved.
    ``replayable`` late subscribers can read history.
    ``bounded``    queue is capped at ``max_queue``; overflow drops the oldest.
    """

    reliable: bool = False
    durable: bool = False
    ordered: bool = False
    replayable: bool = False
    bounded: bool = False
    max_queue: Optional[int] = None

    def __post_init__(self) -> None:
        if self.max_queue is not None and (
                not isinstance(self.max_queue, int) or self.max_queue < 1):
            raise ValueError("max_queue must be a positive int or None")

    @property
    def best_effort(self) -> bool:
        return not self.reliable


TOPICS: Dict[str, str] = {
    "agent_events": "/agent/events",
    "task_progress": "/agent/task/progress",
    "device_status": "/device/status",
    "memory_observations": "/memory/observations",
    "memory_writes": "/memory/writes",
    "audit": "/agent/audit",
    "device_screen": "/device/{device_id}/screen",
    "device_voice": "/device/{device_id}/voice",
    "robot_pose": "/robot/{device_id}/pose",
}

_DURABLE_STREAM = QoS(reliable=True, durable=True, ordered=True, replayable=True)
_REPLAYABLE_STREAM = QoS(reliable=True, durable=False, ordered=True, replayable=True)
_BEST_EFFORT_LATEST = QoS(reliable=False, durable=False, ordered=False,
                           replayable=False, bounded=True, max_queue=4)

TOPIC_QOS: Dict[str, QoS] = {
    # Durable, replayable streams: losing one breaks reconstruction after restart.
    "agent_events": _DURABLE_STREAM,
    "memory_writes": _DURABLE_STREAM,
    "audit": _DURABLE_STREAM,
    # Progress is replayable but recomputable, so it is not persisted.
    "task_progress": _REPLAYABLE_STREAM,
    # Status is a sampled signal: best effort, keep the newest few only.
    "device_status": QoS(reliable=False, durable=False, ordered=False,
                         replayable=False, bounded=True, max_queue=8),
    # Observations are useful but not authoritative; ordered, not replayable.
    "memory_observations": QoS(reliable=True, durable=False, ordered=True,
                               replayable=False, bounded=True, max_queue=64),
    # High-rate sensor streams: best effort, drop stale frames.
    "device_screen": _BEST_EFFORT_LATEST,
    "device_voice": QoS(reliable=False, durable=False, ordered=True,
                        replayable=False, bounded=True, max_queue=8),
    "robot_pose": _BEST_EFFORT_LATEST,
}

TOPIC_NAMES = tuple(TOPICS)


def topic_for(name: str) -> str:
    """Bus path for a logical topic name; ``KeyError`` when unknown."""
    try:
        return TOPICS[name]
    except KeyError:
        raise KeyError("unknown topic: {0!r}".format(name)) from None


def qos_for(name: str) -> QoS:
    """QoS contract for a logical topic name; ``KeyError`` when unknown."""
    try:
        return TOPIC_QOS[name]
    except KeyError:
        raise KeyError("unknown topic: {0!r}".format(name)) from None


def topics_for_device(device_id: str) -> Dict[str, str]:
    """Every topic with ``{device_id}`` substituted for one concrete device."""
    if not isinstance(device_id, str) or device_id.strip() == "":
        raise ValueError("device_id must be a non-empty string")
    if "/" in device_id or any(ch.isspace() for ch in device_id):
        raise ValueError("device_id must not contain '/' or whitespace: {0!r}".format(device_id))
    return {name: path.replace(_DEVICE_PLACEHOLDER, device_id)
            for name, path in TOPICS.items()}
