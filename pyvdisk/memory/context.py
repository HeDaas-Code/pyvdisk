"""上下文编译器：把 Core 状态压成一次推理可用的工作上下文。

设计约束：

* **鸭子类型**。``memory_store`` / ``device_registry`` 由构造参数注入，本模块只
  做属性访问与方法调用，不 import :mod:`pyvdisk.memory.store` 或
  :mod:`pyvdisk.device.registry`，因此测试可以注入轻量替身。
* **缺省不炸**。persona / intent / event provider 缺失时退化为空值，未知设备退化
  为 ``unknown`` body，绝不因为缺一块状态而抛错。
* **版本单调**。``context_version`` 由输入指纹（``json.dumps(sort_keys=True)`` 的
  sha256）决定：同一指纹复用同一版本，新指纹在已有最大版本上 +1。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from itertools import islice
from typing import Any, Callable, Dict, Iterable, List, Optional

#: 未传入 policy 时的默认约束。
DEFAULT_POLICY: Dict[str, Any] = {
    "approval": "auto",
    "max_steps": 100,
    "allow_write": True,
}

#: ``to_prompt_block`` 的固定分段顺序。
PROMPT_SECTIONS = ("身份", "人格", "当前意图", "相关记忆", "可用能力", "约束")

#: 未知设备时的 body 兜底。
UNKNOWN_BODY: Dict[str, Any] = {
    "device_type": "unknown",
    "available_capabilities": [],
}


class ContextError(RuntimeError):
    """上下文编译参数或注入对象不满足契约时抛出。"""


# --- 值归一化 ----------------------------------------------------------------


def _mapping(value: Any, name: str) -> Dict[str, Any]:
    """把 dataclass / dict / ``None`` 归一化成 ``dict``。"""
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        data = to_dict()
        if isinstance(data, dict):
            return dict(data)
    try:
        data = asdict(value)
    except TypeError:
        raise ContextError("{0} 既不是 dict，也不是可序列化的 dataclass: {1!r}".format(
            name, type(value).__name__))
    return dict(data)


def _active(record: Dict[str, Any]) -> bool:
    """复刻 ``MemoryRecord.active``：有效期未闭合且未被取代。"""
    if record.get("active") is not None:
        return bool(record["active"])
    return record.get("valid_to_ns") is None and record.get("superseded_by") is None


def _render(value: Any) -> str:
    """稳定的单值渲染，供 prompt 正文使用。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (list, tuple)):
        rendered = [_render(item) for item in value]
        return "、".join(rendered) if rendered else "（空）"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return str(value)


def _fingerprint(payload: Dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# --- 编译结果 ----------------------------------------------------------------


@dataclass
class CompiledContext:
    """一次 ``compile`` 的不可变快照；设备读取的是它而不是活状态。"""

    agent_id: str
    device_id: Optional[str]
    task_id: Optional[str]
    context_version: int
    identity: Dict[str, Any] = field(default_factory=dict)
    persona: Dict[str, Any] = field(default_factory=dict)
    intent: Optional[Dict[str, Any]] = None
    memories: List[Dict[str, Any]] = field(default_factory=list)
    capabilities: List[str] = field(default_factory=list)
    policy: Dict[str, Any] = field(default_factory=dict)
    recent_events: List[Dict[str, Any]] = field(default_factory=list)
    body_context: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def _section_identity(self) -> List[str]:
        if not self.identity:
            return ["（未设置）"]
        return ["- {0}: {1}".format(k, _render(v)) for k, v in sorted(self.identity.items())]

    def _section_persona(self) -> List[str]:
        if not self.persona:
            return ["（未设置）"]
        return ["- {0}: {1}".format(k, _render(v)) for k, v in sorted(self.persona.items())]

    def _section_intent(self) -> List[str]:
        if not self.intent:
            return ["（未设置）"]
        return ["- {0}: {1}".format(k, _render(v)) for k, v in sorted(self.intent.items())]

    def _section_memories(self) -> List[str]:
        if not self.memories:
            return ["（无）"]
        return ["- [{0}] {1}".format(m.get("type", "unknown"), m.get("content", ""))
                for m in self.memories]

    def _section_capabilities(self) -> List[str]:
        if not self.capabilities:
            return ["（无）"]
        return ["- {0}".format(cap) for cap in self.capabilities]

    def _section_policy(self) -> List[str]:
        if not self.policy:
            return ["（未设置）"]
        return ["- {0}: {1}".format(k, _render(v)) for k, v in sorted(self.policy.items())]

    def to_prompt_block(self) -> str:
        """稳定的中文分段文本，供模型直接消费。"""
        builders = (
            self._section_identity,
            self._section_persona,
            self._section_intent,
            self._section_memories,
            self._section_capabilities,
            self._section_policy,
        )
        lines: List[str] = []
        for heading, build in zip(PROMPT_SECTIONS, builders):
            lines.append("## {0}".format(heading))
            lines.extend(build())
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def token_estimate(self) -> int:
        """粗略 token 数：字符数 // 3。"""
        return max(1, len(self.to_prompt_block()) // 3)


# --- 编译器 ------------------------------------------------------------------


class ContextCompiler:
    """把 identity / persona / intent / memory / device 编成一份上下文快照。"""

    def __init__(
        self,
        memory_store,
        device_registry=None,
        identity_provider: Optional[Callable[[], Any]] = None,
        persona_provider: Optional[Callable[[], Any]] = None,
        intent_provider: Optional[Callable[[], Any]] = None,
        event_provider: Optional[Callable[[int], Iterable[Any]]] = None,
        policy: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.memory_store = memory_store
        self.device_registry = device_registry
        self.identity_provider = identity_provider
        self.persona_provider = persona_provider
        self.intent_provider = intent_provider
        self.event_provider = event_provider
        self.policy = dict(DEFAULT_POLICY)
        if policy:
            self.policy.update(dict(policy))
        self._version = 0
        self._versions: Dict[str, int] = {}

    # -- 版本缓存 ------------------------------------------------------------

    def invalidate(self) -> None:
        """清空指纹→版本缓存；已发出的版本号保持单调，不回退。"""
        self._versions.clear()

    @property
    def version(self) -> int:
        """已经发出的最大 context_version（0 表示还没编译过）。"""
        return self._version

    def _version_for(self, fingerprint: str) -> int:
        known = self._versions.get(fingerprint)
        if known is not None:
            return known
        self._version += 1
        self._versions[fingerprint] = self._version
        return self._version

    # -- 取数 -----------------------------------------------------------------

    def _identity(self, agent_id: str) -> Dict[str, Any]:
        if self.identity_provider is None:
            return {"agent_id": agent_id}
        identity = _mapping(self.identity_provider(), "identity")
        identity.setdefault("agent_id", agent_id)
        return identity

    def _persona(self) -> Dict[str, Any]:
        if self.persona_provider is None:
            return {}
        return _mapping(self.persona_provider(), "persona")

    def _intent(self) -> Optional[Dict[str, Any]]:
        if self.intent_provider is None:
            return None
        value = self.intent_provider()
        if value is None:
            return None
        intent = _mapping(value, "intent")
        return intent or None

    def _device(self, device_id: Optional[str]):
        if not device_id or self.device_registry is None:
            return None
        try:
            return self.device_registry.get(device_id)
        except Exception:  # 设备未注册时 registry 可能直接抛
            return None

    def _cursor(self, device_id: Optional[str]) -> int:
        if not device_id or self.device_registry is None:
            return 0
        cursor = getattr(self.device_registry, "cursor", None)
        if not callable(cursor):
            return 0
        try:
            return int(cursor(device_id))
        except Exception:
            return 0

    def _events(self, cursor: int, event_limit: int) -> List[Dict[str, Any]]:
        if self.event_provider is None or event_limit <= 0:
            return []
        rows = self.event_provider(cursor) or []
        return [_mapping(row, "event") for row in islice(rows, event_limit)]

    def _memories(self, agent_id: str, query: str, memory_limit: int) -> List[Dict[str, Any]]:
        if memory_limit <= 0:
            return []
        rows = self.memory_store.recall(agent_id, query, limit=memory_limit) or []
        out: List[Dict[str, Any]] = []
        for row in rows:
            record = _mapping(row, "memory")
            if not _active(record):
                continue
            out.append(record)
            if len(out) >= memory_limit:
                break
        return out

    # -- 主入口 ---------------------------------------------------------------

    def compile(
        self,
        agent_id: str,
        device_id: Optional[str] = None,
        task_id: Optional[str] = None,
        query: str = "",
        memory_limit: int = 8,
        event_limit: int = 5,
    ) -> CompiledContext:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ContextError("agent_id 必须是非空字符串")
        for name, value in (("memory_limit", memory_limit), ("event_limit", event_limit)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ContextError("{0} 必须是 >= 0 的整数，得到 {1!r}".format(name, value))

        identity = self._identity(agent_id)
        persona = self._persona()
        intent = self._intent()

        device = self._device(device_id)
        if device is None:
            body_context: Dict[str, Any] = {
                "device_type": UNKNOWN_BODY["device_type"],
                "available_capabilities": list(UNKNOWN_BODY["available_capabilities"]),
            }
            capabilities: List[str] = []
        else:
            device_map = _mapping(device, "device")
            capabilities = [str(cap) for cap in (device_map.get("capabilities") or [])]
            body_context = {
                "device_type": device_map.get("device_type") or "generic",
                "available_capabilities": capabilities,
                "platform": device_map.get("platform", ""),
                "lifecycle": device_map.get("lifecycle", ""),
            }

        cursor = self._cursor(device_id)
        recent_events = self._events(cursor, event_limit)
        memories = self._memories(agent_id, query, memory_limit)
        policy = dict(self.policy)

        fingerprint = _fingerprint({
            "agent_id": agent_id,
            "device_id": device_id,
            "task_id": task_id,
            "query": query,
            "memory_limit": memory_limit,
            "event_limit": event_limit,
            "identity": identity,
            "persona": persona,
            "intent": intent,
            "memories": memories,
            "capabilities": capabilities,
            "policy": policy,
            "recent_events": recent_events,
            "body_context": body_context,
        })

        return CompiledContext(
            agent_id=agent_id,
            device_id=device_id,
            task_id=task_id,
            context_version=self._version_for(fingerprint),
            identity=identity,
            persona=persona,
            intent=intent,
            memories=memories,
            capabilities=capabilities,
            policy=policy,
            recent_events=recent_events,
            body_context=body_context,
        )


__all__ = [
    "DEFAULT_POLICY",
    "PROMPT_SECTIONS",
    "UNKNOWN_BODY",
    "ContextError",
    "CompiledContext",
    "ContextCompiler",
]
