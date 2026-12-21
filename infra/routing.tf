data "aws_caller_identity" "current" {}

locals {
  consumers = setsubtract(keys(local.receive_limits), ["intake"])
  routes = merge(
    { ingress-catch-all = "intake" },
    { for name in local.consumers : name => name },
    { for name in local.consumers : "${name}-replay" => name }
  )
  rule_arns = {
    for name, destination in local.routes :
    destination => aws_cloudwatch_event_rule.route[name].arn...
  }
}

resource "aws_cloudwatch_event_rule" "route" {
  for_each = local.routes

  name           = "${var.name_prefix}-${each.key}"
  event_bus_name = each.value == "intake" ? aws_cloudwatch_event_bus.ingress.name : aws_cloudwatch_event_bus.domain.name
  event_pattern = each.value == "intake" ? jsonencode({
    account = [data.aws_caller_identity.current.account_id]
  }) : file("${path.module}/patterns/${replace(each.key, "-", "_")}.json")
}

resource "aws_cloudwatch_event_target" "route" {
  for_each = aws_cloudwatch_event_rule.route

  event_bus_name = each.value.event_bus_name
  rule           = each.value.name
  arn            = local.routes[each.key] == "audit" ? aws_sns_topic.audit.arn : aws_sqs_queue.work[local.routes[each.key]].arn

  dead_letter_config {
    arn = aws_sqs_queue.dlq["eb-delivery"].arn
  }
  retry_policy {
    maximum_retry_attempts       = 10
    maximum_event_age_in_seconds = 3600
  }

  depends_on = [aws_sqs_queue_policy.work, aws_sqs_queue_policy.delivery, aws_sns_topic_policy.audit]
}

resource "aws_sqs_queue_policy" "work" {
  for_each = aws_sqs_queue.work

  queue_url = each.value.url
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = each.key == "audit" ? "sns.amazonaws.com" : "events.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = each.value.arn
      Condition = { ArnEquals = {
        "aws:SourceArn" = each.key == "audit" ? [aws_sns_topic.audit.arn] : local.rule_arns[each.key]
      } }
    }]
  })
}

resource "aws_sqs_queue_policy" "delivery" {
  queue_url = aws_sqs_queue.dlq["eb-delivery"].url
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.dlq["eb-delivery"].arn
      Condition = { ArnEquals = { "aws:SourceArn" = values(aws_cloudwatch_event_rule.route)[*].arn } }
    }]
  })
}

resource "aws_sns_topic_policy" "audit" {
  arn = aws_sns_topic.audit.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.audit.arn
      Condition = { ArnEquals = { "aws:SourceArn" = local.rule_arns["audit"] } }
    }]
  })
}
