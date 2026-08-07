"""SG90 micro servo test control (Raspberry Pi GPIO).

Wiring (SG90 standard colors):
  Yellow (signal) -> GPIO18 (physical pin 12) -- hardware-PWM-capable
  Red    (power+) -> 5V     (physical pin 2 or 4)
  Brown  (ground) -> GND    (physical pin 6, 9, 14, ...)

Uses gpiozero's default pin factory (lgpio on recent Raspberry Pi OS).
gpiozero warns that this falls back to software PWM on this pin (a bit more
jitter than the pigpio backend would give), which is fine for "does it
move" testing -- swap to the pigpio pin factory later if smoother motion
matters for real use.
"""

from __future__ import annotations

import os
import threading
import time

SERVO_PIN = int(os.environ.get("SERVO_PIN", "18"))

_lock = threading.Lock()
_servo = None
_error: str | None = None


def _get_servo():
    global _servo, _error
    if _servo is not None:
        return _servo
    try:
        from gpiozero import AngularServo

        _servo = AngularServo(
            SERVO_PIN,
            min_angle=0,
            max_angle=180,
            min_pulse_width=0.0005,   # 500us -- SG90 spec
            max_pulse_width=0.0024,   # 2400us -- SG90 spec
        )
        _error = None
    except Exception as exc:
        _error = str(exc)
        _servo = None
    return _servo


def test_sweep() -> dict:
    """Sweep 0 -> 180 -> 90 (rest) so the caller can visually confirm motion."""
    with _lock:
        servo = _get_servo()
        if servo is None:
            return {"ok": False, "error": _error or "servo init failed", "pin": SERVO_PIN}
        try:
            servo.angle = 0
            time.sleep(0.5)
            servo.angle = 180
            time.sleep(0.5)
            servo.angle = 90
            time.sleep(0.4)
            servo.detach()  # stop sending pulses -- avoids idle jitter/buzz
            return {"ok": True, "pin": SERVO_PIN}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "pin": SERVO_PIN}


def status() -> dict:
    servo = _get_servo()
    return {"ok": servo is not None, "error": _error, "pin": SERVO_PIN}
