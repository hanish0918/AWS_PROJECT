resource "aws_dynamodb_table" "registry" {
  name                        = "${var.name_prefix}-schema-registry"
  billing_mode                = "PAY_PER_REQUEST"
  deletion_protection_enabled = var.deletion_protection
  hash_key                    = "eventType"
  range_key                   = "version"

  attribute {
    name = "eventType"
    type = "S"
  }
  attribute {
    name = "version"
    type = "S"
  }
  server_side_encryption {
    enabled = true
  }
  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_dynamodb_table" "ledger" {
  name                        = "${var.name_prefix}-event-ledger"
  billing_mode                = "PAY_PER_REQUEST"
  deletion_protection_enabled = var.deletion_protection
  hash_key                    = "eventId"
  range_key                   = "stage"

  dynamic "attribute" {
    for_each = toset(["eventId", "stage", "correlationId", "ts", "eventType", "failureStatus", "failureTimestamp"])
    content {
      name = attribute.value
      type = "S"
    }
  }

  global_secondary_index {
    name               = "correlation-index"
    hash_key           = "correlationId"
    range_key          = "ts"
    projection_type    = "INCLUDE"
    non_key_attributes = ["runId", "status", "detailType", "consumer", "errorCode", "attempts"]
  }
  global_secondary_index {
    name               = "eventtype-index"
    hash_key           = "eventType"
    range_key          = "ts"
    projection_type    = "INCLUDE"
    non_key_attributes = ["correlationId", "schemaVersion", "runId"]
  }
  global_secondary_index {
    name               = "failure-index"
    hash_key           = "failureStatus"
    range_key          = "failureTimestamp"
    projection_type    = "INCLUDE"
    non_key_attributes = ["runId", "correlationId", "errorCode", "consumer", "detailType"]
  }

  ttl {
    attribute_name = "expiresAt"
    enabled        = true
  }
  server_side_encryption {
    enabled = true
  }
  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_dynamodb_table" "idempotency" {
  name                        = "${var.name_prefix}-idempotency"
  billing_mode                = "PAY_PER_REQUEST"
  deletion_protection_enabled = var.deletion_protection
  hash_key                    = "key"

  attribute {
    name = "key"
    type = "S"
  }
  ttl {
    attribute_name = "expiresAt"
    enabled        = true
  }
  server_side_encryption {
    enabled = true
  }
}
