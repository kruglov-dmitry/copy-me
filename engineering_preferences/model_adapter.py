"""Bridge to a configured chat-completions JSON endpoint."""

import json
import os
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


def main():
    request = json.load(sys.stdin)
    endpoint = os.environ.get("ENGINEERING_MODEL_ENDPOINT", "")
    url = urlsplit(endpoint)
    if not url.hostname or url.username or url.password or (
        url.scheme != "https"
        and (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        sys.exit("Configure an HTTPS model endpoint or a loopback HTTP endpoint.")
    token = os.environ.get("ENGINEERING_MODEL_TOKEN")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {
        "model": request["model"],
        "messages": [
            {"role": "system", "content": request["instructions"]},
            {"role": "user", "content": json.dumps(request["evidence"], ensure_ascii=False)},
        ],
        "response_format": {"type": "json_object"},
    }
    http_request = Request(endpoint, json.dumps(payload).encode("utf-8"), headers)
    with build_opener(NoRedirect()).open(http_request, timeout=120) as response:
        result = json.load(response)
    content = result["choices"][0]["message"]["content"]
    json.dump(json.loads(content), sys.stdout)


if __name__ == "__main__":
    main()
