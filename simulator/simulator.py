"""Compressed air simulator.

Generates realistic readings for several compressors in a factory that runs
Monday to Friday, 06:00 to 22:00. Some compressors develop a leak that grows
over the days. Output is one JSON message per reading (JSON lines), the same
format that will later be published to AWS IoT Core.

Usage examples:
    python simulator.py --count 20
    python simulator.py --interval 10 --speed 1
    python simulator.py --interval 30 --speed 720   # 1 real second = 12 simulated minutes
"""
import argparse
import json
import random
import time
from datetime import datetime, timedelta, timezone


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


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=float, default=30, help="simulated seconds between readings")
    p.add_argument("--speed", type=float, default=1, help="simulated seconds per real second")
    p.add_argument("--count", type=int, default=0, help="stop after N rounds (0 = run forever)")
    p.add_argument("--start", default=None, help="start time, ISO format (default: next Monday 00:00 UTC)")
    p.add_argument("--seed", type=int, default=None)
    args = p.parse_args()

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

    rounds = 0
    while args.count == 0 or rounds < args.count:
        day = (now - sim_start).days
        for c in compressors:
            print(json.dumps(c.read(now, day)), flush=True)
        now += timedelta(seconds=args.interval)
        rounds += 1
        time.sleep(max(args.interval / args.speed, 0))


if __name__ == "__main__":
    main()
