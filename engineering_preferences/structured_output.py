"""Shared response schemas and citation handling for CLI adapters."""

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
        raise ValueError("This model request has no allowable evidence citations.")
    evidence = {
        "type": "array", "minItems": 1,
        "items": {"type": "integer", "minimum": 1, "maximum": citation_count},
    }
    if instructions.startswith("Extract engineering observations"):
        fields = {"text": STRING, "rationale": STRING,
                  "origin": {"type": "string", "enum": ["explicit", "inferred"]}, "evidence": evidence}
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
    raise ValueError("Unsupported copy-me prompt for structured output.")


def structured_request(request):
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
    return request, schema, catalog


def restore_citations(structured, catalog):
    if catalog:
        field = "observations" if "observations" in structured else "principles"
        for item in structured[field]:
            ids = item["evidence"]
            if not isinstance(ids, list) or not ids or any(
                type(identifier) is not int or not 1 <= identifier <= len(catalog)
                for identifier in ids
            ):
                raise ValueError("The model selected an evidence citation outside the supplied catalog.")
            item["evidence"] = [catalog[identifier - 1] for identifier in dict.fromkeys(ids)]
    return structured
