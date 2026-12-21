import signal
from pathlib import Path


def heartbeat():
    Path("/tmp/healthy").touch()


class ShutdownController:
    def __init__(self):
        self.requested = False
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._request)

    def _request(self, signum, frame):
        self.requested = True
