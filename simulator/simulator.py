"""Compressed air simulator.

Generates realistic readings for several compressors in a factory that runs
Monday to Friday, 06:00 to 22:00. Some compressors develop a leak that grows
over the days. Output is one JSON message per reading (JSON lines), the same
format that will later be published to AWS IoT Core.

Usage examples:
    python simulator.py --count 20
    python simulator.py --interval 10 --speed 1
    python simulator.py --interval 30 --speed 720   # 1 real second = 12 simulated minutes

Publish to AWS IoT Core instead of printing:
    python simulator.py --publish --endpoint YOUR-ENDPOINT --count 5 --interval 1 --speed 1
"""
import argparse
import json
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CERTS = Path(__file__).resolve().parent.parent / "certs"


class Compressor:
    def __init__(self, cid, leak_start_day=None, leak_growth=0.05, leak_max=0.6):
        self.cid = cid
        self.leak_start_day = leak_start_day  # simulated day number, None = healthy
        self.leak_growth = leak_growth        # m3/min added per day
        self.leak_max = leak_max

    @staticmethod
    def production_active(now):
        return now.weekday() < 5 and 6 <= now.hour < 22

    def leak_flow(self, day):
        if self.leak_start_day is None or day < self.leak_start_day:
            return 0.0
        return min(self.leak_growth * (day - self.leak_start_day + 1), self.leak_max)

    def read(self, now, day):
        active = self.production_active(now)
        base = random.uniform(4.0, 6.0) if active else random.uniform(0.0, 0.05)
        flow = max(base + self.leak_flow(day) + random.gauss(0, 0.02), 0.0)
        return {
            "compressor_id": self.cid,
            "timestamp": now.isoformat(),
            "flow_m3_min": round(flow, 3),
            "pressure_bar": round(random.gauss(6.8, 0.05), 2),
            "power_kw": round(flow * 6.5, 2),
            "production_active": active,
        }


def make_mqtt_client(endpoint, client_id):
    """Connect to AWS IoT Core over MQTT with TLS, using the device certificate."""
    import ssl
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    client.tls_set(
        ca_certs=str(CERTS / "AmazonRootCA1.pem"),
        certfile=str(CERTS / "device.pem.crt"),
        keyfile=str(CERTS / "private.pem.key"),
        tls_version=ssl.PROTOCOL_TLS_CLIENT,
    )
    client.connect(endpoint, 8883, keepalive=60)
    client.loop_start()

    # Wait until AWS confirms the connection, so we never send into the void.
    for _ in range(100):
        if client.is_connected():
            print("Connected to AWS IoT Core", flush=True)
            return client
        time.sleep(0.1)
    client.loop_stop()
    raise SystemExit("Could not connect to AWS IoT Core within 10 seconds. "
                     "Check the endpoint, the certificate files in certs/, and the policy.")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=float, default=30, help="simulated seconds between readings")
    p.add_argument("--speed", type=float, default=1, help="simulated seconds per real second")
    p.add_argument("--count", type=int, default=0, help="stop after N rounds (0 = run forever)")
    p.add_argument("--start", default=None, help="start time, ISO format (default: next Monday 00:00 UTC)")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--publish", action="store_true", help="send to AWS IoT Core instead of printing")
    p.add_argument("--endpoint", default=None, help="AWS IoT device data endpoint")
    p.add_argument("--topic-prefix", default="factory/compressors")
    args = p.parse_args()

    if args.publish and not args.endpoint:
        p.error("--publish needs --endpoint")

    if args.seed is not None:
        random.seed(args.seed)

    if args.start:
        now = datetime.fromisoformat(args.start)
    else:
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        now = today + timedelta(days=(7 - today.weekday()) % 7 or 7)  # next Monday
    sim_start = now

    compressors = [
        Compressor("C1"),                      # healthy
        Compressor("C2", leak_start_day=3),    # leak begins on day 3
        Compressor("C3", leak_start_day=8),    # leak begins on day 8
    ]

    client = make_mqtt_client(args.endpoint, "compressor-sim") if args.publish else None

    rounds = 0
    while args.count == 0 or rounds < args.count:
        day = (now - sim_start).days
        for c in compressors:
            reading = c.read(now, day)
            message = json.dumps(reading)
            if client:
                info = client.publish(f"{args.topic_prefix}/{c.cid}", message, qos=1)
                info.wait_for_publish(timeout=10)
                if not info.is_published():
                    print(f"WARNING: message for {c.cid} was not confirmed by AWS", flush=True)
            print(message, flush=True)
        now += timedelta(seconds=args.interval)
        rounds += 1
        time.sleep(max(args.interval / args.speed, 0))

    if client:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
