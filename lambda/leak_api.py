import json
from decimal import Decimal

import boto3

dynamodb = boto3.resource("dynamodb")
status_table = dynamodb.Table("compressor_status")
alerts_table = dynamodb.Table("leak_alerts")


def to_json(value):
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError


def lambda_handler(event, context):
    path = event.get("rawPath", "")
    if path.endswith("/alerts"):
        items = alerts_table.scan()["Items"]
        items.sort(key=lambda item: item["timestamp"], reverse=True)
        items = items[:50]
    else:
        items = status_table.scan()["Items"]
        items.sort(key=lambda item: item["compressor_id"])

    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(items, default=to_json),
    }