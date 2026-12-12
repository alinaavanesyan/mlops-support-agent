import fcntl
import json
import math
import os
from contextlib import contextmanager
from uuid import uuid4

from nimbusdesk.answers.client import ProviderError


class Budget:
    """File-locked, crash-safe reservations shared by all runs of an experiment."""

    def __init__(self, path, limit):
        self.path = path
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError("Positive budget required")
        self.limit = limit

    @contextmanager
    def transaction(self):
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = (
                json.loads(self.path.read_text())
                if self.path.exists()
                else {"limit_usd": self.limit, "known_usd": 0, "attempts": 0, "reserved": {}}
            )
            if data["limit_usd"] != self.limit:
                raise ValueError("Use the same budget for the entire experiment")
            yield data
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self.path)

    def reserve(self, model, size, config):
        p = config["pricing"]
        if p["model"] != model:
            raise ProviderError("unpriced_model")
        # Count even schema bytes as input tokens, with extra framing allowance.
        amount = (
            (size + 2048) * p["input_per_million"]
            + config["max_output_tokens"] * p["output_per_million"]
        ) / 1e6
        with self.transaction() as d:
            if d["known_usd"] + sum(d["reserved"].values()) + amount > self.limit:
                raise ProviderError("experiment_budget_exhausted")
            rid = uuid4().hex
            d["reserved"][rid] = amount
            d["attempts"] += 1
        return rid

    def settle(self, rid, cost):
        if cost is not None:
            with self.transaction() as d:
                del d["reserved"][rid]
                d["known_usd"] = round(d["known_usd"] + cost, 10)
