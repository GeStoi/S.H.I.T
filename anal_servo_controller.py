#!/usr/bin/env python3
"""
AASS: Automatic Anal Servo System
AI Agent-Empowered Kegel Reminder Controller
Target: Raspberry Pi 5 + MG996R Servo
"""

import time
import json
import math
import logging
import requests
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

# RPi.GPIO for Raspberry Pi 5
import RPi.GPIO as GPIO

# ============ Configuration ============

SERVO_PIN = 18          # GPIO18 (PWM0)
FSR_ADC_CHANNEL = 0     # MCP3008 Ch0
SERVO_FREQ = 50         # 50Hz for servo
DUTY_IDLE = 2.5         # 0 deg
DUTY_POKE = 12.5        # 180 deg
SEAT_THRESHOLD = 200    # FSR reading

ATTENDANCE_API = (
    "http://punch-clock.internal/api/v1"
)
EMPLOYEE_ID = "RESEARCHER_001"

LOG_FILE = Path("/var/log/aass/poke.log")
LOG_FILE.parent.mkdir(parents=True,
                      exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [AASS] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("AASS")


class FatiguePhase(Enum):
    """Fatigue-based interval phases."""
    FRESH = "fresh"       # 0-4h: 40min
    NORMAL = "normal"     # 4-8h: 30min
    FATIGUED = "fatigued" # 8-12h: 20min


@dataclass
class PokeConfig:
    """Poke session parameters."""
    interval_map: dict = field(
        default_factory=lambda: {
            FatiguePhase.FRESH: 40 * 60,
            FatiguePhase.NORMAL: 30 * 60,
            FatiguePhase.FATIGUED: 20 * 60,
        }
    )
    base_duty_poke: float = 12.5
    max_torque_mult: float = 1.5
    torque_step: float = 0.2
    no_response_limit: int = 3
    poke_duration: float = 0.8
    retract_delay: float = 0.3
    lunch_start_h: int = 12
    lunch_dur_min: int = 60


@dataclass
class SessionState:
    """Runtime state for the poke session."""
    clock_in: datetime = None
    clock_out: datetime = None
    poke_count: int = 0
    no_response_streak: int = 0
    torque_multiplier: float = 1.0
    is_seated: bool = False
    session_active: bool = False


class AttendanceClient:
    """Fetch punch-clock times via API."""

    def __init__(self, api_url, emp_id):
        self.api = api_url
        self.eid = emp_id

    def get_today(self):
        today = datetime.now().strftime(
            "%Y-%m-%d"
        )
        try:
            r = requests.get(
                f"{self.api}/attendance",
                params={
                    "employee_id": self.eid,
                    "date": today
                },
                timeout=5
            )
            r.raise_for_status()
            data = r.json()
            t_in = datetime.fromisoformat(
                data["clock_in"]
            )
            t_out = data.get("clock_out")
            if t_out:
                t_out = datetime.fromisoformat(
                    t_out
                )
            return t_in, t_out
        except Exception as e:
            log.warning(
                f"Attendance API err: {e}"
            )
            return None, None


class SeatSensor:
    """FSR-based seat occupancy via MCP3008
    SPI ADC."""

    def __init__(self, channel=0):
        self.ch = channel
        try:
            import spidev
            self.spi = spidev.SpiDev()
            self.spi.open(0, 0)
            self.spi.max_speed_hz = 1350000
        except ImportError:
            log.warning("spidev N/A, sim mode")
            self.spi = None

    def read(self):
        if self.spi is None:
            return 500  # Simulate seated
        cmd = [1, (8 + self.ch) << 4, 0]
        r = self.spi.xfer2(cmd)
        return ((r[1] & 3) << 8) + r[2]

    def is_seated(self, threshold):
        return self.read() > threshold


class ServoController:
    """PWM servo driver for poke mechanism."""

    def __init__(self, pin, freq=50):
        self.pin = pin
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(pin, GPIO.OUT)
        self.pwm = GPIO.PWM(pin, freq)
        self.pwm.start(DUTY_IDLE)
        log.info(
            f"Servo init: GPIO{pin} @ "
            f"{freq}Hz"
        )

    def poke(self, duty, duration=0.8):
        """Execute single poke motion."""
        self.pwm.ChangeDutyCycle(duty)
        time.sleep(duration)
        self.pwm.ChangeDutyCycle(DUTY_IDLE)
        time.sleep(0.3)  # Retract
        log.info(
            f"POKE! duty={duty:.1f} "
            f"dur={duration}s"
        )

    def cleanup(self):
        self.pwm.stop()
        GPIO.cleanup()


class AnalServoAgent:
    """AI Agent: the brain of AASS.

    Responsibilities:
    - Fatigue-aware poke scheduling
    - Adaptive torque escalation
    - Session lifecycle management
    """

    def __init__(self, cfg=None):
        self.cfg = cfg or PokeConfig()
        self.state = SessionState()
        self.servo = ServoController(SERVO_PIN)
        self.sensor = SeatSensor(FSR_ADC_CHANNEL)
        self.attend = AttendanceClient(
            ATTENDANCE_API, EMPLOYEE_ID
        )
        log.info("AASS Agent initialized.")

    def _get_phase(self, elapsed_h):
        if elapsed_h < 4:
            return FatiguePhase.FRESH
        elif elapsed_h < 8:
            return FatiguePhase.NORMAL
        else:
            return FatiguePhase.FATIGUED

    def _current_interval(self):
        if not self.state.clock_in:
            return self.cfg.interval_map[
                FatiguePhase.NORMAL
            ]
        elapsed = (
            datetime.now()
            - self.state.clock_in
        ).total_seconds() / 3600
        phase = self._get_phase(elapsed)
        interval = self.cfg.interval_map[phase]
        log.info(
            f"Phase: {phase.value}, "
            f"interval: {interval//60}min"
        )
        return interval

    def _is_lunch(self):
        now = datetime.now()
        lunch_s = now.replace(
            hour=self.cfg.lunch_start_h,
            minute=0, second=0
        )
        lunch_e = lunch_s + timedelta(
            minutes=self.cfg.lunch_dur_min
        )
        return lunch_s <= now <= lunch_e

    def _calc_poke_duty(self):
        mult = self.state.torque_multiplier
        duty = DUTY_IDLE + (
            self.cfg.base_duty_poke - DUTY_IDLE
        ) * mult
        return min(duty, DUTY_POKE)

    def _escalate_torque(self):
        if self.state.no_response_streak >= \
                self.cfg.no_response_limit:
            old = self.state.torque_multiplier
            self.state.torque_multiplier = min(
                old + self.cfg.torque_step,
                self.cfg.max_torque_mult
            )
            self.state.no_response_streak = 0
            log.warning(
                f"NO RESPONSE x{old:.1f}"
                f"-> x{self.state.torque_multiplier:.1f}"
            )

    def _execute_poke(self):
        if not self.sensor.is_seated(
            SEAT_THRESHOLD
        ):
            log.info("Seat empty. Skip poke.")
            return

        duty = self._calc_poke_duty()
        self.servo.poke(
            duty, self.cfg.poke_duration
        )
        self.state.poke_count += 1

        # Check response (brief re-read)
        time.sleep(0.5)
        post_reading = self.sensor.read()
        if post_reading > SEAT_THRESHOLD * 1.3:
            # Butt-clench detected = success
            self.state.no_response_streak = 0
            self.state.torque_multiplier = 1.0
            log.info(
                f"Poke #{self.state.poke_count}"
                f": RESPONSE OK"
            )
        else:
            self.state.no_response_streak += 1
            log.info(
                f"Poke #{self.state.poke_count}"
                f": NO RESPONSE "
                f"(streak="
                f"{self.state.no_response_streak})"
            )
            self._escalate_torque()

    def _wait_clock_in(self):
        log.info("Awaiting clock-in...")
        while True:
            t_in, _ = self.attend.get_today()
            if t_in:
                self.state.clock_in = t_in
                self.state.session_active = True
                log.info(
                    f"Clock-in: {t_in}"
                )
                return
            time.sleep(60)

    def _check_clock_out(self):
        _, t_out = self.attend.get_today()
        if t_out:
            self.state.clock_out = t_out
            self.state.session_active = False
            log.info(f"Clock-out: {t_out}")
            return True
        return False

    def run(self):
        """Main agent loop."""
        log.info("=" * 40)
        log.info("AASS SESSION START")
        log.info("=" * 40)

        try:
            self._wait_clock_in()

            while self.state.session_active:
                if self._check_clock_out():
                    break

                if self._is_lunch():
                    log.info(
                        "Lunch break. "
                        "Servo standby."
                    )
                    time.sleep(300)
                    continue

                self._execute_poke()

                interval = (
                    self._current_interval()
                )
                log.info(
                    f"Next poke in "
                    f"{interval//60:.0f}min"
                )
                # Check clock-out every 60s
                for _ in range(
                    int(interval // 60)
                ):
                    time.sleep(60)
                    if self._check_clock_out():
                        break

        except KeyboardInterrupt:
            log.info("Manual abort (Ctrl+C)")
        finally:
            self._summary()
            self.servo.cleanup()

    def _summary(self):
        log.info("=" * 40)
        log.info("SESSION SUMMARY")
        log.info(
            f"  Total pokes: "
            f"{self.state.poke_count}"
        )
        if self.state.clock_in:
            dur = (
                (self.state.clock_out
                 or datetime.now())
                - self.state.clock_in
            )
            log.info(
                f"  Duration: {dur}"
            )
            if self.state.poke_count > 0:
                rate = (
                    dur.total_seconds()
                    / self.state.poke_count
                    / 60
                )
                log.info(
                    f"  Avg interval: "
                    f"{rate:.1f}min"
                )
        log.info("=" * 40)


if __name__ == "__main__":
    agent = AnalServoAgent()
    agent.run()
