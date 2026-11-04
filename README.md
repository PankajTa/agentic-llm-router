# Agentic LLM Router

A policy-first FastAPI routing service for agentic applications. It classifies a
request into a task and SLM/LLM tier, filters deployments against hard policy
constraints, ranks eligible models by measured quality, reliability, latency,
and estimated cost, then uses bounded LiteLLM failover.

The router chooses and calls text-generation models; it does not execute tools,
decide business policy, or perform Saga/circuit-breaker actions. Keep those
operations in the orchestrator and deterministic policy service.

## Routing flow

1. Classify the task using explicit request metadata or the deterministic rules
   classifier. Inject a JEV/SLM `TaskClassifier` through `create_app(classifier=...)`
   to use a trained classifier without changing the router.
2. Exclude deployments that are unapproved, disabled, unhealthy, incompatible
   with the task/tools/context/privacy/region, below the quality floor, over the
   latency limit, or over the request's estimated cost budget.
3. Rank remaining deployments by task quality, reliability, latency, cost, and
   the requested SLM/LLM tier. A requested model is only a preference; it never
   bypasses eligibility policy.
4. Invoke models through LiteLLM and try at most `MAX_FALLBACK_ATTEMPTS`
   deployments. Retryable provider failures update ephemeral health state.
5. Emit a routing event without prompt content. Configure Kafka for durable
   telemetry; otherwise events are logged.

Costs are estimates from registry prices and the requested maximum output
tokens. Keep registry quality, latency, cost, privacy, and availability data
current and based on representative workload evaluations.

## Run locally

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --group dev
cp .env.example .env
uv run agentic-llm-router
```

The empty initial registry is intentional. Register an approved deployment
before routing traffic:

```bash
curl -X PUT http://localhost:8000/admin/models/example-small \
  -H "X-Admin-Key: $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model_id": "example-small",
    "provider": "openai",
    "provider_model_id": "openai/YOUR_APPROVED_MODEL",
    "tier": "slm",
    "task_capabilities": ["summarization", "classification"],
    "modalities": ["text"],
    "context_window": 8192,
    "max_output_tokens": 1024,
    "quality_by_task": {"summarization": 0.85, "classification": 0.9},
    "latency_p95_ms": 700,
    "input_cost_per_million": 0.2,
    "output_cost_per_million": 0.8,
    "reliability": 0.99,
    "supports_tools": false,
    "regions": ["us-east-1"],
    "privacy_levels": ["public"],
    "approved": true,
    "enabled": true
  }'
```

Use the provider's documented LiteLLM model identifier and configure its
credentials through the provider's standard environment variables or your
secrets manager. Never store provider credentials in model registry records.
If `DATABASE_URL` is set, registry entries are persisted in PostgreSQL;
otherwise they are held in memory and lost on restart.

## API

- `POST /v1/chat/completions` — OpenAI-compatible non-streaming chat request
  with the configured bearer key in the `Authorization` header and optional
  router fields: `task`, `tenant_id`, `risk`, `privacy_level`, `allowed_regions`,
  `max_cost_usd`, `max_latency_ms`, `min_quality`,
  `max_output_tokens`, and `require_tools`. Set `model` to `auto` (default) or
  an internal model ID to express a preference.
- `POST /v1/route` — router-native request with the same bearer-key
  authentication; returns the selected deployment, completion, tier, attempts,
  risk/approval marker, and estimated cost.
- `GET /admin/models`, `PUT /admin/models/{model_id}` — inspect and update the
  model registry. Both require `X-Admin-Key`; administration is disabled unless
  `ADMIN_API_KEY` is configured.
- `GET /health/live`, `GET /health/ready` — liveness and registry readiness.
- `GET /docs` — interactive OpenAPI documentation.

Streaming is explicitly rejected rather than silently returning a
non-streaming response. Multimodal payload processing, embeddings, reranking,
and agent orchestration belong behind separate model interfaces/services.
High/critical-risk suggestions are marked as requiring human approval and are
not authorization to execute an action; validate them with deterministic
policy and human approval before downstream execution. The router enforces
minimum measured-quality floors of 0.65, 0.85, and 0.95 for medium, high, and
critical risk respectively.

## Configuration and infrastructure

Copy `.env.example` and configure:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Optional PostgreSQL registry, using `postgresql+asyncpg://...`. |
| `ROUTER_API_KEYS` | Comma-separated bearer keys accepted by routing endpoints; routing is disabled if unset. |
| `ADMIN_API_KEY` | Protects model registry administration; use a secret manager. |
| `REDIS_URL` | Optional Redis health/circuit-breaker state and cooldowns. |
| `KAFKA_BOOTSTRAP_SERVERS` | Optional Kafka brokers for durable routing events. |
| `KAFKA_TOPIC` | Kafka topic for routing events. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Optional OTLP/gRPC collector endpoint for FastAPI traces. |
| `MAX_FALLBACK_ATTEMPTS` | Maximum distinct deployments attempted per request. |
| `HEALTH_FAILURE_COOLDOWN_SECONDS` | Redis circuit-breaker cooldown. |
| Provider credentials | Supplied through provider environment variables/secrets. |

The service exports OpenTelemetry FastAPI traces when
`OTEL_EXPORTER_OTLP_ENDPOINT` points to an OTLP/gRPC collector. Kafka events
include request/tenant IDs, task, model IDs, attempts,
outcome, latency, and estimated cost; they do not include prompts or model
responses.

## Test, lint, and build

```bash
uv run pytest
uv run ruff check .
uv build
```

## Container and AWS ECS deployment

Build and run the service with Docker:

```bash
docker build -t agentic-llm-router .
docker run --rm -p 8000:8000 \
  -e ROUTER_API_KEYS="$ROUTER_API_KEYS" \
  -e ADMIN_API_KEY="$ADMIN_API_KEY" \
  -e OPENAI_API_KEY="$OPENAI_API_KEY" \
  agentic-llm-router
```

`infrastructure/ecs/task-definition.json` is the ECS container definition
template; Terraform renders and registers it. `infrastructure/terraform`
creates the ECR repository, ECS cluster, task execution role, logs, task
definition, and Fargate service in an existing VPC. Supply private subnets,
service security groups, and Secrets Manager secret ARNs for `DATABASE_URL`,
`ADMIN_API_KEY`, `REDIS_URL`, `KAFKA_BOOTSTRAP_SERVERS`, and provider keys as
needed, including `ROUTER_API_KEYS`. Configure ingress in the supplied security
group or through a load-balancer layer with TLS.

Initialize remote Terraform state and provision the ECR repository once with
`deploy_service=false`; then push a container image and apply again with
`deploy_service=true`. The GitLab pipeline builds/tests the image and applies
the ECS workload on the default branch. Configure GitLab AWS OIDC role
assumption, `AWS_ACCOUNT_ID`, `AWS_REGION`, `TF_VAR_subnet_ids`,
`TF_VAR_security_group_ids`, and `TF_VAR_container_secrets` in GitLab CI; see
the remaining inputs in `infrastructure/terraform/variables.tf`. Configure
secret ARNs with individual `name`/`valueFrom` entries. Give the task execution
role access to those Secrets Manager secrets and configure `TF_VAR_kms_key_arns`
when customer-managed KMS keys are used. Ensure the private subnets
have outbound connectivity to the selected model providers and AWS APIs. Do
not put long-lived AWS keys in the repository. The pipeline deploys directly
from its protected runner instead of SSHing into a newly created EC2 instance
to run Terraform.

## Scope and rollout

The implemented MVP provides a replaceable classifier port with a deterministic
rules classifier, PostgreSQL/in-memory registry, hard eligibility policy,
weighted model scoring, LiteLLM invocation/failover, optional Redis health
state, optional Kafka event publishing, and ECS deployment scaffolding. Add a
trained JEV/SLM classifier only after measuring its classification accuracy,
latency, and cost against the rules baseline. Shadow-test registry/score changes
and enforce tenant budgets, quality floors, privacy rules, and human approval
before enabling adaptive selection or actions.