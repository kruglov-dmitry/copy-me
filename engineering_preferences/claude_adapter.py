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


def citation_catalog(request):
    instructions = request["instructions"]
    evidence = request["evidence"]
    if instructions.startswith("Extract engineering observations"):
        pr = evidence["pr"]
        pairs = [(pr, None)]
        pairs.extend((pr, comment["url"]) for comment in evidence["discussion"] if comment.get("url"))
    elif instructions.startswith("Consolidate the observations"):
        pairs = [(reference["pr"], reference.get("comment"))
                 for item in evidence for reference in item["evidence"]]
    else:
        return []
    return [{"pr": pr, "comment": comment} for pr, comment in dict.fromkeys(pairs)]


def response_schema(instructions, citation_count):
    summary = object_schema({"text": STRING, "rationale": STRING})
    if instructions.startswith("Rewrite the supplied observations"):
        return object_schema({"portable_summaries": array_schema(summary)})
    if not citation_count:
        raise ValueError("This Claude request has no allowable evidence citations.")
    evidence = {
        "type": "array", "minItems": 1,
        "items": {"type": "integer", "minimum": 1, "maximum": citation_count},
    }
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
    catalog = citation_catalog(request)
    schema = response_schema(request["instructions"], len(catalog))
    if catalog:
        request = {
            **request,
            "instructions": request["instructions"] + "\nFor the output evidence field, return an array "
            "of integer citation IDs from citation_catalog. This replaces the earlier instruction to return "
            "PR/comment objects or URLs. Compare the entries to the supplied evidence and use only "
            "IDs that directly support the item.",
            "citation_catalog": [{"id": number, **reference}
                                 for number, reference in enumerate(catalog, 1)],
        }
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
    if catalog:
        field = "observations" if "observations" in structured else "principles"
        for item in structured[field]:
            ids = item["evidence"]
            if not isinstance(ids, list) or not ids or any(
                type(identifier) is not int or not 1 <= identifier <= len(catalog)
                for identifier in ids
            ):
                raise ValueError("Claude Code selected an evidence citation outside the supplied catalog.")
            item["evidence"] = [catalog[identifier - 1] for identifier in dict.fromkeys(ids)]
    return structured


def main():
    try:
        json.dump(invoke(json.load(sys.stdin)), sys.stdout, ensure_ascii=False)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Claude adapter: {error}")


if __name__ == "__main__":
    main()
