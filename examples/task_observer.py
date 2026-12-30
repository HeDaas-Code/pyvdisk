"""Business-side task board. No model, network listener or background thread."""
from pyvdisk.agent import AgentCore
from pyvdisk.agent_backends import InMemoryBackend
from pyvdisk.protocol.topics import topic_for


class TaskBoard:
    """Read progress for a host that supplies its own AgentCore and schedule."""

    def __init__(self, core, after_seq=0):
        self.subscription = core.events.subscribe(topic_for("task_progress"), after_seq=after_seq)
        self.cursor = after_seq

    def poll(self):
        updates = []
        for event in self.subscription.poll():
            updates.append((event.task_id, event.type))
            self.cursor = event.sequence
        return updates


if __name__ == "__main__":
    from pyvdisk.device.local import CapabilitySpec, LocalDeviceAgent

    with AgentCore.open(backend=InMemoryBackend()) as core:
        board = TaskBoard(core)
        device = LocalDeviceAgent("desk", core.identity.agent_id, [
            CapabilitySpec("inventory.count", lambda args: {"count": len(args["items"])}),
        ])
        task = core.tasks.create("Count inventory", [{
            "step_id": "count", "capability": "inventory.count",
            "target_device": "desk", "input": {"items": ["paper", "pen"]},
        }])
        core.tasks.run(task.task_id, transport=device)
        updates = board.poll()
        assert [kind for _, kind in updates] == ["step.started", "step.completed", "task.completed"]
        assert not TaskBoard(core, after_seq=board.cursor).poll()
        print(" → ".join(kind for _, kind in updates))
