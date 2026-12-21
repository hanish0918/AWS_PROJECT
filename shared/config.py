import os
from dataclasses import dataclass


def require_env(*names: str) -> tuple[str, ...]:
    missing = [name for name in names if not os.getenv(name, "").strip()]
    if missing:
        raise ValueError("Missing environment variables: " + ", ".join(missing))
    return tuple(os.environ[name] for name in names)


@dataclass(frozen=True)
class Config:
    region: str
    resources: dict[str, str]
    ledger_ttl_days: int
    log_level: str
    allow_fault_injection: bool


def load_config(*required: str) -> Config:
    """Each service requests only the resources it uses."""
    region, *values = require_env("AWS_REGION", *required)
    days = os.getenv("LEDGER_TTL_DAYS", "90")
    if not days.isdecimal():
        raise ValueError("LEDGER_TTL_DAYS must be a non-negative integer")
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("Invalid LOG_LEVEL")
    fault = os.getenv("ALLOW_FAULT_INJECTION", "false").lower()
    if fault not in {"true", "false"}:
        raise ValueError("ALLOW_FAULT_INJECTION must be true or false")
    return Config(
        region,
        dict(zip(required, values, strict=True)),
        int(days),
        level,
        fault == "true",
    )
