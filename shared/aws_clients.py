import boto3
from botocore.config import Config

CONFIG = Config(
    retries={"mode": "adaptive", "max_attempts": 5}, connect_timeout=5, read_timeout=25
)


def session(region: str) -> boto3.Session:
    # Boto3 uses AWS_PROFILE when supplied and the default chain otherwise.
    return boto3.Session(region_name=region)
