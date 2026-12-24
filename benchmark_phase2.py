"""Reproducible offline load model. No controller, credentials or OS network operations."""
import json
from datetime import datetime, timezone
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from adapter import MockAdapter, RealAdapter
from core import Panel


def exercise(size, mode):
    # One minute of simulated foreground polls or a stream just after switching.
    now = 0
    events = [(ms, "state") for ms in range(0, 60000, 4000)]
    events += [(ms, "traffic") for ms in range(1200, 60000, 1600)]
    events += [(ms, "list") for ms in range(0, 60000, 5000)]
    if mode == "watch":
        events += [(ms, "frame") for ms in range(0, 60000, 1000)]
    if mode == "hidden":
        events = []
    sample = MockAdapter()
    adapter = RealAdapter("http://127.0.0.1:1", "", sample.groups)
    adapter._routing_state = sample.snapshot
    panel = Panel(adapter)
    panel._state(sample.snapshot())
    sample.scenario("match", "Codex")
    start = sample.connections.pop()
    payload = [{**start, "id": str(i)} for i in range(size)]
    captured = set()
    requests = frames = byte_count = 0
    # Forty 400 ms connections, at 1.5 s intervals, with start times between ticks.
    starts = list(range(170, 60000, 1500))

    def generate():
        nonlocal byte_count
        current = payload.copy()
        for i, stamp in enumerate(starts):
            if stamp <= now < stamp + 400:
                current.append({**start, "id": f"brief-{i}", "start": datetime.fromtimestamp(
                    panel.since["Codex"] + stamp / 1000, tz=timezone.utc).isoformat()})
        data = {"connections": current, "downloadTotal": 300, "uploadTotal": 150}
        byte_count += len(json.dumps(data, separators=(",", ":")).encode())
        return data

    def request(path):
        nonlocal requests
        assert path == "/connections"
        requests += 1
        return generate()

    adapter._request = request
    fake_time = SimpleNamespace(monotonic=lambda: now / 1000, time=lambda: 1_800_000_000 + now / 1000)
    with patch("adapter.time", fake_time):
        for now, action in sorted(events):
            if action == "frame":
                frames += 1
                panel.observe_frame(dict(generate(), sampleTime=round(fake_time.time() * 1000)))
            elif action == "state":
                panel.state()
            elif action == "traffic":
                panel.traffic_summary()
            else:
                panel.inspect_connections()
            captured.update(cid for cid in panel.samples.get("Codex", {}) if cid.startswith("brief-"))
    # Measure CPU work on the calling Python thread separately from the virtual clock.
    snapshot = sample.snapshot()
    snapshot["connections"] = payload
    timings = []
    for _ in range(5):
        begin = perf_counter()
        panel._state(snapshot)
        timings.append((perf_counter() - begin) * 1000)
    adapter.close()
    return dict(size=size, mode=mode, reads=requests, frames=frames,
                jsonMiB=round(byte_count / 1048576, 2), captured=len(captured), offered=len(starts),
                stateMedianMs=round(sorted(timings)[2], 2))


if __name__ == "__main__":
    for size in (100, 1000, 5000):
        for mode in ("visible", "hidden", "watch"):
            print(json.dumps(exercise(size, mode)), flush=True)
