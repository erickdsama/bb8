"""Model of the drive chain: serial `M` command → firmware ramp and PI → L298N → DC motors → wheels.

Mirrors partes/1-protoboard/arduino/bb8_firmware/bb8_firmware.ino (controlRuedas):
every 10 ms the ramp moves the target at most RAMPA, the PI turns the encoder
error into PWM (never of the opposite sign), and the tilt reflex brakes above
35° and releases below 25°.

The wheels are not simulated as contacts. Their surface speed comes from the
platform↔shell relative rotation, and their force becomes the drive/turn torques.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from .model import Geometry

# Firmware constants (bb8_firmware.ino)
KP = 2.0
KI = 0.3
RAMP = 30
TILT_BRAKE_DEG = 35.0
TILT_RELEASE_DEG = 25.0
TICK = 0.010  # s


@dataclass
class MotorParams:
    """DC motor + L298N, per wheel. Randomized per episode."""

    no_load_speed: float = 1.085     # m/s at the wheel rim at 12 V (319 rpm, 65 mm)
    stall_force: float = 10.0        # N at the rim at 12 V. MEASURE (stall torque / 32.5 mm)
    battery_v: float = 12.0          # V; LiPo 3S runs 12.6 → 10.8
    l298n_drop_v: float = 2.0        # V lost in the L298N bridge
    pulses_per_m: float = 776 / (math.pi * 0.065)  # encoder, 776 pulses per wheel turn
    pulses_max_cycle: float = 34.0   # firmware PULSOS_MAX_CICLO, pulses per 10 ms at PWM 255
    latency_ticks: int = 3           # serial + Pi loop delay, in 10 ms ticks
    gain_left: float = 1.0           # motor-to-motor mismatch
    gain_right: float = 1.0


class Firmware:
    """The Arduino side: what happens to an `M left right` after it arrives."""

    def __init__(self, geometry: Geometry, motor: MotorParams):
        self.g = geometry
        self.m = motor
        self.reset()

    def reset(self) -> None:
        self.target = np.zeros(2)       # objetivo[]
        self.ramp = np.zeros(2)         # rampa[]
        self.integ = np.zeros(2)
        self.pwm = np.zeros(2)
        self.enc_frac = np.zeros(2)     # sub-pulse remainder, so counts stay integer
        self.pulses = np.zeros(2)       # pulses counted in the last tick
        self.count = np.zeros(2)        # running encoder count, what `?` reports as E=
        self.braking = False
        self.queue: deque[tuple[int, np.ndarray]] = deque()   # (tick it lands on, command)
        self.ticks = 0
        self.time_to_tick = 0.0

    # ---- Pi → Arduino --------------------------------------------------------
    def command(self, left: int, right: int) -> None:
        """`M left right`, delivered after the configured latency."""
        self.queue.append((self.ticks + self.m.latency_ticks, np.array([left, right], dtype=float)))

    # ---- geometry --------------------------------------------------------------
    def wheel_speeds(self, rel_rate_x: float, rel_rate_z: float) -> np.ndarray:
        """Rim speed of each wheel (m/s, + forward) from the platform↔shell relative rates."""
        c, xc = self.g.contact_depth, self.g.wheel_contact_x
        return np.array([rel_rate_x * c - rel_rate_z * xc, rel_rate_x * c + rel_rate_z * xc])

    def torques(self, forces: np.ndarray) -> tuple[float, float]:
        """Wheel rim forces → (drive, turn) torques on the platform."""
        c, xc = self.g.contact_depth, self.g.wheel_contact_x
        return (forces[0] + forces[1]) * c, (forces[1] - forces[0]) * xc

    # ---- 10 ms firmware cycle --------------------------------------------------
    def _tick(self, wheel_v: np.ndarray, tilt_deg: float) -> None:
        while self.queue and self.queue[0][0] <= self.ticks:
            cmd = self.queue.popleft()[1]
            if not self.braking:
                self.target = np.clip(cmd, -255, 255)
        self.ticks += 1
        # Tilt reflex (reflejos(): freno inmediato, libera por debajo de 25°)
        if tilt_deg > TILT_BRAKE_DEG:
            self.braking = True
        elif self.braking and tilt_deg < TILT_RELEASE_DEG:
            self.braking = False
        if self.braking:
            self.target[:] = 0
            self.ramp[:] = 0
            self.integ[:] = 0
            self.pwm[:] = 0
        # Encoders: integer pulses in this tick
        exact = wheel_v * self.m.pulses_per_m * TICK + self.enc_frac
        self.pulses = np.trunc(exact)
        self.enc_frac = exact - self.pulses
        self.count += self.pulses
        for i in range(2):
            d = self.target[i] - self.ramp[i]
            self.ramp[i] += float(np.clip(d, -RAMP, RAMP))
            if self.ramp[i] == 0:
                self.integ[i] = 0
                self.pwm[i] = 0
                continue
            wanted = self.ramp[i] * self.m.pulses_max_cycle / 255.0
            err = wanted - self.pulses[i]
            self.integ[i] = float(np.clip(self.integ[i] + err, -200, 200))
            u = self.ramp[i] + KP * err + KI * self.integ[i]
            self.pwm[i] = np.clip(u, 0, 255) if self.ramp[i] > 0 else np.clip(u, -255, 0)

    def step(self, dt: float, wheel_v: np.ndarray, tilt_deg: float) -> np.ndarray:
        """Advance `dt` (one physics step) and return the rim force of each wheel (N)."""
        self.time_to_tick -= dt
        if self.time_to_tick <= 0:
            self._tick(wheel_v, tilt_deg)
            self.time_to_tick += TICK
        m = self.m
        v_supply = max(m.battery_v - m.l298n_drop_v, 0.0) / (12.0 - 2.0)  # 1.0 at 12 V
        gains = np.array([m.gain_left, m.gain_right])
        # DC motor: force ∝ (applied voltage − back-EMF). PWM 0 is the firmware's
        # brake (IN1 = IN2 = HIGH, motor shorted), so only the back-EMF term remains.
        applied = self.pwm / 255.0 * v_supply
        back_emf = wheel_v / m.no_load_speed
        return m.stall_force * gains * (applied - back_emf)
