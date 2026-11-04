variable "aws_region" {
  description = "AWS region for the ECS service."
  type        = string
}

variable "subnet_ids" {
  description = "Private subnets for the Fargate service."
  type        = list(string)
  default     = []
}

variable "security_group_ids" {
  description = "Security groups attached to the ECS tasks."
  type        = list(string)
  default     = []
}

variable "container_secrets" {
  description = "ECS container secret references; values must be Secrets Manager ARNs."
  type = list(object({
    name      = string
    valueFrom = string
  }))
  default = []
}

variable "kms_key_arns" {
  description = "Optional customer-managed KMS key ARNs used to encrypt container secrets."
  type        = list(string)
  default     = []
}

variable "image_tag" {
  description = "Immutable container image tag to deploy."
  type        = string
  default     = "bootstrap"
}

variable "deploy_service" {
  description = "Create the task definition and ECS service after the image is pushed."
  type        = bool
  default     = true
}

variable "desired_count" {
  description = "Number of Fargate tasks."
  type        = number
  default     = 1
  validation {
    condition     = var.desired_count >= 1
    error_message = "desired_count must be at least one."
  }
}

variable "task_cpu" {
  description = "Fargate task CPU units."
  type        = number
  default     = 1024
}

variable "task_memory" {
  description = "Fargate task memory in MiB."
  type        = number
  default     = 2048
}

variable "service_name" {
  description = "Name prefix for ECS and supporting resources."
  type        = string
  default     = "agentic-llm-router"
}

variable "container_port" {
  description = "FastAPI container port."
  type        = number
  default     = 8000
}
