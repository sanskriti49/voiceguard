"""Validated service settings and principal definitions."""

import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field, SecretStr, model_validator

from .models import StrictModel
from .operations import Drift


class Principal(StrictModel):
    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{1,30}$")]
    key: SecretStr
    role: Literal["operator", "reviewer", "viewer"] = "operator"


class ServiceConfig(StrictModel):
    database: str = "reports/voiceguard.sqlite3"
    policy: str | None = None
    model: str | None = None
    principals: list[Principal] = Field(default_factory=list, max_length=20)
    max_request_bytes: Annotated[int, Field(ge=1024, le=32 * 1024 * 1024)] = 8 * 1024 * 1024
    max_streams: Annotated[int, Field(ge=1, le=128)] = 32
    max_stream_message: Annotated[int, Field(ge=1024, le=2**18)] = 32_768
    reorder_window: Annotated[int, Field(ge=1, le=64)] = 12
    idle_seconds: Annotated[float, Field(ge=0.1, le=3600)] = 90.0
    rate_per_minute: Annotated[int, Field(ge=1, le=60_000)] = 600
    workers: Annotated[int, Field(ge=1, le=16)] = 2
    queue: Annotated[int, Field(ge=1, le=128)] = 8
    mode: Literal["thread", "process"] = "thread"
    timeout: Annotated[float, Field(ge=0.05, le=120)] = 5.0
    allowed_origin: str | None = None
    asr_min: Annotated[float, Field(ge=0, le=1)] = 0.0
    silence_ms: Annotated[int, Field(ge=0, le=600_000)] = 0
    flag_interruptions: bool = False
    max_turn_ms: Annotated[int, Field(ge=0, le=600_000)] = 0
    drift: Drift = Field(default_factory=Drift)
    enable_judge: bool = False
    postgres_dsn: SecretStr | None = None
    redis_url: SecretStr | None = None
    redis_ttl_seconds: Annotated[int, Field(ge=10, le=86_400)] = 1200
    kafka_bootstrap: str | None = None
    kafka_topic: str = "voiceguard.audit"
    kafka_group: str = "voiceguard-workers"
    kafka_spool: str | None = None

    @model_validator(mode="after")
    def valid(self) -> "ServiceConfig":
        keys = [principal.key.get_secret_value() for principal in self.principals]
        names = {principal.name for principal in self.principals}
        if (
            len(keys) != len(set(keys))
            or len(names) != len(keys)
            or any(
                len(key) < 12
                or len(key) > 200
                or not all(c.isascii() and c.isalnum() or c in "-_" for c in key)
                for key in keys
            )
        ):
            raise ValueError("invalid principals")
        if (
            min(self.drift.baseline_seconds, self.drift.current_seconds, self.drift.min_samples)
            <= 0
        ):
            raise ValueError("invalid drift settings")
        if min(self.drift.psi_limit, self.drift.ks_limit, self.drift.rule_limit) <= 0:
            raise ValueError("invalid drift thresholds")
        if bool(self.kafka_bootstrap) != bool(self.kafka_spool):
            raise ValueError("Kafka requires a broker and a replay spool")
        return self


def load_config(
    path: Path | None, *, demo: bool = False, database: str | None = None, model: str | None = None
) -> ServiceConfig:
    raw = {}
    if path:
        with path.open("rb") as stream:
            data = stream.read(65_537)
        if len(data) > 65_536:
            raise ValueError("config too large")
        parsed = yaml.safe_load(data)
        if not isinstance(parsed, dict):
            raise ValueError("invalid config")
        raw.update(parsed)
    for key, variable in (
        ("database", "VOICEGUARD_DATABASE"),
        ("model", "VOICEGUARD_MODEL"),
        ("policy", "VOICEGUARD_POLICY"),
        ("postgres_dsn", "VOICEGUARD_POSTGRES_DSN"),
        ("redis_url", "VOICEGUARD_REDIS_URL"),
        ("kafka_bootstrap", "VOICEGUARD_KAFKA_BOOTSTRAP"),
        ("kafka_spool", "VOICEGUARD_KAFKA_SPOOL"),
    ):
        if value := os.getenv(variable):
            raw[key] = value
    if database:
        raw["database"] = database
    if model is not None:
        raw["model"] = model
    if credential := os.getenv("VOICEGUARD_API_KEY"):
        raw["principals"] = [{"name": "operator", "key": credential}]
    if demo and "principals" not in raw:
        raw["principals"] = [{"name": "demo-operator", "key": "voiceguard-local-demo"}]
    cfg = ServiceConfig.model_validate(raw)
    if not cfg.principals:
        raise ValueError("configure an API key")
    return cfg
