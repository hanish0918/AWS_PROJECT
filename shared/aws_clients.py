import boto3
from botocore.config import Config

from shared.config import require_env


def client_config() -> Config:
    # Botocore normalizes the retry dictionary in place during client creation.
    return Config(
        retries={"mode": "adaptive", "max_attempts": 5},
        connect_timeout=5,
        read_timeout=25,
    )


def session(region: str | None = None) -> boto3.Session:
    # Boto3 uses AWS_PROFILE when supplied and the default chain otherwise.
    return boto3.Session(region_name=region or require_env("AWS_REGION")[0])


def client(service: str):
    return session().client(service, config=client_config())
