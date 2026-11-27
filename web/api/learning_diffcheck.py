"""Pure-Python unified-diff apply checker.

DELIBERATE PURE COPY of `src/learning/diffcheck.py` — the SWA managed API
deploys as a standalone package (`api_location: web/api` in
`.github/workflows/deploy-web.yml`) and cannot import anything under `src/`
(same reason `web/api/function_app.py::_quadrant_series` is a hand-kept copy
of the collector's version, not an import). Keep the two in lock-step by
hand if the apply semantics ever change.

Used on Approve (learning_github.py) to re-validate that a proposal's diff
still applies cleanly to the CURRENT master content before opening a PR —
nothing is force-applied (spec §8).
"""
from __future__ import annotations

import re

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class DiffApplyError(Exception):
    """A unified diff does not apply cleanly to the given original text."""


def _strip_nl(line: str) -> str:
    return line[:-1] if line.endswith("\n") else line


def _parse_hunks(diff_text: str) -> list[tuple[int, list[tuple[str, str]]]]:
    """[(claimed 0-based old_start, [(tag, content), ...]), ...]. Raises DiffApplyError on bad shape."""
    lines = diff_text.splitlines()
    i, n = 0, len(lines)
    while i < n and (lines[i].startswith("---") or lines[i].startswith("+++")):
        i += 1
    if i >= n:
        raise DiffApplyError("no hunks found in diff")
    hunks: list[tuple[int, list[tuple[str, str]]]] = []
    while i < n:
        line = lines[i]
        if not line.startswith("@@"):
            i += 1
            continue
        m = _HUNK_RE.match(line)
        if not m:
            raise DiffApplyError(f"malformed hunk header: {line!r}")
        old_start = int(m.group(1)) - 1  # 1-based -> 0-based
        i += 1
        body: list[tuple[str, str]] = []
        while i < n and not lines[i].startswith("@@"):
            hline = lines[i]
            tag, content = (" ", "") if hline == "" else (hline[0], hline[1:])
            if tag not in (" ", "-", "+", "\\"):
                raise DiffApplyError(f"unrecognized diff line: {hline!r}")
            if tag != "\\":  # "\ No newline at end of file" — not modeled, harmless to skip
                body.append((tag, content))
            i += 1
        hunks.append((old_start, body))
    if not hunks:
        raise DiffApplyError("no hunks found in diff")
    return hunks


def _matches_at(orig: list[str], pos: int, old: list[str]) -> bool:
    return pos + len(old) <= len(orig) and all(_strip_nl(orig[pos + k]) == old[k] for k in range(len(old)))


def _first_mismatch(orig: list[str], pos: int, body: list[tuple[str, str]]) -> str:
    """The original (strict) error message for a hunk that does not match at its claimed line."""
    idx = pos
    for tag, content in body:
        if tag == "+":
            continue
        got = _strip_nl(orig[idx]) if idx < len(orig) else None
        if got != content:
            kind = "context" if tag == " " else "removal"
            return f"{kind} mismatch at original line {idx + 1}: expected {content!r}, got {got!r}"
        idx += 1
    return f"hunk does not match at original line {pos + 1}"


def apply_unified_diff(original: str, diff_text: str) -> str:
    """Apply `diff_text` to `original`; returns the patched text. Raises `DiffApplyError` on failure.

    Exact-content, line-number-tolerant (2026-11-27): each hunk's original lines (context + removals) must
    match the file EXACTLY. At the hunk's claimed line first; if they don't match there, the hunk is placed
    at the single position after the previous hunk where they do match exactly — the same offset search
    `patch` performs, with zero fuzz. No match, or more than one match, is still a hard failure. Motivation:
    the reviewer model writes correct text but cannot count lines in a ~200 KB prompt file, so the first
    working cycle (2026-11-27) failed on a hunk whose context was right but whose @@ line number was wrong.
    """
    orig_lines = original.splitlines(keepends=True)
    result: list[str] = []
    orig_idx = 0
    for claimed, body in _parse_hunks(diff_text):
        old = [c for t, c in body if t in (" ", "-")]
        if claimed < orig_idx:
            raise DiffApplyError(
                f"hunk out of order or overlapping (starts at original line "
                f"{claimed + 1}, already consumed through {orig_idx})"
            )
        if _matches_at(orig_lines, claimed, old):
            pos = claimed
        else:
            hits = [p for p in range(orig_idx, len(orig_lines) - len(old) + 1) if _matches_at(orig_lines, p, old)] if old else []
            if len(hits) != 1:
                why = _first_mismatch(orig_lines, claimed, body)
                raise DiffApplyError(why if not hits else f"{why} (and the hunk's text matches {len(hits)} places — ambiguous)")
            pos = hits[0]
        result.extend(orig_lines[orig_idx:pos])
        orig_idx = pos
        for tag, content in body:
            if tag == "+":
                result.append(content + "\n")
            else:
                if tag == " ":
                    result.append(orig_lines[orig_idx])
                orig_idx += 1  # "-" consumes the original line without emitting it
    result.extend(orig_lines[orig_idx:])
    return "".join(result)


def diff_applies_cleanly(original: str, diff_text: str) -> tuple[bool, str | None]:
    try:
        apply_unified_diff(original, diff_text)
        return True, None
    except DiffApplyError as e:
        return False, str(e)
