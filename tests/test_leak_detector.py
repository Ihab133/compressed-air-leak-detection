import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

# boto3 needs a region when the module is imported (no AWS call is made).
os.environ.setdefault("AWS_DEFAULT_REGION", "eu-north-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")

# The folder is called "lambda", which is a Python keyword, so add it to the path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambda"))
import leak_detector as detector  # noqa: E402

START = datetime(2020, 6, 5, 6, 0, 0)
STEP = timedelta(seconds=10)


class FakeStore:
    """In-memory replacement for the DynamoDB state table and alerts table."""

    def __init__(self):
        self.buckets = {}
        self.alarm = {}
        self.alerts = []

    def add_reading(self, compressor_id, bucket, is_off):
        counts = self.buckets.setdefault((compressor_id, bucket), [0, 0])
        counts[0] += 1
        counts[1] += is_off

    def read_window(self, compressor_id, first, last):
        return [
            {"readings": c[0], "off_readings": c[1]}
            for (cid, b), c in self.buckets.items()
            if cid == compressor_id and first <= b <= last
        ]

    def switch_alarm(self, compressor_id, turn_on):
        current = self.alarm.get(compressor_id)
        if turn_on and not current:
            self.alarm[compressor_id] = True
            return True
        if not turn_on and current:
            self.alarm[compressor_id] = False
            return True
        return False

    def put_item(self, Item):  # same name as the DynamoDB method
        self.alerts.append(Item)


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(detector, "add_reading", fake.add_reading)
    monkeypatch.setattr(detector, "read_window", fake.read_window)
    monkeypatch.setattr(detector, "switch_alarm", fake.switch_alarm)
    monkeypatch.setattr(detector, "alerts", fake)
    return fake


def message(index, motor_current, compressor_id="metro1"):
    moment = START + index * STEP
    return {
        "compressor_id": compressor_id,
        "timestamp": moment.strftime("%Y-%m-%dT%H:%M:%S"),
        "Motor_current": motor_current,
    }


def run(start_index, hours, pattern):
    """Send `hours` of readings (one every 10 s). Return list of statuses."""
    statuses = []
    for i in range(start_index, start_index + int(hours * 360)):
        statuses.append(detector.lambda_handler(message(i, pattern(i)), None)["status"])
    return statuses


def healthy(i):
    """Rests (0 A) 55 percent of the time, like a healthy compressor."""
    return 0.0 if (i % 100) < 55 else 7.0


def leaking(i):
    """Never rests."""
    return 7.0


def test_message_without_motor_current_is_skipped(store):
    result = detector.lambda_handler(
        {"compressor_id": "C1", "timestamp": "2020-06-05T06:00:00", "flow_m3_min": 5.0},
        None,
    )
    assert result["status"] == "skipped"
    assert store.buckets == {}


def test_no_judgement_before_enough_data(store):
    statuses = run(0, 1, leaking)  # only 1 hour of a 3 hour window
    assert set(statuses) == {"not enough data yet"}
    assert store.alerts == []


def test_healthy_compressor_never_alarms(store):
    statuses = run(0, 6, healthy)
    assert "ALARM" not in statuses
    assert store.alerts == []
    assert statuses[-1] == "ok"


def test_leaking_compressor_raises_exactly_one_alert(store):
    statuses = run(0, 6, leaking)
    assert statuses.count("ALARM") == 1
    assert len(store.alerts) == 1
    assert store.alerts[0]["alert_type"] == "not_resting"
    assert store.alerts[0]["compressor_id"] == "metro1"
    assert statuses[-1] == "alarm already on"


def test_alert_comes_after_the_window_is_filled_enough(store):
    statuses = run(0, 4, leaking)
    readings_before_alarm = statuses.index("ALARM") + 1
    # a 3 hour window holds 1080 readings; at least 90 percent (972) are needed
    assert readings_before_alarm == 972


def test_alarm_clears_and_a_second_leak_raises_a_second_alert(store):
    run(0, 4, leaking)  # leak 1
    assert store.alarm["metro1"] is True
    run(4 * 360, 4, healthy)  # repaired
    assert store.alarm["metro1"] is False
    run(8 * 360, 4, leaking)  # leak 2
    assert len(store.alerts) == 2


def test_motor_current_threshold_is_one_amp(store):
    detector.lambda_handler(message(0, 0.99), None)
    detector.lambda_handler(message(1, 1.0), None)
    (counts,) = store.buckets.values()
    assert counts == [2, 1]  # 0.99 A counts as off, 1.0 A as running


def test_compressors_are_judged_separately(store):
    for i in range(6 * 360):
        detector.lambda_handler(message(i, 7.0, "leaky"), None)
        detector.lambda_handler(message(i, healthy(i), "fine"), None)
    assert [a["compressor_id"] for a in store.alerts] == ["leaky"]


def test_gaps_in_the_data_prevent_a_judgement(store):
    # one reading every 60 s instead of 10 s: only 1/6 of the expected readings
    statuses = []
    for i in range(0, 6 * 360, 6):
        statuses.append(detector.lambda_handler(message(i, 7.0), None)["status"])
    assert set(statuses) == {"not enough data yet"}
    assert store.alerts == []