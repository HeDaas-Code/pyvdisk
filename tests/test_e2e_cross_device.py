"""Cross-device scenarios against the installed Agent Core interfaces."""
import unittest

from pyvdisk.agent import AgentCore
from pyvdisk.agent_backends import InMemoryBackend
from pyvdisk.core.events import EventBus
from pyvdisk.device.remote import RemoteDeviceAgent
from pyvdisk.device.transport import LoopbackTransport
from pyvdisk.protocol.envelopes import EventEnvelope

if __package__:
    from tests.fixtures_agent_core import AGENT_ID, CONTINUITY_ID, DESKTOP_ID, MOBILE_ID, DevicePair
else:
    from fixtures_agent_core import AGENT_ID, CONTINUITY_ID, DESKTOP_ID, MOBILE_ID, DevicePair


class CoreCase(unittest.TestCase):
    def setUp(self):
        self.core = AgentCore.open(backend=InMemoryBackend(), agent_id=AGENT_ID,
                                   display_name="Echo", continuity_id=CONTINUITY_ID)
        self.addCleanup(self.core.close)
        self.pair = DevicePair(self.core)


class IdentitySharedAcrossDevicesTests(CoreCase):
    def test_identity_is_shared_across_devices(self):
        self.assertEqual(self.core.identity.agent_id, AGENT_ID)
        self.assertEqual(self.core.identity.continuity_id, CONTINUITY_ID)
        devices = self.core.state.list_devices()
        self.assertEqual({d.device_id for d in devices}, {DESKTOP_ID, MOBILE_ID})
        for device_id in (DESKTOP_ID, MOBILE_ID):
            registered = self.core.devices.get(device_id)
            saved = self.core.state.get_device(device_id)
            self.assertEqual(saved.device_id, device_id)
            self.assertEqual(saved.agent_id, AGENT_ID)
            self.assertEqual(registered.agent_id, saved.agent_id)
            self.assertEqual(registered.lifecycle, "active")
        self.assertEqual(self.core.state.load_identity().continuity_id, CONTINUITY_ID)


class CrossDeviceTaskTests(CoreCase):
    def test_cross_device_task_completes(self):
        tasks = self.core.tasks
        task = tasks.create("读取桌面报告并给出摘要", [
            {"step_id": "read-report", "capability": "file.read",
             "target_device": DESKTOP_ID, "input": {"path": "/reports/q4.md"}},
            {"step_id": "speak-summary", "capability": "speech.speak",
             "target_device": MOBILE_ID, "input": {"text": "Q4 收入环比增长 12%"},
             "depends_on": ["read-report"]},
        ], task_id="task-e2e-001")
        self.assertEqual(task.task_id, "task-e2e-001")
        result = tasks.run(task.task_id, transport=self.pair)
        self.assertEqual(result.status, "completed")
        saved = tasks.get(task.task_id)
        self.assertEqual(saved.status, "completed")
        self.assertEqual({s.step_id: s.status for s in saved.steps},
                         {"read-report": "succeeded", "speak-summary": "succeeded"})
        self.assertEqual(self.pair.calls, [
            (DESKTOP_ID, "file.read", "/reports/q4.md"),
            (MOBILE_ID, "speech.speak", "Q4 收入环比增长 12%"),
        ])


class IdempotentDispatchTests(CoreCase):
    def test_duplicate_request_does_not_reexecute(self):
        tasks = self.core.tasks
        task = tasks.create("读取桌面报告", [
            {"step_id": "read-report", "capability": "file.read",
             "target_device": DESKTOP_ID, "input": {"path": "/reports/q4.md"}},
        ], task_id="task-idem-001")
        first = tasks.run(task.task_id, transport=self.pair)
        self.assertEqual(first.steps_executed, 1)
        self.assertEqual(tasks.get(task.task_id).status, "completed")
        runs = self.core.state.list_runs(task.task_id)
        self.assertEqual(len(runs), 1)
        self.assertTrue(runs[0].idempotency_key)
        replayed = tasks.begin_step(task.task_id, "read-report",
                                    idempotency_key=runs[0].idempotency_key)
        self.assertEqual(replayed.status, "succeeded")
        self.assertEqual(replayed.run_id, runs[0].run_id)
        self.assertEqual(len(self.pair.calls), 1)

        second = tasks.run(task.task_id, transport=self.pair)
        self.assertEqual(second.steps_executed, 0)
        self.assertEqual(tasks.get(task.task_id).status, "completed")
        self.assertEqual(self.pair.calls, [(DESKTOP_ID, "file.read", "/reports/q4.md")])


class EventReplayTests(unittest.TestCase):
    def test_event_replay_reconstructs_history(self):
        backend = InMemoryBackend()
        bus = EventBus(backend)
        topic = "device/observation"
        payloads = [
            {"seq": 1, "kind": "observation", "value": "desktop.file.read done"},
            {"seq": 2, "kind": "task", "value": "step read-report succeeded"},
            {"seq": 3, "kind": "task", "value": "step speak-summary succeeded"},
            {"seq": 4, "kind": "task", "value": "task completed"},
            {"seq": 5, "kind": "observation", "value": "mobile.spoken"},
        ]
        for index, payload in enumerate(payloads, 1):
            bus.append(topic, "observation.recorded", DESKTOP_ID, AGENT_ID, payload,
                       event_id="evt-%03d" % index)

        replayed = []
        self.assertEqual(EventBus(backend).replay(topic, replayed.append), len(payloads))
        self.assertEqual([e.payload for e in replayed], payloads)
        self.assertEqual([e.sequence for e in replayed], [1, 2, 3, 4, 5])
        self.assertEqual([e.event_id for e in replayed],
                         ["evt-001", "evt-002", "evt-003", "evt-004", "evt-005"])


class CrossDeviceMemoryTests(CoreCase):
    def test_memory_written_on_phone_visible_from_desktop(self):
        event = self.core.events.append("device/observation", "note", device_id=MOBILE_ID)
        self.core.memory.remember(
            "user", "prefers", "compact_tables", "用户在手机上备注：周五之前把 Q4 报告发给财务。",
            memory_id="mem-phone-001", source_device=MOBILE_ID, source_event=event.event_id,
        )
        ctx = self.core.context.compile(device_id=DESKTOP_ID, query="Q4 报告")
        self.assertEqual([m["memory_id"] for m in ctx.memories], ["mem-phone-001"])
        hit = ctx.memories[0]
        self.assertIn("周五之前把 Q4 报告", hit["content"])
        self.assertEqual(hit["source_device"], MOBILE_ID)
        self.assertEqual(hit["source_event"], event.event_id)


class DeviceReconnectTests(unittest.TestCase):
    def test_device_offline_then_reconnect(self):
        client, server = LoopbackTransport().pair()
        mobile = RemoteDeviceAgent(MOBILE_ID, AGENT_ID, ["speech.speak"], client)
        mobile.connect()
        mobile.disconnect()
        self.assertFalse(mobile.online)
        payload = {"note": "手机离线观测", "device_id": MOBILE_ID}
        mobile.record_observation("device/observation", payload)
        self.assertEqual(len(mobile.queue), 1)
        self.assertIsNone(server.recv())

        mobile.transport, server = LoopbackTransport().pair()
        mobile.connect()
        self.assertEqual(mobile.flush(), 1)
        self.assertEqual(len(mobile.queue), 0)
        sent = server.recv()
        self.assertIsInstance(sent, EventEnvelope)
        self.assertEqual(sent.topic, "device/observation")
        self.assertEqual(sent.device_id, MOBILE_ID)
        self.assertEqual(sent.payload, payload)
        self.assertEqual(sent.sequence, 1)
        self.assertIsNone(server.recv())


class ContextVersionTests(CoreCase):
    def test_context_version_increments_on_state_change(self):
        before = self.core.context.compile(device_id=DESKTOP_ID)
        bumped = self.core.update_persona("evt-persona-002", detail_level="low")
        self.assertEqual(bumped.version, 2)
        self.assertEqual(bumped.detail_level, "low")
        after = self.core.context.compile(device_id=DESKTOP_ID)
        self.assertEqual(after.persona["detail_level"], "low")
        self.assertEqual(after.context_version, before.context_version + 1)


if __name__ == "__main__":
    unittest.main()
