data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

data "aws_vpc" "selected" {
  default = var.vpc_id == null ? true : null
  id      = var.vpc_id
}

resource "aws_security_group" "host" {
  name_prefix = "${var.name_prefix}-host-"
  vpc_id      = data.aws_vpc.selected.id
  dynamic "ingress" {
    for_each = var.ssh_cidr != "" && var.key_name != "" ? [var.ssh_cidr] : []
    content {
      protocol    = "tcp"
      from_port   = 22
      to_port     = 22
      cidr_blocks = [ingress.value]
    }
  }
  egress {
    protocol    = "-1"
    from_port   = 0
    to_port     = 0
    cidr_blocks = ["0.0.0.0/0"]
  }
}

locals {
  hosts = setunion(toset(["dev-host"]), local.demo_roles)
  aws_config = templatefile("${path.module}/templates/config.tftpl", {
    roles  = { for name, role in aws_iam_role.app : name => role.arn }
    region = var.aws_region
  })
  env_file = templatefile("${path.module}/templates/env.tftpl", {
    region      = var.aws_region
    ingress     = aws_cloudwatch_event_bus.ingress.name
    domain      = { name = aws_cloudwatch_event_bus.domain.name, arn = aws_cloudwatch_event_bus.domain.arn }
    archive     = aws_cloudwatch_event_archive.domain.arn
    quarantine  = aws_sqs_queue.quarantine.url
    queues      = { for name, queue in aws_sqs_queue.work : name => queue.url }
    dlqs        = { for name, queue in aws_sqs_queue.dlq : name => queue.url }
    rules       = { for name, rule in aws_cloudwatch_event_rule.route : name => rule.arn }
    ops         = aws_sns_topic.ops.arn
    registry    = aws_dynamodb_table.registry.name
    ledger      = aws_dynamodb_table.ledger.name
    idempotency = aws_dynamodb_table.idempotency.name
  })
}

resource "aws_iam_instance_profile" "host" {
  for_each = local.hosts
  name     = "${var.name_prefix}-${each.key}"
  role     = each.key == "dev-host" ? aws_iam_role.host.name : aws_iam_role.app[each.key].name
}

resource "aws_launch_template" "host" {
  for_each               = local.hosts
  name_prefix            = "${var.name_prefix}-${each.key}-"
  image_id               = data.aws_ssm_parameter.al2023.value
  instance_type          = "t3.micro"
  key_name               = var.key_name == "" ? null : var.key_name
  vpc_security_group_ids = [aws_security_group.host.id]
  iam_instance_profile {
    name = aws_iam_instance_profile.host[each.key].name
  }
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
    http_endpoint               = "enabled"
  }
  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size = 20
      volume_type = "gp3"
      encrypted   = true
    }
  }
  user_data = base64encode(templatefile("${path.module}/templates/user_data.sh.tftpl", {
    config = each.key == "dev-host" ? local.aws_config : ""
    env    = local.env_file
  }))
}

resource "aws_instance" "host" {
  for_each  = local.hosts
  subnet_id = var.subnet_id
  launch_template {
    id      = aws_launch_template.host[each.key].id
    version = aws_launch_template.host[each.key].latest_version
  }
  tags = { Name = "${var.name_prefix}-${each.key}" }
}
