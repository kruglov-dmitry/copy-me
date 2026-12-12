"""Terminal feedback for the local analysis pipeline."""

import sys
from time import monotonic


class AnalysisProgress:
    def __init__(self, limit):
        self.limit = limit
        self.stream = sys.stderr
        self.interactive = self.stream.isatty()
        self.started = self.last = monotonic()
        self.contexts = self.requests = self.hits = self.observations = 0
        self.total = None

    def __enter__(self):
        scope = f"up to {self.limit} contexts" if self.limit else "all matching contexts"
        self.show(f"Finding evidence · {scope}", force=True)
        return self

    def __exit__(self, exception_type, *_):
        self.show("Analysis stopped" if exception_type else "Analysis complete", force=True, final=True)

    def show(self, message, *, force=False, final=False):
        now = monotonic()
        if not (force or self.interactive or now - self.last >= 10):
            return
        completed = f"{self.contexts}/{self.total}" if self.total is not None else str(self.contexts)
        stats = (f"{completed} contexts complete · {self.observations} observations · "
                 f"{self.requests} model calls · {self.hits} cache hits · {now - self.started:.0f}s")
        line = f"{message} · {stats}"
        if self.interactive:
            print(f"\r{line}\033[K", end="\n" if final else "", file=self.stream, flush=True)
        else:
            print(line, file=self.stream, flush=True)
        self.last = now

    def request(self, stage, cached):
        if cached:
            self.hits += 1
        else:
            self.requests += 1
        status = "cached" if cached else "calling model"
        current = f" context {self.contexts + 1}" if stage != "Synthesis" else ""
        self.show(f"{stage}{current} · {status}", force=stage == "Synthesis" or self.requests + self.hits == 1)

    def set_total(self, total):
        self.total = total
        self.show("Evidence scan complete", force=True)

    def complete_context(self, observations):
        self.contexts += 1
        self.observations += observations
        self.show("Extracting")

    def synthesize(self, count):
        self.show(f"Synthesizing {count} observations", force=True)
