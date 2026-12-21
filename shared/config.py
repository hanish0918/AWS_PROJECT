import os


def require_env(*names: str) -> tuple[str, ...]:
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise ValueError("Missing environment variables: " + ", ".join(missing))
    return tuple(os.environ[name] for name in names)
