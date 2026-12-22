import random
import time

BATCH_BYTES = 250 * 1024
ENTRY_BYTES = 256 * 1024
MAX_ATTEMPTS = 5


class EntryTooLarge(ValueError):
    pass


class PutEventsError(Exception):
    def __init__(self, failed_entries, results=()):
        self.failed_entries = failed_entries
        self.results = list(results)
        super().__init__(f"{len(failed_entries)} entries failed to publish")


def entry_size(entry: dict) -> int:
    fields = [
        entry["Source"],
        entry["DetailType"],
        entry["Detail"],
        *entry.get("Resources", []),
    ]
    return sum(len(field.encode("utf-8")) for field in fields) + (
        14 if "Time" in entry else 0
    )


def put_events(client, entries) -> list[dict]:
    """Preflight all entries and return results in input order, even across retries."""
    entries = list(entries)
    sizes = [entry_size(entry) for entry in entries]
    if any(size >= ENTRY_BYTES for size in sizes):
        raise EntryTooLarge("EventBridge entry must be smaller than 256 KiB")
    results = [{} for _ in entries]
    batch = []
    total = 0
    for index, size in enumerate(sizes):
        if batch and (len(batch) == 10 or total + size > BATCH_BYTES):
            _send(client, entries, batch, results)
            batch = []
            total = 0
        batch.append(index)
        total += size
    if batch:
        _send(client, entries, batch, results)
    return results


def _send(client, entries, pending, results):
    for attempt in range(MAX_ATTEMPTS):
        if attempt:
            time.sleep(random.uniform(0, min(5, 0.2 * 2 ** (attempt - 1))))
        response = client.put_events(Entries=[entries[i] for i in pending])
        for i, result in zip(pending, response["Entries"], strict=True):
            results[i] = result
        if not response["FailedEntryCount"]:
            return
        pending = [i for i in pending if "ErrorCode" in results[i]]
    raise PutEventsError([entries[i] for i in pending], [results[i] for i in pending])
