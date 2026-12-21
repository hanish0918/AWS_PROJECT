locals {
  demo_roles = var.enable_multi_ec2_demo ? toset(["producer", "fraud"]) : toset([])
  policies = merge({
    producer     = data.aws_iam_policy_document.producer.json
    validator    = data.aws_iam_policy_document.validator.json
    replay       = data.aws_iam_policy_document.replay.json
    recovery     = data.aws_iam_policy_document.recovery.json
    schema-admin = data.aws_iam_policy_document.schema_admin.json
  }, { for name, policy in data.aws_iam_policy_document.consumer : name => policy.json })
  roles          = toset(keys(local.policies))
  receive        = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
  worker_actions = concat(local.receive, ["sqs:GetQueueUrl"])
  ledger         = aws_dynamodb_table.ledger.arn
  # iam-exception: replay names are chosen at runtime
  replay_arn = "arn:aws:events:${var.aws_region}:${data.aws_caller_identity.current.account_id}:replay/*"
}

data "aws_iam_policy_document" "ec2" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "host" {
  name               = "${var.name_prefix}-dev-host-role"
  assume_role_policy = data.aws_iam_policy_document.ec2.json
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role = aws_iam_role.host.name
  # iam-exception: managed Session Manager permissions for dev-host
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "trust" {
  for_each = local.roles
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.host.arn]
    }
    dynamic "principals" {
      for_each = contains(local.demo_roles, each.key) ? [true] : []
      content {
        type        = "Service"
        identifiers = ["ec2.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role" "app" {
  for_each           = local.roles
  name               = "${var.name_prefix}-${each.key}-role"
  assume_role_policy = data.aws_iam_policy_document.trust[each.key].json
}

resource "aws_iam_role_policy" "app" {
  for_each = local.roles
  role     = aws_iam_role.app[each.key].name
  policy   = local.policies[each.key]
}

data "aws_iam_policy_document" "host" {
  statement {
    actions   = ["sts:AssumeRole"]
    resources = [for role in aws_iam_role.app : role.arn]
  }
}

resource "aws_iam_role_policy" "host" {
  role   = aws_iam_role.host.name
  policy = data.aws_iam_policy_document.host.json
}

data "aws_iam_policy_document" "producer" {
  statement {
    actions   = ["events:PutEvents"]
    resources = [aws_cloudwatch_event_bus.ingress.arn]
  }
}

data "aws_iam_policy_document" "validator" {
  statement {
    actions   = local.worker_actions
    resources = [aws_sqs_queue.work["intake"].arn]
  }
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.quarantine.arn]
  }
  statement {
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.ops.arn]
  }
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.registry.arn]
  }
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [local.ledger]
  }
  statement {
    actions   = ["events:PutEvents"]
    resources = [aws_cloudwatch_event_bus.domain.arn]
  }
}

data "aws_iam_policy_document" "consumer" {
  for_each = local.consumers
  statement {
    actions   = local.worker_actions
    resources = [aws_sqs_queue.work[each.key].arn]
  }
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [aws_dynamodb_table.idempotency.arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      # iam-exception: consumer owns only its key prefix
      values = ["${each.key}#*"]
    }
  }
  statement {
    actions   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [local.ledger]
  }
}

data "aws_iam_policy_document" "schema_admin" {
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.registry.arn]
  }
}

data "aws_iam_policy_document" "replay" {
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [local.ledger, "${local.ledger}/index/correlation-index", "${local.ledger}/index/eventtype-index", "${local.ledger}/index/failure-index"]
  }
  statement {
    actions   = ["dynamodb:PutItem"]
    resources = [local.ledger]
  }
  statement {
    actions   = ["events:PutEvents"]
    resources = [aws_cloudwatch_event_bus.domain.arn]
  }
  statement {
    actions   = ["events:StartReplay"]
    resources = [aws_cloudwatch_event_archive.domain.arn, aws_cloudwatch_event_bus.domain.arn, local.replay_arn]
  }
  statement {
    actions   = ["events:DescribeReplay", "events:CancelReplay"]
    resources = [local.replay_arn]
  }
  statement {
    actions = ["events:ListReplays"]
    # iam-exception: ListReplays has no resource scope
    resources = ["*"]
  }
}

data "aws_iam_policy_document" "recovery" {
  statement {
    actions   = local.receive
    resources = concat(values(aws_sqs_queue.dlq)[*].arn, [aws_sqs_queue.quarantine.arn])
  }
  statement {
    actions   = ["sqs:StartMessageMoveTask", "sqs:ListMessageMoveTasks", "sqs:CancelMessageMoveTask"]
    resources = values(aws_sqs_queue.dlq)[*].arn
  }
  statement {
    actions   = ["sqs:SendMessage", "sqs:GetQueueAttributes"]
    resources = values(aws_sqs_queue.work)[*].arn
  }
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [local.ledger]
  }
}
