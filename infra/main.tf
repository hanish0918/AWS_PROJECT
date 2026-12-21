terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.60, < 7.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

resource "aws_cloudwatch_event_bus" "ingress" {
  name = "${var.name_prefix}-ingress-bus"
}

resource "aws_cloudwatch_event_bus" "domain" {
  name = "${var.name_prefix}-domain-bus"
}

resource "aws_cloudwatch_event_archive" "domain" {
  name             = "${var.name_prefix}-domain-archive"
  event_source_arn = aws_cloudwatch_event_bus.domain.arn
  retention_days   = 7
  event_pattern    = file("${path.module}/patterns/archive.json")
}
