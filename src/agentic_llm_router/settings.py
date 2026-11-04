from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    model_catalog_json: str = "[]"
    router_api_keys: str = ""
    admin_api_key: str = ""
    redis_url: str = ""
    kafka_bootstrap_servers: str = ""
    kafka_topic: str = "router.telemetry"
    max_fallback_attempts: int = Field(default=3, gt=0)
    health_failure_cooldown_seconds: int = Field(default=60, gt=0)
    otel_exporter_otlp_endpoint: str = ""
