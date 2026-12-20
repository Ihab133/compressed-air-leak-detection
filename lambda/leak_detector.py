import os
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

# Settings. Change them here, or set Lambda environment variables.
WINDOW_HOURS = float(os.environ.get("WINDOW_HOURS", "3"))
ALARM_BELOW = float(os.environ.get("ALARM_BELOW", "0.05"))
CLEAR_ABOVE = float(os.environ.get("CLEAR_ABOVE", "0.10"))
MIN_COVERAGE = float(os.environ.get("MIN_COVERAGE", "0.9"))
SECONDS_BETWEEN_READINGS = 10
OFF_BELOW_AMPS = 1.0
BUCKET_SECONDS = 300
ALARM_KEY = -1  # special row in the state table that remembers "alarm is on"

dynamodb = boto3.resource("dynamodb")
state = dynamodb.Table(os.environ.get("STATE_TABLE", "detector_state"))
alerts = dynamodb.Table(os.environ.get("ALERTS_TABLE", "leak_alerts"))
sns = boto3.client("sns")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN")


def add_reading(compressor_id, bucket, is_off):
    state.update_item(
        Key={"compressor_id": compressor_id, "bucket": bucket},
        UpdateExpression="ADD readings :one, off_readings :off",
        ExpressionAttributeValues={":one": 1, ":off": is_off},
    )


def read_window(compressor_id, first_bucket, last_bucket):
    result = state.query(
        KeyConditionExpression=Key("compressor_id").eq(compressor_id)
        & Key("bucket").between(first_bucket, last_bucket)
    )
    return result["Items"]


def switch_alarm(compressor_id, turn_on):
    """Flip the alarm flag. Returns True only if the flag really changed."""
    try:
        state.update_item(
            Key={"compressor_id": compressor_id, "bucket": ALARM_KEY},
            UpdateExpression="SET alarm_active = :new",
            ConditionExpression=(
                "attribute_not_exists(alarm_active) OR alarm_active = :old"
                if turn_on
                else "alarm_active = :old"
            ),
            ExpressionAttributeValues={":new": turn_on, ":old": not turn_on},
        )
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def notify(compressor_id, timestamp, off_share):
    """Send an email through SNS. A failure here must never stop the detector."""
    if not SNS_TOPIC_ARN:
        return
    try:
        sns.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=f"Leak alarm: {compressor_id} is not resting",
            Message=(
                f"Compressor {compressor_id} raised a not-resting alarm.\n\n"
                f"Data time: {timestamp}\n"
                f"Share of time switched off in the last {WINDOW_HOURS:g} hours: "
                f"{off_share * 100:.1f} percent (alarm below {ALARM_BELOW * 100:.0f} percent).\n\n"
                "A healthy compressor rests about half of the time. "
                "A compressor that stops resting often has a compressed air leak."
            ),
        )
    except ClientError as error:
        print(f"Could not send notification: {error}")


def lambda_handler(event, context):
    if "Motor_current" not in event:
        return {"status": "skipped", "reason": "no Motor_current in message"}

    compressor_id = event["compressor_id"]
    moment = datetime.fromisoformat(event["timestamp"]).replace(tzinfo=timezone.utc)
    bucket = int(moment.timestamp()) // BUCKET_SECONDS
    is_off = 1 if float(event["Motor_current"]) < OFF_BELOW_AMPS else 0

    add_reading(compressor_id, bucket, is_off)

    buckets_in_window = int(WINDOW_HOURS * 3600 / BUCKET_SECONDS)
    items = read_window(compressor_id, bucket - buckets_in_window + 1, bucket)
    readings = sum(int(item["readings"]) for item in items)
    off_readings = sum(int(item.get("off_readings", 0)) for item in items)

    expected = WINDOW_HOURS * 3600 / SECONDS_BETWEEN_READINGS
    if readings < MIN_COVERAGE * expected:
        return {"status": "not enough data yet", "readings": readings}

    off_share = off_readings / readings

    if off_share < ALARM_BELOW:
        if switch_alarm(compressor_id, True):
            alerts.put_item(
                Item={
                    "compressor_id": compressor_id,
                    "timestamp": event["timestamp"],
                    "alert_type": "not_resting",
                    "off_share": Decimal(str(round(off_share, 4))),
                    "window_hours": Decimal(str(WINDOW_HOURS)),
                    "threshold": Decimal(str(ALARM_BELOW)),
                }
            )
            notify(compressor_id, event["timestamp"], off_share)
            return {"status": "ALARM", "off_share": off_share}
        return {"status": "alarm already on", "off_share": off_share}

    if off_share > CLEAR_ABOVE:
        switch_alarm(compressor_id, False)

    return {"status": "ok", "off_share": off_share}