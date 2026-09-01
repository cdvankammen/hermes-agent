"""Backend git operations for the desktop coding rail + Codex-style review pane.

The desktop's git affordances (coding-rail status, worktree lanes, review pane,
branch switch) run as Electron-local git on the user's machine. On a *remote*
gateway those would operate on the wrong filesystem, so this module mirrors them
over the dashboard's authenticated REST surface — the same pattern as ``/api/fs``.

Everything shells out to the system ``git`` (and ``gh`` for ship info / PRs).
Reads degrade to ``None`` / empty on a non-repo; mutations raise so the renderer
can surface a toast. Callers pass an already path-hardened ``cwd``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path

from hermes_cli._subprocess_compat import noninteractive_git_env

_GIT_TIMEOUT = 30
_GH_TIMEOUT = 30
_MAX_BUFFER = 32 * 1024 * 1024
_UNTRACKED_LINE_MAX_BYTES = 1024 * 1024
_UNTRACKED_SCAN_CAP = 500
_COMMIT_CONTEXT_DIFF_MAX_CHARS = 120_000
_COMMIT_CONTEXT_UNTRACKED_MAX = 80
_TRUNK_BRANCHES = ("main", "master")

logger = logging.getLogger(__name__)

# Counter for corrupt paths dropped by resolve_rename_path — exposed so
# review tree summaries can report "N files dropped due to corrupt paths".
_corrupt_path_count = 0


def _git(cwd: str, args: list[str], *, timeout: int = _GIT_TIMEOUT) -> tuple[int, str, str]:
    """Run ``git`` in ``cwd``. Returns (returncode, stdout, stderr); never raises
    on a non-zero exit (callers decide what an error means).

    Runs non-interactively (stdin nulled, ``GIT_TERMINAL_PROMPT=0``): these
    calls serve authenticated REST requests from the dashboard/desktop, so a
    credential prompt from ``fetch``/``push``/``pull`` could never be answered
    — it would just hang the request until the timeout. Failing fast surfaces
    the real auth error in the toast instead."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True, encoding='utf-8', errors='strict',
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=noninteractive_git_env(),
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return 1, "", "git invocation failed"
    return proc.returncode, proc.stdout, proc.stderr


def _git_out(cwd: str, args: list[str]) -> str:
    """stdout of a git command, or "" on any failure."""
    code, out, _ = _git(cwd, args)
    return out if code == 0 else ""


def _git_ok(cwd: str, args: list[str]) -> None:
    """Run a git mutation, raising RuntimeError with stderr on failure."""
    code, _, err = _git(cwd, args)
    if code != 0:
        raise RuntimeError(err.strip() or f"git {' '.join(args)} failed")


def _is_dir(cwd: str) -> bool:
    try:
        return Path(cwd).is_dir()
    except OSError:
        return False


# ── shared helpers ───────────────────────────────────────────────────────────


def _git_unquote_path(path: str) -> str:
    """Unquote a git C-escaped path string.

    Git wraps paths containing special characters in ``"..."`` and applies
    C-style escaping: ``\\\\`` for backslash, ``\"`` for quote, ``\\t`` for
    tab, ``\\n`` for newline, ``\\NNN`` (1-3 octal digits) for raw byte
    values (used for non-ASCII UTF-8 bytes when ``core.quotePath`` is on),
    ``\\xHH`` for hex byte values, and ``\\uHHHH`` for unicode codepoints.

    Also strips ``./`` prefixes that git sometimes prepends (t_9b34356b).

    Returns the decoded UTF-8 string.  Raises ``ValueError`` on malformed
    input (NUL bytes, truncated escapes, surrogates) so callers can fall
    back cleanly.
    """
    # Only strip \r\n (subprocess noise), NOT spaces — filenames can have
    # leading/trailing spaces (t_c95e42bf whitespace preservation).
    path = str(path or "").rstrip('\r\n')
    if not path:
        return path
    # Strip ./ prefix(es) that git sometimes prepends (t_9b34356b/t_900fc90a)
    had_dot_prefix = path.startswith('./')
    while path.startswith('./'):
        path = path[2:]
    # .//a.py strips to /a.py (absolute) — strip the exposed leading slash
    if had_dot_prefix and path.startswith('/'):
        path = path.lstrip('/')
    if not path:
        return path
    # Strip outer quotes if present
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        inner = path[1:-1]
    else:
        # Not quoted — return as-is (no unescaping needed), but still enforce
        # the same NUL/surrogate guard so the early-return path cannot bypass
        # validation (GAP-DEEP2-A, t_67450fb0).
        if '\x00' in path:
            raise ValueError("NUL byte in path")
        if any(0xD800 <= ord(c) <= 0xDFFF for c in path):
            raise ValueError(f"surrogate codepoint in path: {path!r}")
        return unicodedata.normalize('NFC', path)
    raw_bytes: list[int] = []
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == '\\' and i + 1 < len(inner):
            nxt = inner[i + 1]
            if nxt == '\\':
                raw_bytes.append(ord('\\'))
                i += 2
            elif nxt == '"':
                raw_bytes.append(ord('"'))
                i += 2
            elif nxt == 't':
                raw_bytes.append(ord('\t'))
                i += 2
            elif nxt == 'n':
                raw_bytes.append(ord('\n'))
                i += 2
            elif nxt == 'a':
                raw_bytes.append(ord('\a'))
                i += 2
            elif nxt == 'b':
                raw_bytes.append(ord('\b'))
                i += 2
            elif nxt == 'f':
                raw_bytes.append(ord('\f'))
                i += 2
            elif nxt == 'r':
                raw_bytes.append(ord('\r'))
                i += 2
            elif nxt == 'v':
                raw_bytes.append(ord('\v'))
                i += 2
            elif nxt == 'x':
                # Hex byte encoding: \xHH (exactly 2 hex digits)
                if i + 3 >= len(inner):
                    raise ValueError(f"truncated \\x escape at position {i}")
                hex_chars = inner[i + 2:i + 4]
                if not all(c in '0123456789abcdefABCDEF' for c in hex_chars):
                    raise ValueError(f"malformed \\x escape: \\x{hex_chars}")
                byte_val = int(hex_chars, 16)
                if byte_val == 0:
                    raise ValueError("NUL byte in path")
                raw_bytes.append(byte_val)
                i += 4
            elif nxt == 'u':
                # Unicode escape: \uHHHH (exactly 4 hex digits)
                if i + 5 >= len(inner):
                    raise ValueError(f"truncated \\u escape at position {i}")
                hex_chars = inner[i + 2:i + 6]
                if not all(c in '0123456789abcdefABCDEF' for c in hex_chars):
                    raise ValueError(f"malformed \\u escape: \\u{hex_chars}")
                codepoint = int(hex_chars, 16)
                if 0xD800 <= codepoint <= 0xDFFF:
                    raise ValueError(f"surrogate codepoint U+{codepoint:04X} in path")
                if codepoint == 0:
                    raise ValueError("NUL byte in path")
                raw_bytes.extend(chr(codepoint).encode('utf-8'))
                i += 6
            elif '0' <= nxt <= '7':
                # Octal byte encoding: \NNN (1-3 octal digits)
                octal_str = ''
                j = i + 1
                while j < len(inner) and j < i + 4 and '0' <= inner[j] <= '7':
                    octal_str += inner[j]
                    j += 1
                byte_val = int(octal_str, 8)
                if byte_val > 255:
                    raise ValueError(f"octal escape \\{octal_str} exceeds byte range")
                if byte_val == 0:
                    raise ValueError("NUL byte in path")
                raw_bytes.append(byte_val)
                i = j
            else:
                # Unknown escape — fail closed (GAP-C, t_d5de35fa).
                # Git only emits \\, \", \a, \b, \t, \n, \v, \f, \r,
                # \NNN (octal), and (with core.quotePath) \xHH / \uHHHH.
                # Anything else is either a bug in our parser or malformed
                # input — silently dropping the backslash corrupts paths.
                raise ValueError(
                    f"unrecognized escape sequence \\{nxt} at position {i}"
                )
        elif ch == '\\':
            # Trailing backslash with no next char
            raise ValueError("truncated escape at end of path")
        else:
            if ord(ch) == 0:
                raise ValueError("NUL byte in path")
            raw_bytes.append(ord(ch))
            i += 1
    return unicodedata.normalize('NFC', bytes(raw_bytes).decode('utf-8', errors='strict'))


def _find_rename_delim_outside_quotes(text: str) -> int | None:
    """Index of the first ``' => '`` that appears OUTSIDE a C-quoted token.

    A literal filename may contain ``' => '`` and be C-quoted by git, e.g.
    ``'"a => b.py"'``.  Such embedded arrows live INSIDE quotes and are NOT
    the rename delimiter.  A real rename pair is ``'"old.py" => "new.py"'``
    where the delimiter sits between the two quoted tokens.  This scanner
    tracks C-quote state (respecting backslash escapes) so it lands on the
    delimiter that separates the two sides, or returns None when every
    ``' => '`` is quoted (a single literal token — handled by the caller).

    Returns the index of the first outside-quote ``' => '``, else None.
    """
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        # Skip C escapes inside/outside quotes (\\\\ covers \\\" inside a
        # quoted token; a lone backslash is treated as an escape too).
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == '"':
            in_quote = not in_quote
            i += 1
            continue
        if not in_quote and text.startswith(" => ", i):
            return i
        i += 1
    return None


def resolve_rename_path(raw: str) -> str:
    """``old => new`` (and ``dir/{old => new}/f``) → the NEW path, so a row
    addresses the real file for diff/stage.

    GAP-DEEP-A fix (t_1ee848fc): the previous implementation mishandled three
    quote cases:

    1. A quoted literal whose *filename* contains ``=>`` — e.g. ``"a => b.py"``
       — was split on the embedded `` => `` and returned ``b.py"`` (orphan
       trailing quote, an invalid path).  Git does not C-quote a ``=>``
       inside a filename (verified empirically), so a quoted name never holds
       a real rename delimiter; the whole quoted token must be unquoted as one
       unit before any rename split.
    2. A quoted rename pair — ``"old.py" => "new.py"`` — left the two inner
       quotes orphaned (``"new.py"``).  The per-side quotes must be stripped
       independently, not by chopping the first/last quote of the whole entry.
    3. ``core.quotePath`` C-escaped non-ASCII names — e.g. ``"caf\\303\\251.py"``
       — were returned raw instead of decoded to ``café.py``.  Git emits these
       by default whenever a path has a non-ASCII/control byte, and feeding the
       quoted literal back as a pathspec silently matches nothing.

    The logic is ported from :func:`_canonical_numstat_path` in
    ``update_cmd.py`` (GAP-X1/X2/I), which already handles all three cases via
    :func:`_git_unquote_path`.  We split on the rename delimiter *first* when
    one is present, then unquote each side; otherwise unquote the whole token.
    """
    global _corrupt_path_count
    # Only strip \r\n (subprocess noise), NOT spaces — filenames can have
    # leading/trailing spaces (t_c95e42bf whitespace preservation).
    path = str(raw or "").rstrip('\r\n')
    if not path:
        return ""
    # Whitespace-only input with no quoted content is degenerate (not a real
    # filename) — collapse to empty so callers skip it.
    if not path.strip():
        return ""
    # A single C-quoted token like '"a => b.py"' has an embedded ' => ' that
    # is NOT a rename delimiter — git does not quote => inside filenames, so
    # this can only be a literal filename wrapped by core.quotePath.  Detect
    # this case FIRST: if the whole string starts and ends with '"', treat it
    # as one unit and unquote without splitting.
    if path.startswith('"') and path.endswith('"') and path.count('"') == 2:
        try:
            return _git_unquote_path(path)
        except ValueError as e:
            _corrupt_path_count += 1
            logger.debug("resolve_rename_path: dropping corrupt quoted path: %s (%s)", path[:80], e)
            return ""
    # Brace form FIRST: dir/{old => new}/f or {a => b}.  The ' => ' inside
    # braces is NOT a rename-pair delimiter — it's git's compact diff format.
    # Must be checked before the rename-pair shortcut so brace paths aren't
    # mis-split (t_5c53861b regression guard).
    if "{" in path and "}" in path:
        head, _, tail = path.partition("{")
        inner, _, suffix = tail.partition("}")
        if " => " in inner:
            # GAP-A (t_a5825103): use split, NOT rsplit. Git numstat brace-form
            # 'src/{old.py => a => b.py}' means rename old.py -> 'a => b.py'
            # (the destination filename legitimately contains ' => '). rsplit
            # took the RIGHTMOST delimiter, mangling the destination to 'b.py'.
            _, to = inner.split(" => ", 1)
        else:
            to = inner
        result = f"{head}{to}{suffix}"
        # Normalize double slashes but preserve spaces
        while "//" in result:
            result = result.replace("//", "/")
        return result.rstrip('\r\n')

    # Rename pair (possibly with per-side quotes): split on the ' => '
    # delimiter that sits OUTSIDE C-quotes.  A quoted rename pair like
    # '"a => b.py" => "c => d.py"' has the delimiter between the two
    # quoted tokens; an embedded ' => ' inside a quoted token is part of
    # the literal filename, NOT a delimiter (t_5c53861b).
    #
    # Once the delimiter is found, the destination is the RIGHT side
    # unquoted — there is no need to re-join and re-split (which would
    # re-break on arrows embedded in the destination).
    delim = _find_rename_delim_outside_quotes(path)
    if delim is not None:
        left, right = path[:delim], path[delim + 4:]  # len(' => ') == 4
        try:
            unquoted_left = _git_unquote_path(left)
            unquoted_right = _git_unquote_path(right)
        except ValueError as e:
            _corrupt_path_count += 1
            logger.debug("resolve_rename_path: dropping corrupt rename pair: %s (%s)", path[:80], e)
            return ""  # corrupt token on either side → skip
        # Return only the destination (right) — the caller uses this as the
        # resolved file path.  Re-joining and re-splitting would re-break on
        # arrows embedded in the destination (e.g. 'a => b.py').
        return unquoted_right.rstrip('\r\n')

    # No rename delimiter found outside quotes — unquote as a single token.
    try:
        path = _git_unquote_path(path)
    except ValueError as e:
        _corrupt_path_count += 1
        logger.debug("resolve_rename_path: dropping corrupt single-token path: %s (%s)", path[:80], e)
        return ""
    return path.rstrip('\r\n')


def _canonical_numstat_path(path: str) -> str:
    """Canonical path for a numstat row — calls resolve_rename_path.

    Kept as a named alias so legacy callers/tests that reference
    ``_canonical_numstat_path`` (originally defined in update_cmd.py,
    GAP-X1/X2/I) keep working after the function moved to web_git.py.
    The rename/quote semantics are identical to :func:`resolve_rename_path`.
    """
    return resolve_rename_path(path)


def _numstat(cwd: str, args: list[str]) -> dict[str, tuple[int, int]]:
    """``git diff --numstat`` → {path: (added, removed)}; binary files (``-``) → 0."""
    out = _git_out(cwd, ["-c", "core.quotepath=false", "diff", "--numstat", *args])
    counts: dict[str, tuple[int, int]] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        try:
            added = 0 if parts[0] == "-" else int(parts[0] or 0)
            removed = 0 if parts[1] == "-" else int(parts[1] or 0)
        except ValueError:
            continue  # skip corrupt numstat line with non-numeric counts
        # GAP-DEEP-D2-1: resolve rename paths so dict keys match what
        # _walk_entries() → resolve_rename_path() produces at lookup time.
        # Without this, renames (e.g. "old.py => new.py") become the raw
        # string key while lookups use just "new.py" — always misses.
        resolved = resolve_rename_path(parts[2].rstrip('\r\n'))
        # Skip corrupt/unresolvable entries (resolve_rename_path returns ""
        # on malformed git output), so a bad path doesn't poison the dict
        # with an empty key and crash the review tree.
        if not resolved:
            continue
        counts[resolved] = (added, removed)
    return counts


def _untracked_insertions(cwd: str, rel: str) -> int:
    """Line count of an untracked file (newlines + a final unterminated line),
    so the review tree can show +N for new files. Binary / oversized → 0."""
    try:
        target = Path(cwd) / rel
        st = target.stat()
        if not os.path.isfile(target) or st.st_size > _UNTRACKED_LINE_MAX_BYTES:
            return 0
        data = target.read_bytes()
        if b"\0" in data:
            return 0
        lines = data.count(b"\n")
        return lines + 1 if data and not data.endswith(b"\n") else lines
    except OSError:
        return 0


def _fill_untracked_counts(cwd: str, files: list[dict]) -> None:
    for file in files:
        if file["status"] == "?" and file["added"] == 0 and file["removed"] == 0:
            file["added"] = _untracked_insertions(cwd, file["path"])


def _branch_base(cwd: str) -> str | None:
    """Merge-base with the remote default branch for "all branch changes"."""
    candidates: list[str] = []
    head = _git_out(cwd, ["rev-parse", "--abbrev-ref", "origin/HEAD"]).strip()
    if head:
        candidates.append(head)
    candidates += ["origin/main", "origin/master", "main", "master"]
    for ref in candidates:
        base = _git_out(cwd, ["merge-base", "HEAD", ref]).strip()
        if base:
            return base
    return None


def _default_branch_name(cwd: str) -> str | None:
    """The repo's trunk name ("main"/"master"/…), preferring origin/HEAD."""
    head = _git_out(cwd, ["rev-parse", "--abbrev-ref", "origin/HEAD"]).strip()
    if head and head != "origin/HEAD":
        return head.split("/", 1)[-1]
    for ref in (
        "refs/heads/main",
        "refs/heads/master",
        "refs/remotes/origin/main",
        "refs/remotes/origin/master",
    ):
        code, _, _ = _git(cwd, ["rev-parse", "--verify", "--quiet", ref])
        if code == 0:
            return ref.split("/")[-1]
    return None


# ── porcelain v2 status parsing ──────────────────────────────────────────────


def _walk_entries(raw: str):
    """Yield (tag, xy, path) per changed file from ``git status --porcelain=v2 -z``,
    skipping branch headers and the rename/copy origin-path records. One walker
    feeds the rail, the review list, and the commit flow."""
    if not raw:
        return
    records = raw.split("\0")
    i = 0
    while i < len(records):
        rec = records[i]
        tag = rec[0] if rec else ""
        if tag == "?":
            yield "?", "??", rec[2:]
        elif tag == "u":
            # GAP-DEEP-B: guard against malformed 'u' records (bare 'u' or
            # insufficient fields) that would raise IndexError on split.
            # Porcelain v2 unmerged format: u XY sub mH mI mW hH hI path
            # Minimum valid record has tag + XY + path = 3 fields.
            parts = rec.split(" ")
            if len(parts) < 3:
                i += 1  # advance past this record before continue
                continue  # malformed unmerged record, skip
            # Use split(" ", 10)[-1] to preserve paths with spaces (same as
            # the original logic). The guard above ensures parts[1] is safe.
            yield "u", parts[1], rec.split(" ", 10)[-1]
        elif tag in ("1", "2"):
            xy = rec.split(" ")[1]
            path = rec.split(" ", 8)[-1] if tag == "1" else rec.split(" ", 9)[-1]
            # tag-2: consume the origin-path NUL record unconditionally,
            # BEFORE resolve/skip, so the advance happens regardless of
            # whether continue skips the bottom i += 1.
            if tag == "2":
                i += 1  # rename/copy: the origin path is the next NUL record
            path = resolve_rename_path(path)
            # Skip corrupt/unresolvable entries (resolve_rename_path returns ""
            # on malformed git output) so a bad path doesn't crash the walker
            # or pollute the review list.
            if not path:
                # GAP-W1 (t_2248fbc3): for tag-2, the first i += 1 above
                # advanced header→origin-path. The continue below skips the
                # bottom i += 1, so we must advance past the origin-path here
                # too, otherwise i lands ON the origin-path record and the next
                # iteration misparses it as a new entry (IndexError when it
                # starts with '1' or '2' and lacks the expected field shape).
                if tag == "2":
                    i += 1
                continue
            yield tag, xy, path
        i += 1


def _entry_staged(tag: str, xy: str) -> bool:
    """A tracked entry whose index (staged) code is set."""
    return tag in ("1", "2") and xy[0] not in (".", "?")


def _classify(tag: str, xy: str, path: str) -> dict:
    y = xy[1] if len(xy) > 1 else "."
    return {
        "path": path,
        "staged": _entry_staged(tag, xy),
        "unstaged": tag == "?" or (tag in ("1", "2") and y not in (".", "?")),
        "untracked": tag == "?",
        "conflicted": tag == "u",
    }


def _status_letter(tag: str, xy: str) -> str:
    if tag in ("?", "u"):
        return tag.upper() if tag == "u" else "?"
    code = xy[0] if xy[0] != "." else (xy[1] if len(xy) > 1 else ".")
    return (code if code != "." else "M").upper()


# ── coding rail ──────────────────────────────────────────────────────────────


def repo_status(cwd: str) -> dict | None:
    """Compact working-tree status for the coding rail. None on a non-repo."""
    if not _is_dir(cwd):
        return None

    code, raw, _ = _git(cwd, ["status", "--porcelain=v2", "--branch", "-z"])
    if code != 0:
        return None

    branch: str | None = None
    detached = False
    ahead = behind = 0
    for rec in raw.split("\0"):
        if rec.startswith("# branch.head "):
            head = rec[len("# branch.head ") :]
            detached = head == "(detached)"
            branch = None if detached else head
        elif rec.startswith("# branch.ab "):
            for tok in rec.split()[2:]:
                if tok.startswith("+"):
                    ahead = int(tok[1:] or 0)
                elif tok.startswith("-"):
                    behind = int(tok[1:] or 0)

    files = [_classify(tag, xy, path) for tag, xy, path in _walk_entries(raw)]

    # +/- vs HEAD (tracked), then fold in untracked insertions — `git diff HEAD`
    # ignores them, so a new-file-only turn would otherwise read +0 (bounded scan).
    added = removed = 0
    for a, r in _numstat(cwd, ["HEAD"]).values():
        added += a
        removed += r
    added += sum(_untracked_insertions(cwd, f["path"]) for f in files[:_UNTRACKED_SCAN_CAP] if f["untracked"])

    return {
        "branch": branch,
        "defaultBranch": _default_branch_name(cwd),
        "detached": detached,
        "ahead": ahead,
        "behind": behind,
        "staged": sum(f["staged"] for f in files),
        "unstaged": sum(f["unstaged"] for f in files),
        "untracked": sum(f["untracked"] for f in files),
        "conflicted": sum(f["conflicted"] for f in files),
        "changed": len(files),
        "added": added,
        "removed": removed,
        "files": files[:200],
    }


# ── review pane ──────────────────────────────────────────────────────────────


def review_list(cwd: str, scope: str, base_ref: str | None) -> dict:
    """Changed files for a scope. Mirrors the Electron reviewList shapes."""
    if not _is_dir(cwd):
        return {"files": [], "base": None}

    if scope in ("branch", "lastTurn"):
        base = _branch_base(cwd) if scope == "branch" else base_ref
        if not base:
            return {"files": [], "base": None}
        rng = f"{base}...HEAD" if scope == "branch" else base
        files = [
            {"path": path, "added": a, "removed": r, "status": "M", "staged": False}
            for path, (a, r) in _numstat(cwd, [rng]).items()
        ]
        if scope == "lastTurn":
            seen = {f["path"] for f in files}
            _, raw, _ = _git(cwd, ["status", "--porcelain=v2", "-z"])
            files += [
                {"path": path, "added": 0, "removed": 0, "status": "?", "staged": False}
                for tag, _xy, path in _walk_entries(raw)
                if tag == "?" and path not in seen
            ]
        files.sort(key=lambda f: f["path"])
        _fill_untracked_counts(cwd, files)
        return {"files": files, "base": base}

    code, raw, _ = _git(cwd, ["status", "--porcelain=v2", "-z"])
    if code != 0:
        return {"files": [], "base": None}
    staged = _numstat(cwd, ["--cached"])
    unstaged = _numstat(cwd, [])

    files = []
    for tag, xy, path in _walk_entries(raw):
        sa, sr = staged.get(path, (0, 0))
        ua, ur = unstaged.get(path, (0, 0))
        files.append(
            {
                "path": path,
                "added": sa + ua,
                "removed": sr + ur,
                "status": _status_letter(tag, xy),
                "staged": _entry_staged(tag, xy),
            }
        )
    files.sort(key=lambda f: f["path"])
    _fill_untracked_counts(cwd, files)
    return {"files": files, "base": None}


def review_diff(cwd: str, file_path: str, scope: str, base_ref: str | None, staged: bool) -> str:
    if not _is_dir(cwd):
        return ""
    if scope == "branch":
        base = _branch_base(cwd)
        return _git_out(cwd, ["-c", "core.quotepath=false", "diff", f"{base}...HEAD", "--", file_path]) if base else ""
    if scope == "lastTurn":
        return _git_out(cwd, ["-c", "core.quotepath=false", "diff", base_ref, "--", file_path]) if base_ref else ""
    if staged:
        return _git_out(cwd, ["-c", "core.quotepath=false", "diff", "--cached", "--", file_path])
    worktree = _git_out(cwd, ["-c", "core.quotepath=false", "diff", "--", file_path])
    if worktree.strip():
        return worktree
    # Untracked: synthesize an all-add diff (exits non-zero by design).
    _, out, _ = _git(cwd, ["-c", "core.quotepath=false", "diff", "--no-index", "--", os.devnull, file_path])
    return out


def file_diff_vs_head(cwd: str, file_path: str) -> str:
    """Working-tree-vs-HEAD diff for one file (the preview's diff view). Unlike
    review_diff, never all-adds a clean tracked file; only a genuinely untracked one."""
    if not _is_dir(cwd):
        return ""
    head = _git_out(cwd, ["-c", "core.quotepath=false", "diff", "HEAD", "--", file_path])
    if head.strip():
        return head
    code, raw, _ = _git(cwd, ["status", "--porcelain=v2", "-z", "--", file_path])
    if code != 0 or not raw.strip():
        return ""
    # v2 untracked format: "? path\0" — check for untracked tag
    if not any(rec and rec[0] == "?" for rec in raw.split("\0")):
        return ""
    _, out, _ = _git(cwd, ["-c", "core.quotepath=false", "diff", "--no-index", "--", os.devnull, file_path])
    return out


def review_stage(cwd: str, file_path: str | None) -> dict:
    _git_ok(cwd, ["add", "--", file_path] if file_path else ["add", "-A"])
    return {"ok": True}


def review_unstage(cwd: str, file_path: str | None) -> dict:
    _git_ok(cwd, ["reset", "-q", "HEAD", "--", file_path] if file_path else ["reset", "-q", "HEAD"])
    return {"ok": True}


def review_revert(cwd: str, file_path: str | None) -> dict:
    """Discard changes back to the committed state (restore tracked, remove untracked)."""
    target = ["--", file_path] if file_path else ["--", "."]
    _git(cwd, ["checkout", "HEAD", *target])
    _git(cwd, ["clean", "-fd", *target])
    return {"ok": True}


def review_rev_parse(cwd: str, ref: str | None) -> str | None:
    out = _git_out(cwd, ["rev-parse", ref or "HEAD"]).strip()
    return out or None


def review_commit(cwd: str, message: str, push: bool) -> dict:
    """Commit the working tree; stage everything first when nothing is staged."""
    _, raw, _ = _git(cwd, ["status", "--porcelain=v2", "-z"])
    if not any(_entry_staged(tag, xy) for tag, xy, _ in _walk_entries(raw)):
        _git_ok(cwd, ["add", "-A"])
    _git_ok(cwd, ["commit", "-m", message])
    if push:
        _review_push(cwd)
    return {"ok": True}


def _review_push(cwd: str) -> None:
    upstream = _git_out(cwd, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]).strip()
    if upstream:
        _git_ok(cwd, ["push"])
        return
    branch = _git_out(cwd, ["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    if branch and branch != "HEAD":
        _git_ok(cwd, ["push", "-u", "origin", branch])


def review_push(cwd: str) -> dict:
    _review_push(cwd)
    return {"ok": True}


def review_commit_context(cwd: str) -> dict:
    """Diff of what WILL commit + recent subjects, for drafting a commit message."""
    if not _is_dir(cwd):
        return {"diff": "", "recent": ""}
    code, raw, _ = _git(cwd, ["status", "--porcelain=v2", "-z"])
    if code != 0:
        return {"diff": "", "recent": ""}
    entries = list(_walk_entries(raw))

    has_staged = any(_entry_staged(tag, xy) for tag, xy, _ in entries)
    diff = _git_out(cwd, ["-c", "core.quotepath=false", "diff", "--cached"]) if has_staged else _git_out(cwd, ["-c", "core.quotepath=false", "diff", "HEAD"])
    if len(diff) > _COMMIT_CONTEXT_DIFF_MAX_CHARS:
        omitted = len(diff) - _COMMIT_CONTEXT_DIFF_MAX_CHARS
        diff = f"{diff[:_COMMIT_CONTEXT_DIFF_MAX_CHARS]}\n# diff truncated: {omitted} chars omitted\n"

    untracked = [path for tag, _xy, path in entries if tag == "?"]
    if untracked:
        visible = untracked[:_COMMIT_CONTEXT_UNTRACKED_MAX]
        note = "\n# New (untracked) files:\n" + "".join(f"#   {p}\n" for p in visible)
        if len(untracked) > len(visible):
            note += f"#   ... {len(untracked) - len(visible)} more omitted\n"
        diff = f"{diff}{note}" if diff else note

    return {"diff": diff or "", "recent": _git_out(cwd, ["log", "-n", "10", "--pretty=format:%s"]).strip()}


# ── ship flow (gh) ───────────────────────────────────────────────────────────


def _gh(cwd: str, args: list[str]) -> tuple[bool, str]:
    if not shutil.which("gh"):
        return False, ""
    # Same non-interactive contract as _git: these serve REST requests, so gh
    # must fail fast instead of prompting (GH_PROMPT_DISABLED is gh's own
    # documented kill-switch for interactive prompts).
    env = noninteractive_git_env()
    env["GH_PROMPT_DISABLED"] = "1"
    try:
        proc = subprocess.run(
            ["gh", *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='strict', timeout=_GH_TIMEOUT,
            stdin=subprocess.DEVNULL, env=env,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return False, ""
    return proc.returncode == 0, proc.stdout or ""


def review_ship_info(cwd: str) -> dict:
    """gh availability/auth + this branch's PR. ghReady false when gh missing/unauthed."""
    if not _is_dir(cwd):
        return {"ghReady": False, "pr": None}
    auth_ok, _ = _gh(cwd, ["auth", "status"])
    if not auth_ok:
        return {"ghReady": False, "pr": None}
    view_ok, out = _gh(cwd, ["pr", "view", "--json", "url,state,number"])
    if not view_ok:
        return {"ghReady": True, "pr": None}
    try:
        pr = json.loads(out)
    except json.JSONDecodeError:
        return {"ghReady": True, "pr": None}
    if pr and pr.get("url"):
        return {"ghReady": True, "pr": {"url": pr["url"], "state": pr.get("state"), "number": pr.get("number")}}
    return {"ghReady": True, "pr": None}


# GraphQL asks per branch, so the answer can't be crowded out the way a
# `gh pr list` page can. Aliases let one request carry many branches; 50 keeps
# the document well inside GitHub's node budget.
_PR_QUERY_BRANCH_CHUNK = 50
_PR_QUERY_BRANCH_CAP = 300


_PR_NODE_FIELDS = "number state isDraft isCrossRepository title url headRefName"


def _pr_query(owner: str, name: str, branches: list[str], numbers: list[int]) -> str:
    fields = [
        f"b{i}: pullRequests(headRefName: {json.dumps(branch)}, first: 5, "
        f"orderBy: {{field: CREATED_AT, direction: DESC}}) "
        f"{{ nodes {{ {_PR_NODE_FIELDS} }} }}"
        for i, branch in enumerate(branches)
    ]
    # A PR recovered from a transcript is known by number, and asking for it
    # directly also tells us its branch — so it lands in the same by-branch map
    # as everything else.
    fields += [f"n{i}: pullRequest(number: {n}) {{ {_PR_NODE_FIELDS} }}" for i, n in enumerate(numbers)]
    return (
        f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{\n"
        + "\n".join(fields)
        + "\n} }"
    )


def _pr_payload(pr: dict) -> dict:
    return {
        "branch": str(pr.get("headRefName")),
        "draft": bool(pr.get("isDraft")),
        "number": int(pr.get("number") or 0),
        "state": str(pr.get("state") or "").lower(),
        "title": str(pr.get("title") or ""),
        "url": str(pr.get("url") or ""),
    }


def review_pr_list(cwd: str, branches: list[str], numbers: list[int] = None) -> dict:
    """The PRs on the given branches (plus any asked for by number). Asks GitHub
    about the branches we actually have sessions on rather than listing the
    repo's newest PRs and hoping ours are in the page."""
    if not _is_dir(cwd):
        return {"ghReady": False, "prs": []}
    wanted = list(dict.fromkeys(str(b) for b in (branches or []) if b))[:_PR_QUERY_BRANCH_CAP]
    by_number = list(dict.fromkeys(int(n) for n in (numbers or []) if n))[:_PR_QUERY_BRANCH_CAP]
    if not wanted and not by_number:
        return {"ghReady": False, "prs": []}
    repo_ok, repo_out = _gh(cwd, ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
    owner, _, name = repo_out.strip().partition("/")
    if not repo_ok or not owner or not name:
        # gh missing, unauthenticated, or no GitHub remote — all "nothing to badge".
        return {"ghReady": False, "prs": []}

    prs: list[dict] = []
    chunks = [
        (wanted[i : i + _PR_QUERY_BRANCH_CHUNK], [])
        for i in range(0, len(wanted), _PR_QUERY_BRANCH_CHUNK)
    ] + [
        ([], by_number[i : i + _PR_QUERY_BRANCH_CHUNK])
        for i in range(0, len(by_number), _PR_QUERY_BRANCH_CHUNK)
    ]
    for branch_chunk, number_chunk in chunks:
        ok, out = _gh(cwd, ["api", "graphql", "-f", f"query={_pr_query(owner, name, branch_chunk, number_chunk)}"])
        if not ok:
            continue
        try:
            repository = (json.loads(out).get("data") or {}).get("repository") or {}
        except json.JSONDecodeError:
            continue  # A malformed chunk drops its branches; the rest still resolve.
        for key, field in repository.items():
            if not field:
                continue
            if key.startswith("n"):
                # Asked for by number, so it's ours by construction — a fork PR
                # can't be recovered from our own transcript.
                if field.get("headRefName"):
                    prs.append(_pr_payload(field))
                continue
            # Fork PRs share our branch namespace: a contributor's `main` is how
            # a session sitting on trunk ends up badged with a stranger's closed
            # PR. Only this repo's own branches describe our sessions.
            nodes = field.get("nodes") or []
            pr = next((n for n in nodes if n and not n.get("isCrossRepository")), None)
            if pr and pr.get("headRefName"):
                prs.append(_pr_payload(pr))
    return {"ghReady": True, "prs": prs}


def review_create_pr(cwd: str) -> dict:
    """Create a PR for the current branch (push first), letting gh fill title/body."""
    try:
        _review_push(cwd)
    except RuntimeError:
        pass
    created, out = _gh(cwd, ["pr", "create", "--fill"])
    if not created:
        raise RuntimeError("gh pr create failed (is gh installed and authenticated?)")
    url = next((line for line in reversed(out.strip().splitlines()) if line.strip()), "")
    return {"url": url}


# ── worktrees & branches ─────────────────────────────────────────────────────


def _parse_worktrees(out: str) -> list[dict]:
    trees: list[dict] = []
    cur: dict | None = None
    for line in out.split("\n"):
        if line.startswith("worktree "):
            if cur:
                trees.append(cur)
            cur = {"path": line[9:].strip(), "branch": None, "detached": False, "bare": False, "locked": False}
        elif cur is None:
            continue
        elif line.startswith("branch "):
            cur["branch"] = line[7:].strip().replace("refs/heads/", "", 1)
        elif line == "detached":
            cur["detached"] = True
        elif line == "bare":
            cur["bare"] = True
        elif line.startswith("locked"):
            cur["locked"] = True
    if cur:
        trees.append(cur)
    return trees


def worktree_list(cwd: str) -> list[dict]:
    out = _git_out(cwd, ["worktree", "list", "--porcelain"])
    if not out:
        return []
    return [
        {
            "path": tree["path"],
            "branch": tree["branch"],
            "isMain": index == 0,
            "detached": tree["detached"],
            "locked": tree["locked"],
        }
        for index, tree in enumerate(_parse_worktrees(out))
    ]


def _main_root(cwd: str) -> str:
    for tree in worktree_list(cwd):
        if tree["isMain"]:
            return tree["path"]
    return cwd


def _sanitize_branch(name: str) -> str:
    value = str(name or "")
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"[^\w./-]", "", value)
    value = re.sub(r"-{2,}", "-", value)
    value = re.sub(r"/{2,}", "/", value)
    value = re.sub(r"\.{2,}", ".", value)
    return re.sub(r"^[-./]+|[-./]+$", "", value)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower())
    slug = re.sub(r"^-+|-+$", "", slug)[:40].rstrip("-")
    return slug or "work"


def _default_branch(cwd: str) -> str:
    remote = _git_out(
        cwd, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"]
    ).strip().replace("origin/", "", 1)
    if remote:
        return remote
    configured = _git_out(cwd, ["config", "--get", "init.defaultBranch"]).strip()
    if configured:
        return configured
    for branch in _TRUNK_BRANCHES:
        if _git_out(cwd, ["show-ref", "--verify", f"refs/heads/{branch}"]).strip():
            return branch
    return ""


def _ensure_repo(cwd: str) -> None:
    """A new project folder may not be a repo (or has no commit to branch from);
    init it with a root commit so worktrees just work. No-op for a committed repo."""
    inside = _git_out(cwd, ["rev-parse", "--is-inside-work-tree"]).strip()
    needs_root = False
    if inside != "true":
        _git_ok(cwd, ["init"])
        needs_root = True
    else:
        code, _, _ = _git(cwd, ["rev-parse", "--verify", "HEAD"])
        needs_root = code != 0
    if needs_root:
        _git_ok(
            cwd,
            [
                "-c",
                "user.email=hermes@localhost",
                "-c",
                "user.name=Hermes",
                "commit",
                "--allow-empty",
                "-m",
                "Initial commit",
            ],
        )


def _unique_dir(base: str) -> str:
    candidate = base
    n = 1
    while os.path.exists(candidate):
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _remote_of_ref(cwd: str, name: str) -> str:
    """The remote a ref belongs to ("origin" for "origin/main"), or "" when the
    name is not a remote-tracking ref in this repo. Asks git rather than
    assuming the remote is called "origin" (mirrors the Electron op)."""
    if "/" not in name:
        return ""
    code, _, _ = _git(cwd, ["show-ref", "--verify", "--quiet", f"refs/remotes/{name}"])
    if code != 0:
        return ""
    return name.split("/", 1)[0]


def worktree_add(cwd: str, options: dict) -> dict:
    _ensure_repo(cwd)
    root = _main_root(cwd)
    options = options or {}

    requested = _sanitize_branch(options.get("existingBranch") or "")
    if options.get("existingBranch"):
        if not requested:
            raise RuntimeError("Branch name is required.")
        # "origin/feature" is a remote-tracking ref, not a branch git can check
        # out — `git worktree add <dir> origin/feature` detaches HEAD. Create a
        # local branch with the same short name that tracks the remote ref,
        # like `git switch feature` does for a branch on exactly one remote.
        # (Parity with the Electron op; a remote gateway serves this mirror, so
        # the desktop's convert-a-branch flow must behave identically. #81724)
        remote = _remote_of_ref(root, requested)
        existing = requested.split("/", 1)[1] if remote else requested
        if not remote and existing == _default_branch(root):
            _git_ok(root, ["switch", existing])
            return {"path": root, "branch": existing, "repoRoot": root}
        target = _unique_dir(os.path.join(root, ".worktrees", _slugify(existing)))
        if remote:
            # Best-effort freshness: the remote-tracking ref is stale if the
            # user did not fetch recently. On failure (offline, branch gone)
            # the last known ref is still there to branch from.
            _git(root, ["fetch", remote, existing])
            _git_ok(root, ["worktree", "add", "--track", "-b", existing, target, requested])
            return {"path": target, "branch": existing, "repoRoot": root}
        _git_ok(root, ["worktree", "add", target, existing])
        return {"path": target, "branch": existing, "repoRoot": root}

    slug = _slugify(options.get("name") or f"work-{os.urandom(4).hex()}")
    branch = _sanitize_branch(options.get("branch") or "") or f"hermes/{slug}"
    target = _unique_dir(os.path.join(root, ".worktrees", slug))
    args = ["worktree", "add", "-b", branch, target]
    if options.get("base"):
        base = str(options["base"])
        # Remote-tracking branches may be stale or missing; fetch just that
        # branch so the local ref is up to date before branching. Ignore fetch
        # failures (offline / no remote) — git will use whatever local ref
        # exists, or raise a clear error below if the ref is entirely missing.
        if base.startswith("origin/"):
            remote_branch = base[len("origin/"):]
            _git(root, ["fetch", "origin", remote_branch])
            # Branching off a remote-tracking ref auto-sets up tracking (the
            # new branch silently wired to origin's upstream). The user wants a
            # standalone local branch — like `git checkout origin/main && git
            # checkout -b new` — so suppress it (parity with the Electron op).
            args.append("--no-track")
        args.append(base)
    code, _, err = _git(root, args)
    if code != 0:
        if "already exists" in (err or "").lower():
            _git_ok(root, ["worktree", "add", target, branch])
        else:
            raise RuntimeError(err.strip() or "git worktree add failed")
    return {"path": target, "branch": branch, "repoRoot": root}


def worktree_remove(cwd: str, worktree_path: str, force: bool) -> dict:
    root = _main_root(cwd)
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(worktree_path)
    _git_ok(root, args)
    return {"removed": worktree_path}


def branch_list(cwd: str) -> list[dict]:
    """Branches for the convert-a-branch picker: local heads first, then the
    remote-tracking refs that have no local head yet (a teammate's branch is
    reachable without a manual checkout). Parity with the Electron op — a
    remote gateway serves this mirror for the same desktop UI (#81724)."""
    out = _git_out(
        cwd, ["for-each-ref", "--format=%(refname:short)", "--sort=-committerdate", "refs/heads"]
    )
    if not out:
        return []
    trees = worktree_list(cwd)
    path_by_branch = {t["branch"]: t["path"] for t in trees if t["branch"]}
    trunk = _default_branch(cwd)
    locals_ = [name for name in (line.strip() for line in out.split("\n")) if name]
    local_set = set(locals_)
    remote_out = _git_out(
        cwd, ["for-each-ref", "--format=%(refname:short)", "--sort=-committerdate", "refs/remotes"]
    )
    remotes = [
        name
        for name in (line.strip() for line in remote_out.split("\n"))
        if name
        # "origin/HEAD" is a symbolic alias for the remote's default branch —
        # not a branch, and a duplicate row in the list.
        and not name.endswith("/HEAD")
        # A remote branch tracked locally is reachable via its local head; a
        # second row is noise, and checking out the remote ref detaches HEAD.
        and name.split("/", 1)[-1] not in local_set
    ]
    return [
        *(
            {
                "name": name,
                "checkedOut": name in path_by_branch,
                "isDefault": bool(trunk and name == trunk),
                "isRemote": False,
                "worktreePath": path_by_branch.get(name),
            }
            for name in locals_
        ),
        *(
            {
                # No local checkout, and never the local trunk.
                "name": name,
                "checkedOut": False,
                "isDefault": False,
                "isRemote": True,
                "worktreePath": None,
            }
            for name in remotes
        ),
    ]


def branch_switch(cwd: str, branch: str) -> dict:
    target = _sanitize_branch(branch)
    if not target:
        raise RuntimeError("Branch name is required.")
    _git_ok(cwd, ["switch", target])
    return {"branch": target}


def base_branch_list(cwd: str) -> list[dict]:
    """Local heads + remote-tracking refs for the base-branch picker.

    The remote default (origin/HEAD) is flagged so the UI can preselect it.
    """
    out = _git_out(
        cwd,
        [
            "for-each-ref",
            "--format=%(refname:short)\t%(committerdate:iso)",
            "--sort=-committerdate",
            "refs/heads",
            "refs/remotes",
        ],
    )
    if not out:
        return []
    remote_default = _git_out(
        cwd, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"]
    ).strip()
    local_default = _default_branch(cwd) if not remote_default else ""
    result: list[dict] = []
    for line in out.split("\n"):
        line = line.strip()
        if not line:
            continue
        name = line.split("\t")[0]
        result.append(
            {
                "name": name,
                "isRemote": name.startswith("origin/"),
                # origin/HEAD when a remote exists; otherwise the local
                # default (main/master/init.defaultBranch) so a no-remote
                # repo still flags its trunk.
                "isDefault": bool(
                    (remote_default and name == remote_default)
                    or (not remote_default and local_default and name == local_default)
                ),
            }
        )
    return result
