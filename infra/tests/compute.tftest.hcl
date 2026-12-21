# Terraform 1.9+ for plan-time mock values.
mock_provider "aws" {
  override_during = plan
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/offline" }
  }
  mock_resource "aws_cloudwatch_event_bus" {
    defaults = { arn = "arn:aws:events:ap-south-1:123456789012:event-bus/offline" }
  }
  mock_resource "aws_cloudwatch_event_rule" {
    defaults = { arn = "arn:aws:events:ap-south-1:123456789012:rule/offline" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:ap-south-1:123456789012:offline" }
  }
  mock_resource "aws_cloudwatch_event_archive" {
    defaults = { arn = "arn:aws:events:ap-south-1:123456789012:archive/offline" }
  }
  mock_resource "aws_sqs_queue" {
    defaults = { arn = "arn:aws:sqs:ap-south-1:123456789012:offline", url = "https://example.com/queue" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0123456789abcdef0" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

variables {
  alert_email = "offline@example.com"
}

run "default_host" {
  command = plan
  assert {
    condition     = !strcontains(output.aws_config, "[profile analytics]") && !strcontains(output.env_file, "ANALYTICS_QUEUE_URL=") && strcontains(output.aws_config, "[profile schema-admin]") && strcontains(output.env_file, "FRAUD_RULE_ARN=")
    error_message = "Profiles and environment must match enabled roles and queues."
  }
  assert {
    condition     = keys(aws_instance.host) == ["dev-host"] && length(aws_iam_role.app) == 8 && !contains(keys(aws_iam_role.app), "analytics")
    error_message = "The default deployment needs one host and eight application roles."
  }
}

run "demo_hosts" {
  command = plan
  variables {
    enable_multi_ec2_demo     = true
    enable_analytics_consumer = true
  }
  assert {
    condition     = strcontains(output.aws_config, "[profile analytics]") && strcontains(output.env_file, "ANALYTICS_QUEUE_URL=") && strcontains(output.aws_config, "[profile schema-admin]") && strcontains(output.env_file, "FRAUD_RULE_ARN=")
    error_message = "Profiles and environment must match enabled roles and queues."
  }
  assert {
    condition     = keys(aws_instance.host) == ["dev-host", "fraud", "producer"] && contains(keys(aws_iam_role.app), "analytics")
    error_message = "The demo needs both extra hosts and the enabled analytics role."
  }
}
