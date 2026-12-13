"""Read-only GitHub collection through the authenticated gh CLI."""

import json
import subprocess
import time


class GitHub:
    def get(self, endpoint, *, pages=False):
        command = ["gh", "api"]
        if pages:
            command += ["--paginate", "--slurp"]
        for attempt in range(4):
            result = subprocess.run(
                [*command, endpoint], capture_output=True, text=True, timeout=90
            )
            if result.returncode == 0:
                break
            failure = result.stderr.lower()
            if "gh auth login" in failure or "http 401" in failure:
                raise ValueError("GitHub authentication failed. Run gh auth status and gh auth login.")
            if "rate limit" in failure or "http 429" in failure:
                if attempt == 3:
                    raise ValueError(
                        f"GitHub throttled {endpoint} after retries: {result.stderr.strip()}"
                    )
                time.sleep(60 * 2 ** attempt)
                continue
            if attempt == 3 or not any(marker in failure for marker in (
                "http 429", "http 500", "http 502", "http 503", "http 504", "timeout",
            )):
                raise ValueError(f"GitHub could not collect {endpoint}: {result.stderr.strip()}")
            time.sleep(2 ** attempt)
        payload = json.loads(result.stdout)
        if pages:
            return [item for page in payload for item in page]
        return payload

    def pulls(self, repository, limit):
        remaining = limit
        page = 1
        while remaining is None or remaining > 0:
            pulls = self.get(
                f"repos/{repository}/pulls?state=all&sort=updated"
                f"&direction=desc&per_page=100&page={page}"
            )
            yield from pulls[:remaining]
            if len(pulls) < 100:
                return
            if remaining is not None:
                remaining -= len(pulls)
            page += 1

    def evidence(self, repository, number):
        repo = f"repos/{repository}"
        pull = f"{repo}/pulls/{number}"
        return {
            "pull": self.get(pull),
            "inline": self.get(f"{pull}/comments?per_page=100", pages=True),
            "discussion": self.get(f"{repo}/issues/{number}/comments?per_page=100", pages=True),
            "reviews": self.get(f"{pull}/reviews?per_page=100", pages=True),
            "commits": self.get(f"{pull}/commits?per_page=100", pages=True),
            "timeline": self.get(f"{repo}/issues/{number}/timeline?per_page=100", pages=True),
            "files": self.get(f"{pull}/files?per_page=100", pages=True),
        }
