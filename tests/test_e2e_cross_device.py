"""P5 cross-device end-to-end fixture.

One Agent Core, two device bodies (desktop / mobile), one continuous identity.
Every case imports the colleague modules it needs at run time and raises
``unittest.SkipTest`` naming the missing module, so this file is runnable
before P0-P4 land and becomes the integration gate afterwards.
"""
from __future__ import annotations

import importlib
import inspect
import unittest

try:  # pytest inserts tests/ on sys.path; `python -m pytest` from root may not.
    from tests import fixtures_agent_core as fx
except ImportError:  # pragma: no cover - direct pytest invocation
    import fixtures_agent_core as fx

_MISSING = object()


# --- import / construction helpers --------------------------------------------


def _load(module_name, *names):
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 - any import failure means "not ready"
        raise unittest.SkipTest(
            "requires %s (%s); module not available yet" % (module_name, type(exc).__name__))
    missing = [name for name in names if not hasattr(module, name)]
    if missing:
        raise unittest.SkipTest(
            "requires %s.%s; not implemented yet" % (module_name, ", ".join(missing)))
    return module


def _core_records():
    return _load("pyvdisk.core.records", "AgentIdentity", "DeviceRecord", "TaskRecord",
                 "TaskStep", "PersonaState", "MemoryRecord")


def _field(obj, name, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _construct(cls, fields):
    """Instantiate cls with only the keyword fields its signature accepts."""
    try:
        params = inspect.signature(cls).parameters
    except (TypeError, ValueError):
        return None
    if not params:
        return None
    accepts_extra = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = {k: v for k, v in fields.items() if k in params or accepts_extra}
    if not kwargs:
        return None
    try:
        return cls(**kwargs)
    except TypeError:
        return None


def _try_candidates(fn, candidates, keyword_names=("record", "item", "event")):
    """Call fn with the first candidate (positional, then by keyword)."""
    for candidate in candidates:
        attempts = [((candidate,), {})]
        for keyword in keyword_names:
            attempts.append(((), {keyword: candidate}))
        for args, kwargs in attempts:
            try:
                return fn(*args, **kwargs)
            except TypeError:
                continue
    return _MISSING


# --- CoreState helpers ---------------------------------------------------------


def _init_identity(state, payload):
    """CoreState.init_identity creates the record from a display name + ids."""
    return state.init_identity(
        payload["display_name"],
        agent_id=payload["agent_id"],
        continuity_id=payload["continuity_id"],
    )


def _save_device(state, payload):
    records = _core_records()
    record = records.DeviceRecord.from_dict(payload)
    for candidate in (record, payload):
        try:
            state.save_device(candidate)
            return
        except TypeError:
            continue
    raise AssertionError("CoreState.save_device rejected DeviceRecord and dict payloads")


def _save_persona(state, persona):
    payload = persona.to_dict() if hasattr(persona, "to_dict") else dict(persona)
    record = _core_records().PersonaState.from_dict(payload)
    names = ("save_persona", "set_persona", "put_persona", "update_persona")
    for name in names:
        fn = getattr(state, name, None)
        if callable(fn):
            result = _try_candidates(fn, [record, payload], ("persona", "record", "state"))
            if result is not _MISSING:
                return result
    raise AssertionError("CoreState exposes none of %s" % ", ".join(names))


def _load_persona(state, agent_id):
    for name in ("load_persona", "get_persona", "read_persona", "persona"):
        fn = getattr(state, name, None)
        if not callable(fn):
            continue
        for args, kwargs in (((), {}), ((agent_id,), {}), ((), {"agent_id": agent_id})):
            try:
                return fn(*args, **kwargs)
            except TypeError:
                continue
    return None


# --- DeviceRegistry helpers ----------------------------------------------------


def _register_devices(registry, payloads):
    records = _core_records()
    for payload in payloads:
        existing = None
        for getter_name in ("get_device", "get", "lookup"):
            getter = getattr(registry, getter_name, None)
            if callable(getter):
                try:
                    existing = getter(payload["device_id"])
                except TypeError:
                    existing = None
                if existing is not None:
                    break
        if existing is not None:
            continue
        registered = False
        for name in ("register", "register_device", "upsert", "add", "put", "save"):
            fn = getattr(registry, name, None)
            if not callable(fn):
                continue
            result = _try_candidates(fn, [records.DeviceRecord.from_dict(payload), payload],
                                     ("device", "record", "item"))
            if result is not _MISSING:
                registered = True
                break
        if not registered:
            raise AssertionError("DeviceRegistry cannot register %s" % payload["device_id"])
        activate = getattr(registry, "activate", None)
        if callable(activate):
            try:
                activate(payload["device_id"])
            except Exception:  # noqa: BLE001 - already active is not an error here
                pass


def _make_resolver(cls, registry):
    attempts = [((), {}), ((registry,), {}), ((), {"registry": registry})]
    for args, kwargs in attempts:
        try:
            resolver = cls(*args, **kwargs)
        except TypeError:
            continue
        register = getattr(resolver, "register", None)
        list_devices = getattr(registry, "list", None)
        if callable(register) and callable(list_devices):
            for device in list_devices():
                for capability in _field(device, "capabilities", []) or []:
                    try:
                        register(capability, _field(device, "device_id"))
                    except Exception:  # noqa: BLE001 - routing is best effort
                        pass
        return resolver
    raise AssertionError("CapabilityResolver could not be constructed from a DeviceRegistry")


def _make_dispatcher(cls, runtime, transport, resolver):
    try:
        params = inspect.signature(cls).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_extra = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if params:
        kwargs = {}
        for canonical, aliases in (
            ("runtime", ("runtime",)),
            ("transport", ("transport", "client")),
            ("resolver", ("resolver", "capabilities")),
        ):
            value = {"runtime": runtime, "transport": transport, "resolver": resolver}[canonical]
            for alias in aliases:
                if alias in params:
                    kwargs[alias] = value
                    break
        if "runtime" in kwargs and "transport" in kwargs and (resolver is None or "resolver" in kwargs):
            try:
                return cls(**kwargs)
            except TypeError:
                pass
        if "runtime" in kwargs and "transport" in kwargs and accepts_extra:
            try:
                return cls(**kwargs)
            except TypeError:
                pass
    for args in ((runtime, transport, resolver), (runtime, transport)):
        try:
            return cls(*args)
        except TypeError:
            continue
    raise AssertionError("Dispatcher could not be constructed from (runtime, transport, resolver)")


# --- TaskRuntime / dispatch helpers -------------------------------------------


def _create_task(runtime, payload):
    records = _core_records()
    steps = [records.TaskStep.from_dict(item) for item in payload["steps"]]
    create = getattr(runtime, "create_task", None)
    if callable(create):
        return create(payload["agent_id"], payload["goal"], steps,
                      priority=payload["priority"], task_id=payload["task_id"])
    record = records.TaskRecord.from_dict(payload)
    for name in ("submit_task", "create", "submit", "add_task", "register_task"):
        fn = getattr(runtime, name, None)
        if not callable(fn):
            continue
        result = _try_candidates(fn, [record, payload], ("task", "record", "item"))
        if result is not _MISSING:
            return result
    raise AssertionError("TaskRuntime exposes no task creation method (create_task/submit_task)")


def _get_task(runtime, store, task_id):
    for holder in (runtime, store):
        for name in ("get_task", "load_task", "find_task", "task"):
            fn = getattr(holder, name, None)
            if not callable(fn):
                continue
            for args, kwargs in (((task_id,), {}), ((), {"task_id": task_id})):
                try:
                    result = fn(*args, **kwargs)
                except TypeError:
                    continue
                if result is not None:
                    return result
    return None


def _dispatch(dispatcher, task_obj, task_id, idempotency_key=None):
    run_all = getattr(dispatcher, "run_until_blocked", None)
    if callable(run_all):
        return run_all(task_id)
    names = ("dispatch_task", "dispatch", "run_task", "run", "execute", "submit")
    for name in names:
        fn = getattr(dispatcher, name, None)
        if not callable(fn):
            continue
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        kwargs = {}
        if idempotency_key is not None:
            if "idempotency_key" in params:
                kwargs["idempotency_key"] = idempotency_key
            elif "request_id" in params:
                kwargs["request_id"] = idempotency_key
        first = next(iter(params.values()), None)
        annotation = getattr(first, "annotation", None)
        prefers_id = annotation is str or annotation == "str"
        candidates = [task_id, task_obj] if prefers_id else [task_obj, task_id]
        candidates = [candidate for candidate in candidates if candidate is not None]
        for candidate in candidates:
            attempts = [((candidate,), dict(kwargs))]
            if "task" in params:
                attempts.append(((), dict(kwargs, task=candidate)))
            for args, call_kwargs in attempts:
                try:
                    return fn(*args, **call_kwargs)
                except TypeError:
                    continue
    raise AssertionError("Dispatcher exposes no dispatch method accepting a task or task id")


def _setup_core():
    state_mod = _load("pyvdisk.core.state", "CoreState")
    registry_mod = _load("pyvdisk.device.registry", "DeviceRegistry")
    disk = fx.FakeDisk()
    state = state_mod.CoreState(disk)
    _init_identity(state, fx.make_identity())
    desktop = fx.make_device(fx.DESKTOP_ID, ("file.read", "screen.read"))
    mobile = fx.make_device(fx.MOBILE_ID, ("speech.speak", "notification.show"))
    _save_device(state, desktop)
    _save_device(state, mobile)
    registry = registry_mod.DeviceRegistry()
    _register_devices(registry, (desktop, mobile))
    return state, registry


def _response_envelope(request, output, ok):
    """Prefer the real ResponseEnvelope; fall back to the local double."""
    try:
        envelopes = importlib.import_module("pyvdisk.protocol.envelopes")
    except Exception:  # noqa: BLE001
        return fx.FakeResponse(request, fx._get(request, "capability"),
                               fx._get(request, "device_id"), output, ok=ok)
    envelope = _construct(envelopes.ResponseEnvelope, {
        "request_id": fx._get(request, "request_id"),
        "agent_id": fx._get(request, "agent_id"),
        "device_id": fx._get(request, "device_id"),
        "task_id": fx._get(request, "task_id"),
        "step_id": fx._get(request, "step_id"),
        "run_id": fx._get(request, "run_id"),
        "capability": fx._get(request, "capability"),
        "status": "completed" if ok else "failed",
        "output": dict(output or {}),
        "observations": [],
        "artifacts": [],
        "error": None if ok else "injected failure",
        "event_seq": 1,
        "schema_version": 1,
        "timestamp_ns": fx.FIXED_NS,
    })
    if envelope is not None:
        return envelope
    return fx.FakeResponse(request, fx._get(request, "capability"),
                           fx._get(request, "device_id"), output, ok=ok)


# --- event helpers -------------------------------------------------------------


def _enqueue(agent, event):
    """Hand one event to a device agent; offline agents must queue, not send."""
    submit = getattr(agent, "submit", None)
    if callable(submit):
        return submit(event)
    queue = getattr(agent, "queue", None)
    if queue is not None and hasattr(queue, "enqueue"):
        return queue.enqueue(event)
    raise AssertionError("device agent exposes neither submit() nor queue")


def _bus_append(bus, topic, event_type, source_node, agent_id, payload, event_id):
    append = getattr(bus, "append", None)
    if callable(append):
        return append(topic, event_type, source_node, agent_id, dict(payload),
                      event_id=event_id)
    raise AssertionError("EventBus exposes no append method")


def _bus_replay(bus):
    read = getattr(bus, "read", None)
    if callable(read):
        for args, kwargs in (((), {}), ((None,), {}), ((), {"after_seq": 0})):
            try:
                return list(read(*args, **kwargs))
            except TypeError:
                continue
    for name in ("history", "events", "list_events", "since", "drain"):
        fn = getattr(bus, name, None)
        if not callable(fn):
            continue
        for args, kwargs in (((), {}), ((0,), {}), ((), {"since_seq": 0}),
                             ((), {"from_sequence": 0}), ((), {"from_seq": 0})):
            try:
                result = fn(*args, **kwargs)
            except TypeError:
                continue
            if result is not None:
                return list(result)
    raise AssertionError("EventBus exposes no replay method")


def _event_content(event):
    if isinstance(event, dict):
        for key in ("payload", "data", "body"):
            if key in event:
                return event[key]
        return event
    for name in ("payload", "data", "body"):
        value = getattr(event, name, None)
        if value is not None:
            return value
    return event


def _event_sequence(event):
    if isinstance(event, dict):
        for key in ("sequence", "seq"):
            if key in event:
                return event[key]
        return None
    for name in ("sequence", "seq"):
        value = getattr(event, name, None)
        if value is not None:
            return value
    return None


# --- memory / context helpers --------------------------------------------------


def _store_memory(store, record):
    for name in ("add", "write", "put", "save", "append", "commit", "record", "store", "insert"):
        fn = getattr(store, name, None)
        if not callable(fn):
            continue
        result = _try_candidates(fn, [record], ("record", "memory", "item", "entry"))
        if result is not _MISSING:
            return result
    raise AssertionError("MemoryStore exposes no write method")


def _make_compiler(cls, store, registry, state):
    try:
        params = inspect.signature(cls).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs = {}
    for aliases, value in (
        (("memory_store", "memory", "store", "memories"), store),
        (("device_registry", "registry", "devices", "device_store"), registry),
    ):
        for alias in aliases:
            if alias in params and alias not in kwargs:
                kwargs[alias] = value
                break
    if state is not None:
        for alias, attr in (("identity_provider", "load_identity"),
                            ("persona_provider", "load_persona"),
                            ("intent_provider", "load_intent")):
            provider = getattr(state, attr, None)
            if alias in params and callable(provider):
                kwargs[alias] = provider
    if kwargs:
        try:
            return cls(**kwargs)
        except TypeError:
            pass
    for args in ((store, registry, state), (store, registry)):
        try:
            return cls(*args)
        except TypeError:
            continue
    raise AssertionError("ContextCompiler could not be constructed from (memory_store, registry, state)")


def _compile_context(compiler, **fields):
    wanted = {k: v for k, v in fields.items() if v is not None}
    for name in ("compile", "compile_context", "build_context", "build", "snapshot", "context"):
        fn = getattr(compiler, name, None)
        if not callable(fn):
            continue
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        kwargs = {k: v for k, v in wanted.items() if k in params}
        try:
            return fn(**kwargs)
        except TypeError:
            pass
        positional = [wanted.get("agent_id"), wanted.get("device_id"), wanted.get("query")]
        for count in (3, 2, 1, 0):
            try:
                return fn(*positional[:count])
            except TypeError:
                continue
    raise AssertionError("ContextCompiler exposes no compile method")


def _recall(context, query):
    recall_fn = getattr(context, "recall", None)
    if callable(recall_fn):
        for args, kwargs in (((query,), {}), ((), {"query": query}), ((), {"text": query})):
            try:
                result = recall_fn(*args, **kwargs)
            except TypeError:
                continue
            if result is not None:
                return list(result)
    if isinstance(context, (list, tuple)):
        return list(context)
    for name in ("memories", "memory", "records", "items"):
        value = context.get(name) if isinstance(context, dict) else getattr(context, name, None)
        if isinstance(value, (list, tuple)):
            return list(value)
    raise AssertionError("compiled context exposes neither recall(query) nor a memories list")


def _memory_content(item):
    if isinstance(item, str):
        return item
    for name in ("content", "text", "value"):
        value = _field(item, name)
        if isinstance(value, str):
            return value
    return repr(item)


def _context_version(context):
    if isinstance(context, dict):
        for key in ("context_version", "version", "state_version", "persona_version"):
            if isinstance(context.get(key), int) and not isinstance(context.get(key), bool):
                return context[key]
    for name in ("context_version", "version", "state_version", "persona_version", "context_revision"):
        value = getattr(context, name, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    raise AssertionError("compiled context exposes no integer context version")


# --- remote device helpers -----------------------------------------------------


def _load_remote_agent():
    errors = []
    for module_name in ("pyvdisk.device.remote", "pyvdisk.device.agent", "pyvdisk.device"):
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s (%s)" % (module_name, type(exc).__name__))
            continue
        if hasattr(module, "RemoteDeviceAgent"):
            return module
        errors.append("%s lacks RemoteDeviceAgent" % module_name)
    raise unittest.SkipTest("requires RemoteDeviceAgent; tried: " + "; ".join(errors))


def _capability_specs(remote_mod, table):
    local_mod = _load("pyvdisk.device.local", "CapabilitySpec")
    spec_cls = local_mod.CapabilitySpec
    specs = []
    for name, entry in table.items():
        if not isinstance(entry, dict):
            continue
        spec = None
        for args, kwargs in (((name, entry["handler"]), {}),
                             ((), {"name": name, "handler": entry["handler"]})):
            try:
                spec = spec_cls(*args, **kwargs)
                break
            except TypeError:
                continue
        if spec is None:
            raise AssertionError("CapabilitySpec could not be built for %s" % name)
        specs.append(spec)
    return specs


def _make_remote_agent(cls, device_id, specs, transport):
    fields = {
        "device_id": device_id,
        "agent_id": fx.AGENT_ID,
        "capabilities": specs,
        "transport": transport,
    }
    try:
        params = inspect.signature(cls).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_extra = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = {k: v for k, v in fields.items() if k in params or accepts_extra}
    if "device_id" in kwargs:
        try:
            return cls(**kwargs)
        except TypeError:
            pass
    for args in ((device_id, specs), (device_id, fx.AGENT_ID, specs),
                 (device_id, fx.AGENT_ID, specs, transport)):
        try:
            return cls(*args)
        except TypeError:
            continue
    raise AssertionError("RemoteDeviceAgent could not be constructed")


def _set_online(agent, online):
    methods = (("reconnect", "go_online", "connect", "mark_online") if online
               else ("go_offline", "set_offline", "disconnect", "mark_offline"))
    for name in methods:
        fn = getattr(agent, name, None)
        if not callable(fn):
            continue
        for args, kwargs in (((online,), {}), ((), {}), ((), {"online": online})):
            try:
                fn(*args, **kwargs)
                return
            except TypeError:
                continue
    for attr in ("online", "connected"):
        try:
            setattr(agent, attr, online)
            return
        except Exception:  # noqa: BLE001 - read-only property
            continue
    raise AssertionError("RemoteDeviceAgent exposes no online/offline control")


def _queue_len(agent):
    for name in ("pending", "outbox", "pending_events", "queue", "pending_queue", "_pending"):
        value = getattr(agent, name, None)
        if isinstance(value, (list, tuple)):
            return len(value)
        try:
            length = len(value)
        except TypeError:
            continue
        return length
    return None


def _record_observation(agent, topic, payload):
    fn = getattr(agent, "record_observation", None)
    if callable(fn):
        fn(topic, dict(payload))
        return
    for name in ("enqueue_event", "queue_event", "enqueue", "queue", "record_event"):
        fn = getattr(agent, name, None)
        if callable(fn):
            result = _try_candidates(fn, [dict(payload)], ("event", "payload"))
            if result is not _MISSING:
                return
    raise AssertionError("RemoteDeviceAgent exposes no record_observation/enqueue method")


def _flush(agent, transport):
    for name in ("flush", "flush_pending", "drain", "sync", "replay_pending", "send_pending"):
        fn = getattr(agent, name, None)
        if not callable(fn):
            continue
        for args, kwargs in (((transport,), {}), ((), {}), ((), {"transport": transport})):
            try:
                return fn(*args, **kwargs)
            except TypeError:
                continue
    raise AssertionError("RemoteDeviceAgent exposes no flush method")


# --- cases ---------------------------------------------------------------------


class IdentitySharedAcrossDevicesTests(unittest.TestCase):
    def test_identity_is_shared_across_devices(self):
        state, registry = _setup_core()
        identity = fx.make_identity()
        loaded = state.load_identity()
        self.assertIsNotNone(loaded)
        self.assertEqual(_field(loaded, "agent_id"), identity["agent_id"])
        self.assertEqual(_field(loaded, "continuity_id"), identity["continuity_id"])

        desktop = state.get_device(fx.DESKTOP_ID)
        mobile = state.get_device(fx.MOBILE_ID)
        self.assertIsNotNone(desktop)
        self.assertIsNotNone(mobile)
        self.assertEqual(_field(desktop, "agent_id"), fx.AGENT_ID)
        self.assertEqual(_field(mobile, "agent_id"), fx.AGENT_ID)
        self.assertEqual(_field(desktop, "agent_id"), _field(mobile, "agent_id"))
        self.assertEqual(_field(desktop, "device_id"), fx.DESKTOP_ID)
        self.assertEqual(_field(mobile, "device_id"), fx.MOBILE_ID)

        listed = {_field(device, "device_id"): device for device in state.list_devices()}
        self.assertEqual(sorted(listed), sorted([fx.DESKTOP_ID, fx.MOBILE_ID]))
        self.assertEqual(_field(listed[fx.MOBILE_ID], "agent_id"), fx.AGENT_ID)
        # Identity is the same object read again, not a per-device copy.
        self.assertEqual(_field(state.load_identity(), "continuity_id"), identity["continuity_id"])
        registered = registry.get(fx.DESKTOP_ID)
        self.assertEqual(_field(registered, "agent_id"), fx.AGENT_ID)
        self.assertEqual(_field(registered, "lifecycle"), "active")


class CrossDeviceTaskTests(unittest.TestCase):
    def test_cross_device_task_completes(self):
        _state, registry = _setup_core()
        tasks_mod = _load("pyvdisk.runtime.tasks", "TaskRuntime", "InMemoryTaskStore")
        dispatch_mod = _load("pyvdisk.runtime.dispatch", "Dispatcher", "CapabilityResolver")
        store = tasks_mod.InMemoryTaskStore()
        runtime = tasks_mod.TaskRuntime(store)
        payload = fx.make_task(fx.AGENT_ID, [
            {"step_id": "read-report", "capability": "file.read",
             "target_device": fx.DESKTOP_ID, "input": {"path": "/reports/q4.md"}},
            {"step_id": "speak-summary", "capability": "speech.speak",
             "target_device": fx.MOBILE_ID, "input": {"text": "Q4 收入环比增长 12%"},
             "depends_on": ["read-report"]},
        ])
        created = _create_task(runtime, payload)
        task_id = _field(created, "task_id", payload["task_id"])
        self.assertEqual(task_id, "task-e2e-001")

        transport = fx.FakeTransport(
            outputs={"file.read": {"text": fx.DESKTOP_REPORT_TEXT},
                     "speech.speak": {"spoken": "Q4 收入环比增长 12%"}},
            response_factory=_response_envelope)
        resolver = _make_resolver(dispatch_mod.CapabilityResolver, registry)
        dispatcher = _make_dispatcher(dispatch_mod.Dispatcher, runtime, transport, resolver)

        task_obj = _get_task(runtime, store, task_id)
        _dispatch(dispatcher, task_obj, task_id)

        task = _get_task(runtime, store, task_id)
        self.assertIsNotNone(task)
        self.assertEqual(_field(task, "status"), "completed")
        step_status = {_field(s, "step_id"): _field(s, "status") for s in _field(task, "steps", [])}
        self.assertEqual(step_status["read-report"], "succeeded")
        self.assertEqual(step_status["speak-summary"], "succeeded")
        self.assertEqual(transport.count(), 2)
        self.assertEqual(transport.count("file.read"), 1)
        self.assertEqual(transport.count("speech.speak"), 1)
        self.assertEqual(transport.count("file.read", fx.DESKTOP_ID), 1)
        self.assertEqual(transport.count("speech.speak", fx.MOBILE_ID), 1)
        self.assertEqual(transport.count("file.read", fx.MOBILE_ID), 0)
        self.assertEqual(transport.count("speech.speak", fx.DESKTOP_ID), 0)


class IdempotentDispatchTests(unittest.TestCase):
    def test_duplicate_request_does_not_reexecute(self):
        _state, registry = _setup_core()
        tasks_mod = _load("pyvdisk.runtime.tasks", "TaskRuntime", "InMemoryTaskStore")
        dispatch_mod = _load("pyvdisk.runtime.dispatch", "Dispatcher", "CapabilityResolver")
        store = tasks_mod.InMemoryTaskStore()
        runtime = tasks_mod.TaskRuntime(store)
        payload = fx.make_task(fx.AGENT_ID, [
            {"step_id": "read-report", "capability": "file.read",
             "target_device": fx.DESKTOP_ID,
             "input": {"path": "/reports/q4.md", "idempotency_key": "idem-dup-001"}},
        ], task_id="task-idem-001")
        created = _create_task(runtime, payload)
        task_id = _field(created, "task_id", payload["task_id"])

        transport = fx.FakeTransport(
            outputs={"file.read": {"text": fx.DESKTOP_REPORT_TEXT}},
            response_factory=_response_envelope)
        resolver = _make_resolver(dispatch_mod.CapabilityResolver, registry)
        dispatcher = _make_dispatcher(dispatch_mod.Dispatcher, runtime, transport, resolver)
        first = dispatcher.dispatch_step(task_id, "read-report")
        self.assertEqual(first.steps_executed, 1)
        self.assertEqual(transport.count("file.read"), 1)
        first_task = _get_task(runtime, store, task_id)
        self.assertEqual(_field(first_task, "status"), "completed")

        runs = runtime.runs(task_id)
        self.assertEqual(len(runs), 1)
        idempotency_key = _field(runs[0], "idempotency_key")
        self.assertTrue(idempotency_key)
        replayed = runtime.begin_step(task_id, "read-report",
                                      device_id=fx.DESKTOP_ID,
                                      idempotency_key=idempotency_key)
        self.assertEqual(_field(replayed, "status"), "succeeded")
        self.assertEqual(_field(replayed, "run_id"), _field(runs[0], "run_id"))
        self.assertEqual(transport.count("file.read"), 1,
                         "replayed idempotency key re-executed file.read")

        second = dispatcher.dispatch_step(task_id, "read-report")
        self.assertEqual(second.steps_executed, 0)
        self.assertEqual(transport.count("file.read"), 1, "duplicate dispatch re-executed file.read")
        self.assertEqual(transport.count(), 1)
        second_task = _get_task(runtime, store, task_id)
        self.assertEqual(_field(second_task, "status"), "completed")


class EventReplayTests(unittest.TestCase):
    def test_event_replay_reconstructs_history(self):
        events_mod = _load("pyvdisk.core.events", "EventBus")
        bus = events_mod.EventBus()
        payloads = [
            {"seq": 1, "kind": "observation", "value": "desktop.file.read done"},
            {"seq": 2, "kind": "task", "value": "step read-report succeeded"},
            {"seq": 3, "kind": "task", "value": "step speak-summary succeeded"},
            {"seq": 4, "kind": "task", "value": "task completed"},
            {"seq": 5, "kind": "observation", "value": "mobile.spoken"},
        ]
        for index, payload in enumerate(payloads, 1):
            _bus_append(bus, "device/observation", "observation.recorded",
                        fx.DESKTOP_ID, fx.AGENT_ID, payload,
                        "evt-%03d" % index)

        replayed = _bus_replay(bus)
        self.assertEqual(len(replayed), len(payloads))
        self.assertEqual([_event_content(item) for item in replayed], payloads)

        sequences = [_event_sequence(item) for item in replayed]
        if all(sequence is not None for sequence in sequences):
            self.assertEqual(sequences, [1, 2, 3, 4, 5], "replay lost sequence order")

        ids = [_field(item, "event_id") for item in replayed]
        if all(ids):
            self.assertEqual(ids, ["evt-001", "evt-002", "evt-003", "evt-004", "evt-005"])


class CrossDeviceMemoryTests(unittest.TestCase):
    def test_memory_written_on_phone_visible_from_desktop(self):
        state, registry = _setup_core()
        records = _core_records()
        memory_mod = _load("pyvdisk.memory.store", "MemoryStore")
        context_mod = _load("pyvdisk.memory.context", "ContextCompiler")
        store = memory_mod.MemoryStore()
        record = records.MemoryRecord(
            agent_id=fx.AGENT_ID,
            memory_id="mem-phone-001",
            type="semantic",
            subject="user",
            predicate="prefers",
            object="compact_tables",
            content="用户在手机上备注：周五之前把 Q4 报告发给财务。",
            source_event="evt-phone-001",
            source_device=fx.MOBILE_ID,
        )
        record.validate()
        _store_memory(store, record)

        compiler = _make_compiler(context_mod.ContextCompiler, store, registry, state)
        context = _compile_context(compiler, agent_id=fx.AGENT_ID,
                                   device_id=fx.DESKTOP_ID, query="Q4 报告")
        hits = _recall(context, "Q4 报告")
        matching = [hit for hit in hits if "Q4 报告" in _memory_content(hit)]
        self.assertTrue(matching, "desktop context did not recall the phone-sourced memory")
        self.assertTrue(any("周五之前" in _memory_content(hit) for hit in matching))

        ids = [_field(hit, "memory_id") for hit in matching]
        if all(ids):
            self.assertEqual(ids, ["mem-phone-001"])
        sources = {_field(hit, "source_device") for hit in matching}
        if None not in sources:
            self.assertEqual(sources, {fx.MOBILE_ID})


class DeviceReconnectTests(unittest.TestCase):
    def test_device_offline_then_reconnect(self):
        _state, _registry = _setup_core()
        remote_mod = _load_remote_agent()
        transport = fx.FakeTransport()
        agent = remote_mod.RemoteDeviceAgent(
            fx.MOBILE_ID, fx.AGENT_ID, ["speech.speak"], transport)

        agent.connect()
        _set_online(agent, False)
        self.assertFalse(agent.online)
        _record_observation(agent, "device/observation",
                            {"note": "手机离线观测", "device_id": fx.MOBILE_ID})
        queued_before = _queue_len(agent)
        if queued_before is not None:
            self.assertEqual(queued_before, 1)
        self.assertEqual(len(transport.sent), 0,
                         "offline agent must not send on the transport directly")

        _set_online(agent, True)
        flushed = _flush(agent, transport)
        self.assertEqual(flushed, 1)
        queued_after = _queue_len(agent)
        if queued_after is not None:
            self.assertEqual(queued_after, 0, "flush left events in the pending queue")

        self.assertEqual(len(transport.sent), 1)
        sent = transport.sent[-1]
        self.assertEqual(_field(sent, "topic"), "device/observation")
        self.assertEqual(_field(sent, "device_id"), fx.MOBILE_ID)
        self.assertEqual(_field(sent, "payload"), {"note": "手机离线观测", "device_id": fx.MOBILE_ID})
        self.assertEqual(_field(sent, "sequence"), 1)


class ContextVersionTests(unittest.TestCase):
    def test_context_version_increments_on_state_change(self):
        state, registry = _setup_core()
        records = _core_records()
        memory_mod = _load("pyvdisk.memory.store", "MemoryStore")
        context_mod = _load("pyvdisk.memory.context", "ContextCompiler")
        store = memory_mod.MemoryStore()
        persona = records.PersonaState.from_dict(fx.make_persona())
        _save_persona(state, persona)

        compiler = _make_compiler(context_mod.ContextCompiler, store, registry, state)
        first = _compile_context(compiler, agent_id=fx.AGENT_ID,
                                 device_id=fx.DESKTOP_ID, query="")
        version_before = _context_version(first)

        current = _load_persona(state, fx.AGENT_ID)
        if current is None:
            current = persona
        elif isinstance(current, dict):
            current = records.PersonaState.from_dict(current)
        bumped = current.bump("evt-persona-002", detail_level="low")
        self.assertEqual(bumped.version, 2)
        self.assertEqual(bumped.detail_level, "low")
        _save_persona(state, bumped)

        second = _compile_context(compiler, agent_id=fx.AGENT_ID,
                                  device_id=fx.DESKTOP_ID, query="")
        version_after = _context_version(second)
        self.assertEqual(version_after, version_before + 1,
                         "context version did not advance after the persona change")


if __name__ == "__main__":
    unittest.main()
