"""Two in-process device bodies for the cross-device integration tests."""
from pyvdisk.device.local import CapabilitySpec, LocalDeviceAgent
from pyvdisk.protocol.envelopes import RequestEnvelope, ResponseEnvelope

AGENT_ID = "agent.echo"
CONTINUITY_ID = "continuity-agent-echo-0001"
DESKTOP_ID = "device.desktop.main"
MOBILE_ID = "device.mobile.phone"


class DevicePair:
    """Route by the dispatcher's target and record what the handlers received."""

    def __init__(self, core):
        self.calls = []
        self.devices = {}
        for device_id, kind, platform, name, handler in (
            (DESKTOP_ID, "desktop", "linux", "file.read", self._read),
            (MOBILE_ID, "mobile", "android", "speech.speak", self._speak),
        ):
            device = LocalDeviceAgent(device_id, core.identity.agent_id,
                                      [CapabilitySpec(name, handler)], kind, platform)
            core.devices.register(device_id, device_type=kind, platform=platform,
                                  capabilities=device.capability_names(), activate=True)
            self.devices[device_id] = device

    def _read(self, args):
        self.calls.append((DESKTOP_ID, "file.read", args["path"]))
        return {"text": "Q4 报告：收入环比增长 12%，退货率 2.1%。"}

    def _speak(self, args):
        self.calls.append((MOBILE_ID, "speech.speak", args["text"]))
        return {"spoken": args["text"]}

    def call(self, request: RequestEnvelope) -> ResponseEnvelope:
        return self.devices[request.device_id].call(request)
