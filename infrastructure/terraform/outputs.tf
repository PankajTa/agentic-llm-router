output "ecr_repository_url" {
  description = "ECR URI used by the image build job."
  value       = aws_ecr_repository.router.repository_url
}

output "ecs_cluster_name" {
  description = "ECS cluster hosting the router."
  value       = aws_ecs_cluster.router.name
}

output "ecs_service_name" {
  description = "ECS service name, or null when bootstrapping the ECR repository."
  value       = try(aws_ecs_service.router[0].name, null)
}
