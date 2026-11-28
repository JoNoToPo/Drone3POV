"""Tests for the follow controller and the safety watchdog. No camera or drone needed.

Run from the repository root:  .edge-venv\\Scripts\\python.exe -m pytest edge\\tests -q
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from edge.controller import BridgeClient, ControllerConfig, ControlWorker, FollowController, TargetObservation
from edge.safety_watchdog import IndoorConfig, SafetyWatchdog, WatchdogConfig

FLYING = {"link_ok": True, "flying": True, "virtual_stick": True, "battery_pct": 80}
CENTRE = (49.2504, -123.0016)
GPS_OK = {**FLYING, "gps_valid": True, "latitude": CENTRE[0], "longitude": CENTRE[1]}


def seen(now, distance=2.0):
    return TargetObservation(now, 1, True, distance, 0.0, 180.0)


def evaluate(w, obs, telemetry, now, age=0.0):
    return w.evaluate(obs, telemetry, now, telemetry_age_s=age, observation_timeout_s=0.5)


def indoor_sample(at, north=0.0, east=0.0):
    return {**FLYING, "velocity_north_mps": north, "velocity_east_mps": east, "_received_at": at}


# ---------------------------------------------------------------- controller

def command_for(n=6, **values):
    c = FollowController(ControllerConfig())
    for _ in range(n):
        c.update({"track_id": 1, "target_visible": True, **values})
    return c.compute()


def test_holds_position_at_the_follow_distance():
    c = command_for(distance_m=2.0, bearing_right_deg=0, facing_yaw_deg=180)
    assert (c.reason, c.forward_mps, c.right_mps, c.yaw_dps) == ("following", 0, 0, 0)


def test_moves_forward_when_the_subject_walks_away():
    c = command_for(distance_m=3.0, bearing_right_deg=0, facing_yaw_deg=180)
    assert c.forward_mps > 0 and c.right_mps == 0


def test_never_exceeds_the_speed_cap():
    c = command_for(distance_m=30.0, bearing_right_deg=40, facing_yaw_deg=180)
    assert abs(c.forward_mps) <= 0.3 and abs(c.right_mps) <= 0.3 and abs(c.yaw_dps) <= 12


def test_lands_when_the_subject_is_too_close():
    c = command_for(distance_m=1.2, bearing_right_deg=0, facing_yaw_deg=180)
    assert c.land and c.reason == "subject_too_close"


def test_hovers_until_measurements_are_stable():
    assert command_for(n=3, distance_m=3.0, bearing_right_deg=0, facing_yaw_deg=180).reason == "stabilizing_measurements"


def test_hovers_when_the_subject_faces_the_drone():
    assert command_for(distance_m=2.0, bearing_right_deg=0, facing_yaw_deg=0).reason == "subject_not_facing_away"


# ---------------------------------------------------------------- outdoor (GPS)

def test_gps_boundary_lands_inside_the_margin():
    w = SafetyWatchdog(WatchdogConfig(*CENTRE, 15, 3))
    thirteen_m_north = CENTRE[0] + 13 / 111_195
    assert w.preflight({**GPS_OK, "latitude": thirteen_m_north}).reason == "flight_boundary_margin"


def test_gps_loss_hovers_then_lands():
    w = SafetyWatchdog(WatchdogConfig(*CENTRE, 15, 3))
    assert evaluate(w, seen(0.0), FLYING, 0.0).action == "hover"
    assert evaluate(w, seen(2.1), FLYING, 2.1).reason == "gps_position_unavailable"
    assert evaluate(w, seen(2.1), FLYING, 2.1).action == "land"


def test_gps_boundary_is_checked_while_the_subject_is_lost():
    w = SafetyWatchdog(WatchdogConfig(*CENTRE, 15, 3))
    evaluate(w, seen(0.0), GPS_OK, 0.0)
    outside = {**GPS_OK, "latitude": CENTRE[0] + 16 / 111_195}
    lost = TargetObservation(1.0, 1, False, None, None, None)
    assert evaluate(w, lost, outside, 1.0).reason == "flight_boundary_exceeded"


# ---------------------------------------------------------------- indoor

def test_indoor_preflight_needs_measured_velocity():
    w = SafetyWatchdog(IndoorConfig())
    assert w.preflight(FLYING).reason == "velocity_unavailable"
    assert w.preflight(indoor_sample(0.0)).action == "allow"


def test_indoor_mode_does_not_need_gps():
    w = SafetyWatchdog(IndoorConfig())
    assert evaluate(w, seen(0.0), indoor_sample(0.0), 0.0).action == "allow"


def test_indoor_lands_after_drifting_to_the_margin():
    w = SafetyWatchdog(IndoorConfig(max_distance_m=4.0, boundary_margin_m=1.0))
    decision = None
    t = 0.0
    while t < 10:  # drifting north at 0.5 m/s, sampled 5 times a second
        decision = evaluate(w, seen(t), indoor_sample(t, north=0.5), t)
        if decision.action != "allow":
            break
        t = round(t + 0.2, 3)
    assert decision.reason == "indoor_boundary_margin"
    assert 2.9 <= w.estimated_distance_m <= 3.2
    assert 5.8 <= t <= 6.4


def test_indoor_counts_drift_while_waiting_for_the_subject():
    w = SafetyWatchdog(IndoorConfig(max_distance_m=4.0, boundary_margin_m=1.0))
    evaluate(w, seen(0.0), indoor_sample(0.0), 0.0)
    lost = lambda t: TargetObservation(t, 1, False, None, None, None)
    t, decision = 0.2, None
    while t < 10:
        decision = evaluate(w, lost(t), indoor_sample(t, east=1.0), t)
        if decision.action == "land":
            break
        t = round(t + 0.2, 3)
    assert decision.reason == "indoor_boundary_margin"


def test_indoor_flight_time_limit():
    w = SafetyWatchdog(IndoorConfig(max_flight_s=180))
    evaluate(w, seen(0.0), indoor_sample(0.0), 0.0)
    assert evaluate(w, seen(180.0), indoor_sample(180.0), 180.0).reason == "indoor_flight_time_limit"


def test_indoor_velocity_loss_hovers_then_lands():
    w = SafetyWatchdog(IndoorConfig())
    evaluate(w, seen(0.0), indoor_sample(0.0), 0.0)
    assert evaluate(w, seen(0.5), FLYING, 0.5).reason == "velocity_unavailable"
    assert evaluate(w, seen(0.5), FLYING, 0.5).action == "hover"
    assert evaluate(w, seen(2.6), FLYING, 2.6).action == "land"


def test_one_late_sample_cannot_jump_the_estimate():
    w = SafetyWatchdog(IndoorConfig(max_distance_m=4.0, boundary_margin_m=1.0))
    evaluate(w, seen(0.0), indoor_sample(0.0), 0.0)
    evaluate(w, seen(30.0), indoor_sample(30.0, north=1.0), 30.0)
    assert w.estimated_distance_m == pytest.approx(1.0)


def test_indoor_settings_are_validated():
    with pytest.raises(ValueError):
        SafetyWatchdog(IndoorConfig(max_distance_m=1.0, boundary_margin_m=1.0))


# ---------------------------------------------------------------- with a fake bridge

class FakeBridge:
    """Answers like the Android bridge: the drone drifts north at 1 m/s until it is told to land."""

    def __init__(self):
        self.velocity_posts = 0
        self.landed = threading.Event()
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                flying = not bridge.landed.is_set()
                self._send({"link_ok": True, "flying": flying, "virtual_stick": flying, "battery_pct": 80,
                            "height_m": 1.5, "velocity_north_mps": 1.0, "velocity_east_mps": 0.0,
                            "latitude": None, "longitude": None, "gps_valid": False})

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/v1/velocity":
                    bridge.velocity_posts += 1
                if self.path == "/v1/land":
                    bridge.landed.set()
                self._send({"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def test_indoor_control_loop_lands_a_drifting_drone():
    bridge = FakeBridge()
    client = BridgeClient(bridge.url)
    worker = ControlWorker(client, FollowController(ControllerConfig()),
                           SafetyWatchdog(IndoorConfig(max_distance_m=2.0, boundary_margin_m=0.5)))
    try:
        worker.start()
        assert bridge.landed.wait(timeout=5), "the controller should land once the drift reaches 1.5 m"
        assert bridge.velocity_posts > 5  # it kept sending hover commands while it waited for the subject
    finally:
        worker.stop()
        client.close()
        bridge.close()


def test_gps_mode_refuses_to_start_without_gps():
    bridge = FakeBridge()
    client = BridgeClient(bridge.url)
    worker = ControlWorker(client, FollowController(ControllerConfig()),
                           SafetyWatchdog(WatchdogConfig(*CENTRE, 15, 3)))
    try:
        with pytest.raises(RuntimeError, match="gps_position_unavailable"):
            worker.start()
    finally:
        client.close()
        bridge.close()
