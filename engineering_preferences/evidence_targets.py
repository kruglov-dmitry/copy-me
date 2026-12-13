"""Stable patch targets and profile attribution for collected PR evidence."""

from collections import Counter
import re

from .records import opaque


HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def diff_hunks(file_id, file):
    """Use section and context anchors so shifted line numbers retain the hunk ID."""
    patch = file.get("patch") or ""
    sections = []
    for line in patch.splitlines():
        if match := HUNK_HEADER.fullmatch(line):
            sections.append((match, []))
        elif sections:
            sections[-1][1].append(line)
    occurrences = Counter()
    for header, lines in sections:
        old, old_count, new, new_count, section = header.groups()
        old, new = int(old), int(new)
        old_count, new_count = int(old_count or 1), int(new_count or 1)
        context = [line[1:] for line in lines if line.startswith(" ")]
        anchor = (section.strip(), context[0] if context else "", context[-1] if context else "")
        occurrence = occurrences[anchor]
        occurrences[anchor] += 1
        identifier = opaque("diff-hunk", file_id, anchor, occurrence)
        old_end, new_end = old + old_count, new + new_count
        rows = []
        for line in lines:
            prefix = line[:1]
            if prefix not in {" ", "+", "-"}:
                rows.append((None, None, "metadata", line))
                continue
            rows.append((old if prefix != "+" else None, new if prefix != "-" else None,
                         {" ": "context", "+": "addition", "-": "deletion"}[prefix], line[1:]))
            old += prefix != "+"
            new += prefix != "-"
        yield identifier, {
            "filename": file["filename"], "previous_filename": file.get("previous_filename"),
            "file_id": file_id, "header": header[0], "rows": rows,
            "incomplete": old != old_end or new != new_end,
        }


def patch_availability(file, hunks):
    if not (file.get("patch") or "").strip():
        return "Unavailable from provider" if file.get("collapsed") or file.get("too_large") else "No patch stored"
    if file.get("collapsed") or file.get("too_large") or any(hunk["incomplete"] for hunk in hunks):
        return "Stored patch is incomplete"
    if not hunks:
        return "Stored patch has no parseable hunk boundaries"
    added = sum(row[2] == "addition" for hunk in hunks for row in hunk["rows"])
    deleted = sum(row[2] == "deletion" for hunk in hunks for row in hunk["rows"])
    if any(isinstance(file.get(key), int) and file[key] > counted
           for key, counted in (("additions", added), ("deletions", deleted))):
        return "Stored patch is incomplete"
    return "Stored provider patch · completeness unverified"


def account_name(record):
    account = record.get("user") or record.get("author") or {}
    return account.get("login") or account.get("username") or ""


class Attribution:
    def __init__(self, provider, host, payload, identities):
        self.accounts = {value for kind, location, value in identities
                         if kind == provider and location == host.casefold()}
        emails = {value for kind, _, value in identities if kind == "email"}
        self.authored = self.is_target(payload["pull"])
        self.commits = any(
            self.is_target(commit)
            or ((commit.get("commit", {}).get("author") or {}).get("email") or "").casefold() in emails
            for commit in payload.get("commits", [])
        )
        self.comments = any(self.is_target(comment) for group in ("inline", "discussion", "reviews")
                            for comment in payload.get(group, []))

    def is_target(self, record):
        return account_name(record).casefold() in self.accounts

    @property
    def involved(self):
        return self.authored or self.commits or self.comments

    def label(self, target):
        if target.kind == "comment":
            if self.is_target(target.source):
                return "Target engineer comment"
            return "Other participant" if account_name(target.source) else "Comment author unknown"
        if target.kind == "thread":
            if any(self.is_target(comment) for _, comment in target.source):
                return "Thread includes the target engineer"
            return "Other participants’ discussion" if any(account_name(comment) for _, comment in target.source) else "Thread authors unknown"
        if target.kind == "change" and self.authored:
            return "Target engineer authored this change"
        if self.authored:
            return "Patch from a target-authored change · line authorship unverified"
        if self.commits:
            return "Target engineer contributed a commit · line authorship unverified"
        if self.comments:
            return "Target engineer participated in this change’s discussion"
        return "Target involvement unverified"
