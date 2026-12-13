"""Use Claude Code's structured output for copy-me model requests."""

import json
import subprocess
import sys
from tempfile import TemporaryDirectory


from .structured_output import restore_citations, structured_request


def invoke(request):
    request, schema, catalog = structured_request(request)
    command = [
        "claude", "--print", "--model", request["model"],
        "--output-format", "json", "--json-schema", json.dumps(schema),
        "--tools", "", "--disallowedTools", "mcp__*", "--strict-mcp-config",
        "--no-session-persistence", "--no-chrome", "--safe-mode",
        "--system-prompt", "Follow the instructions in the input JSON and use only its supplied evidence.",
    ]
    with TemporaryDirectory(prefix="copy-me-claude-") as directory:
        response = subprocess.run(
            command, input=json.dumps(request, ensure_ascii=False), text=True,
            capture_output=True, check=True, cwd=directory,
        )
    structured = json.loads(response.stdout).get("structured_output")
    if not isinstance(structured, dict):
        raise ValueError("Claude Code did not return a structured result.")
    return restore_citations(structured, catalog)


def main():
    try:
        json.dump(invoke(json.load(sys.stdin)), sys.stdout, ensure_ascii=False)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Claude adapter: {error}")


if __name__ == "__main__":
    main()
