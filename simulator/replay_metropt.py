import argparse
import csv
import json
import ssl
import sys
import time
from datetime import datetime
from pathlib import Path

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parent.parent
CERTS = ROOT / "certs"
FIELDS = ["TP2", "TP3", "H1", "DV_pressure", "Reservoirs", "Oil_temperature",
          "Motor_current", "COMP", "DV_eletric", "Towers", "MPG", "LPS",
          "Pressure_switch", "Oil_level", "Caudal_impulses"]


def read_rows(path, start, end):
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            ts = row["timestamp"]
            if ts < start:
                continue
            if ts > end:
                break
            yield ts, row


def make_message(compressor_id, ts, row):
    msg = {
        "compressor_id": compressor_id,
        "timestamp": ts.replace(" ", "T"),
        "source": "MetroPT-3",
    }
    for name in FIELDS:
        msg[name] = round(float(row[name]), 4)
    return msg


def make_client(endpoint):
    sent_ok = {"n": 0}

    def on_publish(client, userdata, mid, reason_code, properties):
        sent_ok["n"] += 1

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="metropt-replay")
    client.on_publish = on_publish
    client.tls_set(
        ca_certs=str(CERTS / "AmazonRootCA1.pem"),
        certfile=str(CERTS / "device.pem.crt"),
        keyfile=str(CERTS / "private.pem.key"),
        tls_version=ssl.PROTOCOL_TLSv1_2,
    )
    client.connect(endpoint, 8883)
    client.loop_start()
    for _ in range(100):
        if client.is_connected():
            print("Connected to AWS IoT Core")
            return client, sent_ok
        time.sleep(0.1)
    sys.exit("ERROR: could not connect to AWS IoT Core")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--csv", default=str(ROOT / "data" / "metropt3.csv"))
    p.add_argument("--start", required=True, help='e.g. "2020-06-05 08:00:00"')
    p.add_argument("--end", required=True, help='e.g. "2020-06-05 12:00:00"')
    p.add_argument("--speed", type=float, default=300.0,
                   help="times faster than real time (300 = 30 messages/s)")
    p.add_argument("--endpoint", help="AWS IoT data endpoint")
    p.add_argument("--topic-prefix", default="factory/compressors")
    p.add_argument("--id", default="metro1", help="compressor_id in the messages")
    p.add_argument("--dry-run", action="store_true",
                   help="print a few messages and the row count, send nothing")
    args = p.parse_args()

    rows = read_rows(args.csv, args.start, args.end)

    if args.dry_run:
        count = 0
        for ts, row in rows:
            if count < 3:
                print(json.dumps(make_message(args.id, ts, row)))
            count += 1
        print(f"{count} rows between {args.start} and {args.end}")
        return

    if not args.endpoint:
        sys.exit("ERROR: --endpoint is required (unless --dry-run)")

    client, sent_ok = make_client(args.endpoint)
    topic = f"{args.topic_prefix}/{args.id}"
    prev, sent = None, 0
    for ts, row in rows:
        t = datetime.fromisoformat(ts)
        if prev is not None:
            time.sleep(min((t - prev).total_seconds() / args.speed, 1.0))
        prev = t
        client.publish(topic, json.dumps(make_message(args.id, ts, row)), qos=1)
        sent += 1
        if sent % 1000 == 0:
            print(f"sent {sent} messages (data time {ts})")

    for _ in range(100):
        if sent_ok["n"] >= sent:
            break
        time.sleep(0.1)
    print(f"Done: sent {sent}, confirmed by AWS {sent_ok['n']}")
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()