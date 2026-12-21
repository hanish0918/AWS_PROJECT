locals {
  receive_limits = merge({
    intake  = 5
    fraud   = 3
    billing = 3
    audit   = 3
  }, local.analytics_queues)
  dlq_names = toset(concat(keys(local.receive_limits), ["eb-delivery"]))
}

resource "aws_sqs_queue" "dlq" {
  for_each = local.dlq_names

  name                       = "${var.name_prefix}-${each.key}-dlq"
  visibility_timeout_seconds = 60
  message_retention_seconds  = 1209600
  max_message_size           = 1048576
  sqs_managed_sse_enabled    = true
}

resource "aws_sqs_queue" "work" {
  for_each = local.receive_limits

  name                       = "${var.name_prefix}-${each.key}-queue"
  visibility_timeout_seconds = 60
  message_retention_seconds  = 345600
  receive_wait_time_seconds  = each.key == "intake" ? 20 : 0
  max_message_size           = 1048576
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq[each.key].arn
    maxReceiveCount     = each.value
  })
}

resource "aws_sqs_queue" "quarantine" {
  name                       = "${var.name_prefix}-quarantine-queue"
  visibility_timeout_seconds = 60
  message_retention_seconds  = 1209600
  max_message_size           = 1048576
  sqs_managed_sse_enabled    = true
}

resource "aws_sns_topic" "ops" {
  name = "${var.name_prefix}-ops-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.ops.arn
  protocol  = "email"
  endpoint  = trimspace(var.alert_email)
}

resource "aws_sns_topic" "audit" {
  name = "${var.name_prefix}-domain-audit-topic"
}

resource "aws_sns_topic_subscription" "audit" {
  topic_arn            = aws_sns_topic.audit.arn
  protocol             = "sqs"
  endpoint             = aws_sqs_queue.work["audit"].arn
  raw_message_delivery = true
}
