"""DJI Mavic Mini backend.

The Mavic Mini has no Wi-Fi SDK. Control goes through DJI's Mobile SDK running on an
Android phone that is paired with the drone's RC (virtual-stick control). That
phone app is the "bridge": it exposes a small HTTP API, and this adapter calls it.

Facts this backend relies on (from DJI product pages and third-party spec sheets):
- Downward sensing only; NO forward obstacle sensor, so telemetry.tof_mm is always None.
  Obstacle safety for the Mavic Mini therefore rests on the cleared area, the virtual
  boundary and trail following, not on a ToF stop.
- Under 250 g with the standard battery and propellers, so no registration is required.

Unverified until flown: whether the current MSDK velocity virtual sticks work on the Mavic Mini.
"""

from typing import Protocol

from . import safety
from .drone import DroneUnavailable, Telemetry


class Transport(Protocol):
    def post(self, path: str, body: dict | None = None) -> dict: ...
    def get(self, path: str) -> dict: ...


class HttpBridgeTransport:
    """Talks to the Android bridge app over HTTP on the local network."""

    def __init__(self, base_url: str, timeout_s: float = 0.5) -> None:
        import httpx

        self._httpx = httpx
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s)

    def post(self, path: str, body: dict | None = None) -> dict:
        return self._send(lambda: self._client.post(path, json=body or {}))

    def get(self, path: str) -> dict:
        return self._send(lambda: self._client.get(path))

    def _send(self, request) -> dict:
        """Turns network errors and the bridge's error replies into DroneUnavailable with a readable reason."""
        try:
            r = request()
        except self._httpx.TimeoutException as exc:
            raise DroneUnavailable("the drone bridge did not answer in time") from exc
        except self._httpx.HTTPError as exc:
            raise DroneUnavailable("could not reach the drone bridge; check the phone and the Wi-Fi") from exc
        if r.is_error:
            try:
                reason = r.json().get("error") or r.reason_phrase
            except ValueError:
                reason = r.reason_phrase
            raise DroneUnavailable(f"the drone refused: {reason}")
        return r.json()


class Mini2Adapter:
    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def connect(self) -> None:
        self._t.post("/v1/connect")

    def takeoff(self) -> None:
        self._t.post("/v1/takeoff")

    def land(self) -> None:
        self._t.post("/v1/land")

    def emergency_stop(self) -> None:
        # Bridge must stop the motors immediately; it does not wait for the phone's queue.
        self._t.post("/v1/emergency-stop")

    def send_velocity(self, forward_mps: float, right_mps: float, up_mps: float, yaw_dps: float) -> None:
        # Clamp on the laptop side as well as in the bridge app.
        self._t.post(
            "/v1/velocity",
            {
                "forward_mps": safety.clamp_speed(forward_mps),
                "right_mps": safety.clamp_speed(right_mps),
                "up_mps": safety.clamp_speed(up_mps),
                "yaw_dps": max(-90.0, min(90.0, yaw_dps)),
            },
        )

    def telemetry(self) -> Telemetry:
        d = self._t.get("/v1/telemetry")
        return Telemetry(
            battery_pct=int(d["battery_pct"]),
            height_m=float(d["height_m"]),
            tof_mm=None,  # no forward sensor on the Mavic Mini
            link_ok=bool(d["link_ok"]),
        )
