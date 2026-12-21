locals {
  monitored_queues = merge(
    { for name, queue in aws_sqs_queue.dlq : "${name}-dlq" => queue.name },
    {
      quarantine = aws_sqs_queue.quarantine.name
      intake     = aws_sqs_queue.work["intake"].name
    }
  )
}

resource "aws_cloudwatch_metric_alarm" "queue" {
  for_each = var.enable_alarms ? local.monitored_queues : {}

  alarm_name          = "${each.value}-alarm"
  namespace           = "AWS/SQS"
  dimensions          = { QueueName = each.value }
  metric_name         = each.key == "intake" ? "ApproximateAgeOfOldestMessage" : "ApproximateNumberOfMessagesVisible"
  threshold           = each.key == "intake" ? 300 : 0
  comparison_operator = "GreaterThanThreshold"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.ops.arn]
}
