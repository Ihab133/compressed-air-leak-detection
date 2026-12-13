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