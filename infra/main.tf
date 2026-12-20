terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = "eu-north-1"
}

# ---------- DynamoDB tables ----------
resource "aws_dynamodb_table" "status" {
  name         = "compressor_status_tf"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "compressor_id"

  attribute {
    name = "compressor_id"
    type = "S"
  }
}

resource "aws_dynamodb_table" "alerts" {
  name         = "leak_alerts_tf"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "compressor_id"
  range_key    = "timestamp"

  attribute {
    name = "compressor_id"
    type = "S"
  }

  attribute {
    name = "timestamp"
    type = "S"
  }
}

resource "aws_dynamodb_table" "detector_state" {
  name         = "detector_state_tf"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "compressor_id"
  range_key    = "bucket"

  attribute {
    name = "compressor_id"
    type = "S"
  }

  attribute {
    name = "bucket"
    type = "N"
  }
}

# ---------- S3 bucket ----------
resource "aws_s3_bucket" "readings" {
  bucket = "ihab-leak-detection-readings-tf-2026"
}

resource "aws_s3_bucket_public_access_block" "readings" {
  bucket                  = aws_s3_bucket.readings.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ---------- IAM role for the detector Lambda ----------
resource "aws_iam_role" "detector" {
  name = "leak_detector_role_tf"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "detector_logs" {
  role       = aws_iam_role.detector.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "detector_data" {
  name = "detector-data-access"
  role = aws_iam_role.detector.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:UpdateItem", "dynamodb:Query", "dynamodb:GetItem"]
        Resource = aws_dynamodb_table.detector_state.arn
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem"]
        Resource = aws_dynamodb_table.alerts.arn
      },
      # NEW: allowed to send emails through this one topic only
      {
        Effect   = "Allow"
        Action   = ["sns:Publish"]
        Resource = aws_sns_topic.alerts.arn
      }
    ]
  })
}

# ---------- IAM role for the API Lambda ----------
resource "aws_iam_role" "api" {
  name = "leak_api_role_tf"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "api_logs" {
  role       = aws_iam_role.api.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "api_data" {
  name = "api-data-access"
  role = aws_iam_role.api.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:Scan"]
        Resource = [aws_dynamodb_table.status.arn, aws_dynamodb_table.alerts.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem"]
        Resource = aws_dynamodb_table.detector_state.arn
      }
    ]
  })
}

# ---------- detector Lambda ----------
data "archive_file" "detector" {
  type        = "zip"
  source_file = "${path.module}/../lambda/leak_detector.py"
  output_path = "${path.module}/leak_detector.zip"
}

resource "aws_lambda_function" "detector" {
  function_name    = "leak_detector_tf"
  role             = aws_iam_role.detector.arn
  runtime          = "python3.12"
  handler          = "leak_detector.lambda_handler"
  filename         = data.archive_file.detector.output_path
  source_code_hash = data.archive_file.detector.output_base64sha256
  timeout          = 10

  environment {
    variables = {
      STATE_TABLE   = aws_dynamodb_table.detector_state.name
      ALERTS_TABLE  = aws_dynamodb_table.alerts.name
      SNS_TOPIC_ARN = aws_sns_topic.alerts.arn # NEW
    }
  }
}

# ---------- IoT rule: real-data messages go to the detector ----------
resource "aws_iot_topic_rule" "not_resting" {
  name        = "detect_not_resting_tf"
  enabled     = true
  sql         = "SELECT * FROM 'factory/compressors/+' WHERE source = 'MetroPT-3'"
  sql_version = "2016-03-23"

  lambda {
    function_arn = aws_lambda_function.detector.arn
  }
}

resource "aws_lambda_permission" "iot_invoke_detector" {
  statement_id  = "AllowIoTInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.detector.function_name
  principal     = "iot.amazonaws.com"
  source_arn    = aws_iot_topic_rule.not_resting.arn
}

# ---------- API Lambda ----------
data "archive_file" "api" {
  type        = "zip"
  source_file = "${path.module}/../lambda/leak_api.py"
  output_path = "${path.module}/leak_api.zip"
}

resource "aws_lambda_function" "api" {
  function_name    = "leak_api_tf"
  role             = aws_iam_role.api.arn
  runtime          = "python3.12"
  handler          = "leak_api.lambda_handler"
  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256
  timeout          = 10

  environment {
    variables = {
      STATUS_TABLE = aws_dynamodb_table.status.name
      ALERTS_TABLE = aws_dynamodb_table.alerts.name
      STATE_TABLE  = aws_dynamodb_table.detector_state.name
    }
  }
}

# ---------- API Gateway ----------
resource "aws_apigatewayv2_api" "api" {
  name          = "leak-detection-api-tf"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "compressors" {
  api_id    = aws_apigatewayv2_api.api.id
  route_key = "GET /compressors"
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

resource "aws_apigatewayv2_route" "alerts" {
  api_id    = aws_apigatewayv2_api.api.id
  route_key = "GET /alerts"
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.api.id
  name        = "$default"
  auto_deploy = true
}

resource "aws_lambda_permission" "apigw_invoke_api" {
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.api.execution_arn}/*/*"
}

output "api_url" {
  value = aws_apigatewayv2_api.api.api_endpoint
}

# ---------- role that lets IoT rules write to S3 and DynamoDB ----------
resource "aws_iam_role" "iot_rules" {
  name = "iot_rules_role_tf"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "iot.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "iot_rules" {
  name = "iot-rules-access"
  role = aws_iam_role.iot_rules.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = "${aws_s3_bucket.readings.arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem"]
        Resource = [aws_dynamodb_table.status.arn, aws_dynamodb_table.alerts.arn]
      }
    ]
  })
}

# ---------- Rule 1: save every message to S3 ----------
resource "aws_iot_topic_rule" "save_readings" {
  name        = "save_readings_to_s3_tf"
  enabled     = true
  sql         = "SELECT * FROM 'factory/compressors/+'"
  sql_version = "2016-03-23"

  s3 {
    bucket_name = aws_s3_bucket.readings.bucket
    key         = "raw/$${parse_time(\"yyyy-MM-dd\", timestamp())}/$${topic(3)}/$${timestamp()}.json"
    role_arn    = aws_iam_role.iot_rules.arn
  }
}

# ---------- Rule 2: keep the latest reading per compressor ----------
resource "aws_iot_topic_rule" "save_latest" {
  name        = "save_latest_to_dynamodb_tf"
  enabled     = true
  sql         = "SELECT * FROM 'factory/compressors/+'"
  sql_version = "2016-03-23"

  dynamodbv2 {
    role_arn = aws_iam_role.iot_rules.arn
    put_item {
      table_name = aws_dynamodb_table.status.name
    }
  }
}

# ---------- Rule 3: idle air flow (simulator compressors) ----------
resource "aws_iot_topic_rule" "idle_leak" {
  name        = "detect_idle_leak_tf"
  enabled     = true
  sql         = "SELECT * FROM 'factory/compressors/+' WHERE production_active = false AND flow_m3_min > 0.1"
  sql_version = "2016-03-23"

  dynamodbv2 {
    role_arn = aws_iam_role.iot_rules.arn
    put_item {
      table_name = aws_dynamodb_table.alerts.name
    }
  }
}

# ---------- IoT Thing, policy and attachments ----------
variable "certificate_arn" {
  description = "ARN of the existing IoT device certificate"
  type        = string
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

resource "aws_iot_policy" "device" {
  name = "compressor-sim-policy-tf"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["iot:Connect"]
        Resource = "arn:aws:iot:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:client/*"
      },
      {
        Effect   = "Allow"
        Action   = ["iot:Publish"]
        Resource = "arn:aws:iot:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:topic/factory/compressors/*"
      }
    ]
  })
}

resource "aws_iot_thing" "device" {
  name = "compressor-sim-tf"
}

resource "aws_iot_policy_attachment" "device" {
  policy = aws_iot_policy.device.name
  target = var.certificate_arn
}

resource "aws_iot_thing_principal_attachment" "device" {
  thing     = aws_iot_thing.device.name
  principal = var.certificate_arn
}

# ---------- email alerts ----------
variable "alert_email" {
  description = "Email address that receives the leak alarms"
  type        = string
}

resource "aws_sns_topic" "alerts" {
  name = "leak-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}