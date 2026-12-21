output "ingress_bus_name" {
  value = aws_cloudwatch_event_bus.ingress.name
}

output "ingress_bus_arn" {
  value = aws_cloudwatch_event_bus.ingress.arn
}

output "domain_bus_name" {
  value = aws_cloudwatch_event_bus.domain.name
}

output "domain_bus_arn" {
  value = aws_cloudwatch_event_bus.domain.arn
}

output "domain_archive_arn" {
  value = aws_cloudwatch_event_archive.domain.arn
}

output "queues" {
  value = { for name, queue in merge(aws_sqs_queue.work, { quarantine = aws_sqs_queue.quarantine }) :
    name => { url = queue.url, arn = queue.arn }
  }
}

output "dlqs" {
  value = { for name, queue in aws_sqs_queue.dlq :
    name => { url = queue.url, arn = queue.arn }
  }
}

output "ops_alert_topic_arn" {
  value = aws_sns_topic.ops.arn
}

output "domain_audit_topic_arn" {
  value = aws_sns_topic.audit.arn
}

output "schema_registry_table" {
  value = aws_dynamodb_table.registry.name
}

output "event_ledger_table" {
  value = aws_dynamodb_table.ledger.name
}

output "idempotency_table" {
  value = aws_dynamodb_table.idempotency.name
}

output "rules" {
  value = { for name, rule in aws_cloudwatch_event_rule.route : name => { name = rule.name, arn = rule.arn } }
}

output "role_arns" {
  value = merge({ dev-host = aws_iam_role.host.arn }, { for name, role in aws_iam_role.app : name => role.arn })
}

output "instance_ids" {
  value = { for name, instance in aws_instance.host : name => instance.id }
}

output "aws_config" {
  value = local.aws_config
}

output "env_file" {
  value     = local.env_file
  sensitive = false
}
