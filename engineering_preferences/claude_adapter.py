"""Use Claude Code's structured output for copy-me model requests."""

import json
import subprocess
import sys
from tempfile import TemporaryDirectory


STRING = {"type": "string"}


def object_schema(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


def array_schema(items):
    return {"type": "array", "items": items}


def response_schema(instructions):
    summary = object_schema({"text": STRING, "rationale": STRING})
    reference = object_schema({"pr": STRING, "comment": {"type": ["string", "null"]}}, ["pr"])
    evidence = array_schema(reference)
    if instructions.startswith("Rewrite the supplied observations"):
        return object_schema({"portable_summaries": array_schema(summary)})
    if instructions.startswith("Extract engineering observations"):
        fields = {"text": STRING, "rationale": STRING,
                  "origin": {"enum": ["explicit", "inferred"]}, "evidence": evidence}
        if "include a portable object" in instructions:
            fields["portable"] = summary
        return object_schema({"observations": array_schema(object_schema(fields))})
    if instructions.startswith("Consolidate the observations"):
        fields = {key: STRING for key in ("title", "description", "rationale", "applicability",
                                          "exceptions", "guidance")}
        fields["evidence"] = evidence
        required = list(fields)
        fields.update(category=STRING, procedure=array_schema(STRING))
        return object_schema({"principles": array_schema(object_schema(fields, required))})
    raise ValueError("Unsupported copy-me prompt for the Claude adapter.")


def invoke(request):
    schema = response_schema(request["instructions"])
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
    return structured


def main():
    try:
        json.dump(invoke(json.load(sys.stdin)), sys.stdout, ensure_ascii=False)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Claude adapter: {error}")


if __name__ == "__main__":
    main()
