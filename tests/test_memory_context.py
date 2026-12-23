"""``pyvdisk.memory.context`` 的契约测试：编译、版本、兜底与渲染。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from pyvdisk.core.records import (
    AgentIdentity,
    DeviceRecord,
    IntentState,
    MemoryRecord,
    PersonaState,
)
from pyvdisk.memory.context import (
    DEFAULT_POLICY,
    PROMPT_SECTIONS,
    CompiledContext,
    ContextCompiler,
    ContextError,
)

RUNNING_AGENT = "agent.echo"
DEVICE_ID = "device.desktop.main"


# --- 依赖注入替身 ------------------------------------------------------------
# context.py 只做鸭子类型调用；这里用本地替身，避免依赖同事的文件。


class StubRegistry:
    """DeviceRegistry 的最小替身：get / list / cursor。"""

    def __init__(self, devices=None, cursors=None):
        self._devices = {d.device_id: d for d in (devices or [])}
        self._cursors = dict(cursors or {})

    def get(self, device_id):
        return self._devices.get(device_id)

    def list(self, agent_id=None, lifecycle=None):
        rows = list(self._devices.values())
        if agent_id is not None:
            rows = [d for d in rows if d.agent_id == agent_id]
        if lifecycle is not None:
            rows = [d for d in rows if d.lifecycle == lifecycle]
        return rows

    def cursor(self, device_id):
        return int(self._cursors.get(device_id, 0))


def _real_store_class():
    """存在真实 MemoryStore 就用它，否则退化为本地 stub。"""
    path = Path(__file__).resolve().parents[1] / "pyvdisk" / "memory" / "store.py"
    if path.is_file():
        # Import as a package module: the real store uses relative imports.
        try:
            from pyvdisk.memory.store import MemoryStore as _Store
            return _Store
        except Exception:
            pass
        sys.path.insert(0, str(path.parents[2]))
        try:
            module = importlib.import_module("pyvdisk.memory.store")
            return module.MemoryStore
        except Exception:
            sys.path.pop(0)

    class StubStore:
        def __init__(self):
            self._rows = []

        def commit(self, record):
            self._rows.append(record)
            return record

        def list(self, agent_id=None, type_=None, active_only=True):
            return [r for r in self._rows
                    if (agent_id is None or r.agent_id == agent_id)
                    and (type_ is None or r.type == type_)
                    and (r.active if active_only else True)]

        def recall(self, agent_id, query="", limit=10, type_=None):
            return self.list(agent_id=agent_id, type_=type_)[:limit]

        def history(self, subject, predicate):
            return [r for r in self._rows
                    if r.subject == subject and r.predicate == predicate]

        def stats(self, agent_id=None):
            rows = self.list(agent_id=agent_id, active_only=False)
            return {"total": len(rows), "active": sum(1 for r in rows if r.active)}

    return StubStore


MemoryStore = _real_store_class()


def _memory(index: int, agent_id: str = RUNNING_AGENT, type_: str = "semantic") -> MemoryRecord:
    return MemoryRecord(
        agent_id=agent_id,
        type=type_,
        # 每条记忆用独立 subject，避免 (subject, predicate) 冲突被 newest_wins 闭包。
        subject="user.{0}".format(index),
        predicate="prefers",
        object="option-{0}".format(index),
        content="偏好记录 {0} 号内容".format(index),
        valid_from_ns=1_000 + index,
        created_at_ns=1_000 + index,
        updated_at_ns=1_000 + index,
    )


# Core 状态对象是长期持有的单例，provider 每次返回同一个对象（含稳定的时间戳）；
# 若每次新建，created_at_ns 会变，输入指纹随之变化，版本就不稳定了。
_IDENTITY = AgentIdentity.create("Echo", agent_id=RUNNING_AGENT)
_PERSONA = PersonaState(agent_id=RUNNING_AGENT, language="zh-CN", style="direct")
_INTENT = IntentState(agent_id=RUNNING_AGENT, goal="读取桌面报告并摘要", task_id="task-001")


def _identity() -> AgentIdentity:
    return _IDENTITY


def _persona() -> PersonaState:
    return _PERSONA


def _intent() -> IntentState:
    return _INTENT


def _device() -> DeviceRecord:
    return DeviceRecord(
        device_id=DEVICE_ID,
        agent_id=RUNNING_AGENT,
        device_type="desktop",
        platform="linux",
        lifecycle="active",
        capabilities=["file.read", "shell.exec"],
    )


def _events(_cursor: int):
    return [
        {"event_id": "evt-2", "type": "memory.committed", "sequence": 2},
        {"event_id": "evt-1", "type": "device.heartbeat", "sequence": 1},
        {"event_id": "evt-0", "type": "device.registered", "sequence": 0},
    ]


def _store_with(count: int = 0):
    store = MemoryStore()
    for index in range(count):
        store.commit(_memory(index))
    return store


def _compiler(store=None, **kwargs):
    kwargs.setdefault("device_registry", StubRegistry([_device()], {DEVICE_ID: 3}))
    kwargs.setdefault("identity_provider", _identity)
    kwargs.setdefault("persona_provider", _persona)
    kwargs.setdefault("intent_provider", _intent)
    kwargs.setdefault("event_provider", _events)
    return ContextCompiler(store if store is not None else _store_with(3), **kwargs)


# --- 完整编译 ----------------------------------------------------------------


def test_full_compile_carries_every_state_block():
    context = _compiler().compile(
        RUNNING_AGENT, device_id=DEVICE_ID, task_id="task-001", query="偏好", memory_limit=5)

    assert isinstance(context, CompiledContext)
    assert context.agent_id == RUNNING_AGENT
    assert context.device_id == DEVICE_ID
    assert context.task_id == "task-001"
    assert context.context_version >= 1

    assert context.identity["display_name"] == "Echo"
    assert context.identity["continuity_id"].startswith("continuity-")
    assert context.persona["style"] == "direct"
    assert context.intent["goal"] == "读取桌面报告并摘要"
    assert context.memories
    assert all(m["agent_id"] == RUNNING_AGENT for m in context.memories)
    assert context.capabilities == ["file.read", "shell.exec"]
    assert context.body_context["device_type"] == "desktop"
    assert context.body_context["available_capabilities"] == ["file.read", "shell.exec"]
    assert [e["event_id"] for e in context.recent_events] == ["evt-2", "evt-1", "evt-0"]
    assert context.policy == DEFAULT_POLICY


def test_to_dict_round_trips_all_fields():
    context = _compiler().compile(RUNNING_AGENT, device_id=DEVICE_ID)
    data = context.to_dict()
    assert set(data) == {
        "agent_id", "device_id", "task_id", "context_version", "identity", "persona",
        "intent", "memories", "capabilities", "policy", "recent_events", "body_context",
    }


def test_identity_provider_absent_falls_back_to_agent_id():
    compiler = ContextCompiler(_store_with(0), event_provider=_events)
    context = compiler.compile(RUNNING_AGENT)
    assert context.identity == {"agent_id": RUNNING_AGENT}


# --- 缺省兜底 ----------------------------------------------------------------


def test_missing_persona_and_intent_do_not_raise():
    compiler = ContextCompiler(_store_with(1), device_registry=StubRegistry([_device()]))
    context = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID)

    assert context.persona == {}
    assert context.intent is None
    assert context.recent_events == []
    assert "（未设置）" in context.to_prompt_block()


def test_intent_provider_returning_none_is_tolerated():
    compiler = _compiler(intent_provider=lambda: None)
    assert compiler.compile(RUNNING_AGENT).intent is None


def test_unknown_device_body_context_falls_back():
    compiler = _compiler()
    context = compiler.compile(RUNNING_AGENT, device_id="device.not-registered")

    assert context.body_context == {"device_type": "unknown", "available_capabilities": []}
    assert context.capabilities == []
    # 设备未注册时 cursor 取不到，事件列表仍走 provider。
    assert context.recent_events


def test_no_device_id_means_unknown_body_without_cursor_events():
    context = _compiler().compile(RUNNING_AGENT)
    assert context.body_context["device_type"] == "unknown"
    assert context.capabilities == []


def test_compile_rejects_bad_arguments():
    compiler = _compiler()
    with pytest.raises(ContextError):
        compiler.compile("")
    with pytest.raises(ContextError):
        compiler.compile(RUNNING_AGENT, memory_limit=-1)
    with pytest.raises(ContextError):
        compiler.compile(RUNNING_AGENT, event_limit="5")


# --- 版本单调 ----------------------------------------------------------------


def test_same_input_keeps_same_version():
    compiler = _compiler()
    first = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID, query="偏好")
    second = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID, query="偏好")

    assert first.context_version == second.context_version == 1
    assert compiler.version == 1


def test_changed_input_increments_version():
    compiler = _compiler()
    base = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID)

    other_device = compiler.compile(RUNNING_AGENT, device_id="device.other")
    other_query = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID, query="偏好")

    assert other_device.context_version > base.context_version
    assert other_query.context_version > other_device.context_version
    assert compiler.version == other_query.context_version

    # 指纹命中时回到已发版本，不再自增。
    assert compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID).context_version == base.context_version


def test_invalidate_keeps_version_monotonic():
    compiler = _compiler()
    first = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID)
    compiler.invalidate()
    second = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID)

    assert second.context_version > first.context_version
    assert compiler.version == second.context_version


def test_new_memory_changes_version():
    store = _store_with(1)
    compiler = _compiler(store=store)
    before = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID)
    store.commit(_memory(9))
    after = compiler.compile(RUNNING_AGENT, device_id=DEVICE_ID)
    assert after.context_version > before.context_version


# --- policy ------------------------------------------------------------------


def test_policy_defaults_when_not_supplied():
    context = _compiler().compile(RUNNING_AGENT)
    assert context.policy == {"approval": "auto", "max_steps": 100, "allow_write": True}


def test_policy_merge_and_override():
    compiler = _compiler(policy={"max_steps": 5, "approval": "manual"})
    context = compiler.compile(RUNNING_AGENT)

    assert context.policy == {"approval": "manual", "max_steps": 5, "allow_write": True}
    # 默认常量不能被调用方改写。
    assert DEFAULT_POLICY == {"approval": "auto", "max_steps": 100, "allow_write": True}
    assert "- max_steps: 5" in context.to_prompt_block()


# --- prompt 渲染 -------------------------------------------------------------


def test_prompt_block_has_six_sections_and_renders_memories():
    context = _compiler().compile(RUNNING_AGENT, device_id=DEVICE_ID, query="偏好", memory_limit=2)
    block = context.to_prompt_block()

    for heading in ("## 身份", "## 人格", "## 当前意图", "## 相关记忆", "## 可用能力", "## 约束"):
        assert heading in block
    for name in PROMPT_SECTIONS:
        assert "## {0}".format(name) in block

    assert block.index("## 身份") < block.index("## 人格") < block.index("## 当前意图")
    assert block.count("## ") == 6

    for memory in context.memories:
        assert "- [{0}] {1}".format(memory["type"], memory["content"]) in block
    assert "- file.read" in block
    assert "- approval: auto" in block


def test_token_estimate_positive_and_tracks_block_length():
    context = _compiler().compile(RUNNING_AGENT, device_id=DEVICE_ID)
    estimate = context.token_estimate()
    assert estimate > 0
    assert estimate == max(1, len(context.to_prompt_block()) // 3)


# --- 记忆配额 ----------------------------------------------------------------


def test_memories_respect_memory_limit():
    store = _store_with(5)
    compiler = _compiler(store=store)

    limited = compiler.compile(RUNNING_AGENT, memory_limit=2)
    assert len(limited.memories) == 2

    unlimited_ish = compiler.compile(RUNNING_AGENT, memory_limit=10)
    assert len(unlimited_ish.memories) == 5

    assert compiler.compile(RUNNING_AGENT, memory_limit=0).memories == []


def test_inactive_memories_are_dropped():
    store = _store_with(0)
    keep = _memory(1)
    drop = _memory(2)
    store.commit(keep)
    store.commit(drop)
    store.expire(drop.memory_id)

    context = _compiler(store=store).compile(RUNNING_AGENT, memory_limit=5)
    assert [m["memory_id"] for m in context.memories] == [keep.memory_id]


def test_context_does_not_import_sibling_modules():
    source = (Path(__file__).resolve().parents[1]
              / "pyvdisk" / "memory" / "context.py").read_text(encoding="utf-8")
    assert "from .store import" not in source
    assert "import pyvdisk.memory.store" not in source
    assert "from ..device.registry import" not in source
