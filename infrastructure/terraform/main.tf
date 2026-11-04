resource "aws_ecr_repository" "router" {
  name                 = var.service_name
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecs_cluster" "router" {
  name = var.service_name
}

resource "aws_cloudwatch_log_group" "router" {
  name              = "/ecs/${var.service_name}"
  retention_in_days = 30
}

data "aws_iam_policy_document" "ecs_tasks_assume_role" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "task_execution" {
  name               = "${var.service_name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume_role.json
}

resource "aws_iam_role_policy_attachment" "task_execution" {
  role       = aws_iam_role.task_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "read_container_secrets" {
  count = length(var.container_secrets) > 0 ? 1 : 0
  name  = "${var.service_name}-read-secrets"
  role  = aws_iam_role.task_execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [{
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [for secret in var.container_secrets : secret.valueFrom]
      }],
      length(var.kms_key_arns) > 0 ? [{
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = var.kms_key_arns
      }] : []
    )
  })
}

resource "aws_ecs_task_definition" "router" {
  count                    = var.deploy_service ? 1 : 0
  family                   = var.service_name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.task_execution.arn

  container_definitions = templatefile("${path.module}/../ecs/task-definition.json", {
    family       = var.service_name
    image        = "${aws_ecr_repository.router.repository_url}:${var.image_tag}"
    port         = var.container_port
    aws_region   = var.aws_region
    log_group    = aws_cloudwatch_log_group.router.name
    secrets_json = jsonencode(var.container_secrets)
  })

  depends_on = [aws_iam_role_policy_attachment.task_execution]
}

resource "aws_ecs_service" "router" {
  count            = var.deploy_service ? 1 : 0
  name             = var.service_name
  cluster          = aws_ecs_cluster.router.id
  task_definition  = aws_ecs_task_definition.router[0].arn
  desired_count    = var.desired_count
  launch_type      = "FARGATE"
  platform_version = "LATEST"

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.subnet_ids
    security_groups  = var.security_group_ids
    assign_public_ip = false
  }

  lifecycle {
    precondition {
      condition = (
        length(var.subnet_ids) > 0
        && length(var.security_group_ids) > 0
      )
      error_message = "Set private subnet_ids and security_group_ids before deploying the ECS service."
    }
    ignore_changes = [desired_count]
  }

  depends_on = [
    aws_iam_role_policy.read_container_secrets,
    aws_cloudwatch_log_group.router,
  ]
}
