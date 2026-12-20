import json
from decimal import Decimal


import boto3
import os

dynamodb = boto3.resource("dynamodb")
status_table = dynamodb.Table(os.environ.get("STATUS_TABLE", "compressor_status"))
alerts_table = dynamodb.Table(os.environ.get("ALERTS_TABLE", "leak_alerts"))
state_table = dynamodb.Table(os.environ.get("STATE_TABLE", "detector_state"))

ALARM_KEY = -1  # the special row where the detector keeps "alarm is on"


def to_json(value):
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError


def alarm_is_on(compressor_id):
    row = state_table.get_item(
        Key={"compressor_id": compressor_id, "bucket": ALARM_KEY}
    ).get("Item")
    return bool(row and row.get("alarm_active"))


def lambda_handler(event, context):
    path = event.get("rawPath", "")
    if path.endswith("/alerts"):
        items = alerts_table.scan()["Items"]
        items.sort(key=lambda item: item["timestamp"], reverse=True)
        items = items[:50]
    else:
        items = status_table.scan()["Items"]
        items.sort(key=lambda item: item["compressor_id"])
        for item in items:
            item["alarm_active"] = alarm_is_on(item["compressor_id"])

    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(items, default=to_json),
    }