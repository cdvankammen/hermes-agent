#!/usr/bin/env python3
"""CI check: ensure no unprotected symlink-following sites exist.

This check catches two classes of dangerous symlink handling:

1. os.walk(followlinks=True) — can loop on symlink cycles.
2. shutil.copytree(...) without symlinks=False — by default copytree
   FOLLOWS symlinks in the source tree, copying the TARGET content. If a
   symlink in src points outside src (e.g. to /etc/passwd) the target is
   copied into dst — a data-leak / arbitrary-file-read vector when src is
   user-writable.

Usage:
    python scripts/ci/check_followlinks_safety.py [ROOT] [--run-tests]

Options:
    --run-tests   Also run pytest on cycle detection tests and fail if any fail.
                  Without this flag, only static regex scanning is performed.

Exit codes:
    0 - All symlink-following sites are protected (and tests pass if --run-tests)
    1 - Unprotected sites found OR cycle detection tests failed (FAIL)
    2 - Script error

LIMITATIONS:
    This script's PRIMARY mode is REGEX-ONLY static analysis. It scans source
    files for dangerous patterns but does NOT verify functional correctness.
    A PASS from this script means "no unprotected followlinks=True or copytree
    calls found" — it does NOT mean the cycle detection logic actually works.

    For FUNCTIONAL verification, use --run-tests to execute the dedicated
    cycle detection test suite (tests/agent/test_skill_utils_cycle_detection.py).
    The regex scan and functional tests are complementary:
      - Regex scan: catches NEW unprotected sites before they reach CI
      - Functional tests: verify the safety mechanisms actually prevent hangs

A site is considered protected if:
  For os.walk(followlinks=True):
    1. It is inside the walk_skills_safe() function (the approved safe wrapper), OR
    2. The line or surrounding 5 lines contain a '# SAFETY:' comment explaining
       why symlink cycles cannot occur at that site.
  For shutil.copytree(...):
    1. It passes symlinks=False explicitly (symlinks not followed — safe), OR
    2. The call (or surrounding context) includes a check_no_symlink_escape()
       pre-flight call that validates no escape symlinks exist in src, OR
    3. The call (or surrounding 5 lines) contains a '# SAFETY:' comment
       documenting why following/preserving symlinks at that site is safe.
    NOTE: symlinks=True alone is NOT sufficient — it preserves symlinks as-is,
    so an escape symlink in src still points outside in dst (data-leak vector).
"""

import re
import sys
from pathlib import Path

# The only approved followlinks=True wrapper
APPROVED_WRAPPER = "walk_skills_safe"

# Directories that are not first-party project source and must be skipped
SKIP_DIRS = {
    'venv', '.venv', 'node_modules', '.git', '__pycache__',
    'site-packages', '.tox', '.mypy_cache', '.hermes-runtime',
    'build', 'dist', '.eggs',
}

# Pattern to find os.walk calls with followlinks=True
# Captures the full call (across newlines) so we can exclude string literals.
FOLLOWLINKS_PATTERN = re.compile(
    r'os\.walk\s*\([^;]*?followlinks\s*=\s*True',
    re.DOTALL
)

# Pattern to find shutil.copytree calls — just the start of the call.
# We then scan forward up to 30 lines for the closing paren and keywords.
COPYTREE_PATTERN = re.compile(
    r'shutil\.copytree\s*\('
)

# Match an explicit symlinks= kwarg (True or False) in the call body.
COPYTREE_SYMLINKS_TRUE = re.compile(r'symlinks\s*=\s*True')
COPYTREE_SYMLINKS_FALSE = re.compile(r'symlinks\s*=\s*False')

# Safety comment pattern
SAFETY_COMMENT = re.compile(r'#\s*SAFETY:', re.IGNORECASE)


def _is_inside_string(full_text: str, pos: int) -> bool:
    """Heuristic: is position inside a string literal or comment?"""
    line_start = full_text.rfind('\n', 0, pos) + 1
    line = full_text[line_start:full_text.find('\n', pos)]
    # If the line is a comment, it's not code
    stripped = line.lstrip()
    if stripped.startswith('#'):
        return True
    # Count quotes before position on this line to detect string context
    prefix = full_text[line_start:pos]
    # Simple heuristic: if triple-quote appears an odd number of times
    # before this position in the file, we're inside a docstring
    triple_double = full_text[:pos].count('"""')
    triple_single = full_text[:pos].count("'''")
    if triple_double % 2 == 1 or triple_single % 2 == 1:
        return True
    return False


def _find_line_of(full_text: str, pos: int) -> int:
    """1-based line number of `pos` in `full_text`."""
    return full_text.count('\n', 0, pos) + 1


def _context_window(lines: list[str], line_no: int, before: int = 6, after: int = 5) -> str:
    """Return the joined text of `before`/`after` lines around `line_no` (1-based)."""
    start = max(0, line_no - 1 - before)
    end = min(len(lines), line_no - 1 + after)
    return '\n'.join(lines[start:end])


def check_file(filepath: Path) -> list[dict]:
    """Check a single file for unprotected symlink-following sites."""
    violations = []
    try:
        lines = filepath.read_text(encoding='utf-8', errors='replace').splitlines()
    except (OSError, UnicodeDecodeError):
        return violations

    full_text = '\n'.join(lines)

    # --- os.walk(followlinks=True) detection ---
    for match in FOLLOWLINKS_PATTERN.finditer(full_text):
        # Skip matches inside string literals / docstrings / comments
        if _is_inside_string(full_text, match.start()):
            continue

        line_start = _find_line_of(full_text, match.start())

        # Check if inside walk_skills_safe
        # Look backwards for 'def walk_skills_safe'
        in_wrapper = False
        for i in range(line_start - 1, max(0, line_start - 50), -1):
            if i < len(lines) and 'def walk_skills_safe' in lines[i]:
                in_wrapper = True
                break
            if i < len(lines) and lines[i].startswith('def ') and 'walk_skills_safe' not in lines[i]:
                break  # hit another function definition

        if in_wrapper:
            continue  # This is the approved wrapper, skip

        # Check for SAFETY comment in surrounding lines
        context = _context_window(lines, line_start)

        if SAFETY_COMMENT.search(context):
            continue  # Has documented safety rationale

        # Unprotected site found
        violations.append({
            'file': str(filepath),
            'line': line_start,
            'content': lines[line_start - 1].strip() if line_start <= len(lines) else '',
        })

    # --- shutil.copytree() detection ---
    for match in COPYTREE_PATTERN.finditer(full_text):
        # Skip matches inside string literals / docstrings / comments
        if _is_inside_string(full_text, match.start()):
            continue

        line_start = _find_line_of(full_text, match.start())

        # Scan forward up to 30 lines to find the call body (closing paren).
        # This handles multi-line calls with nested parens like str(x).
        body_end = min(len(lines), line_start + 30)
        call_body = '\n'.join(lines[line_start - 1:body_end])

        # Explicit symlinks=False means symlinks are NOT followed — safe.
        if COPYTREE_SYMLINKS_FALSE.search(call_body):
            continue

        # GAP-1 FIX: symlinks=True is NOT inherently safe. It preserves symlinks
        # as-is, so an escape symlink in src still points outside in dst.
        # Require either (a) a check_no_symlink_escape() pre-flight call in the
        # surrounding context, or (b) an explicit # SAFETY: comment.
        context = _context_window(lines, line_start, before=10, after=5)

        # Recognize check_no_symlink_escape() as a safety mechanism (GAP-4 fix)
        if 'check_no_symlink_escape' in context:
            continue

        if SAFETY_COMMENT.search(context):
            continue

        # symlinks=True without containment proof => violation
        # No explicit symlinks= kwarg => copytree follows symlinks by default => also violation

        violations.append({
            'file': str(filepath),
            'line': line_start,
            'content': lines[line_start - 1].strip() if line_start <= len(lines) else '',
        })

    return violations


def main():
    import argparse
    _desc = (__doc__ or '').split('\n')[0]
    parser = argparse.ArgumentParser(description=_desc)
    parser.add_argument('root', nargs='?', default='.', help='Root directory to scan')
    parser.add_argument('--run-tests', action='store_true',
                        help='Also run pytest on cycle detection tests')
    args = parser.parse_args()

    root = Path(args.root)
    if not root.exists():
        print(f"ERROR: Root path does not exist: {root}", file=sys.stderr)
        return 2

    all_violations = []
    files_checked = 0

    for py_file in sorted(root.rglob('*.py')):
        # Skip non-first-party directories
        parts = py_file.parts
        if any(p in SKIP_DIRS for p in parts):
            continue
        violations = check_file(py_file)
        if violations:
            all_violations.extend(violations)
        files_checked += 1

    print(f"Checked {files_checked} Python files")

    regex_failed = False
    if all_violations:
        print(f"\nFAIL: Found {len(all_violations)} unprotected symlink-following site(s):\n")
        for v in all_violations:
            print(f"  {v['file']}:{v['line']}")
            print(f"    {v['content']}")
            print()
        print("FIX: For os.walk, use walk_skills_safe() or add a '# SAFETY:' comment.")
        print("     For shutil.copytree, pass symlinks=False (or symlinks=True if by design)")
        print("     or add a '# SAFETY:' comment explaining why following symlinks is safe.")
        regex_failed = True
    else:
        print("PASS: All symlink-following sites are protected (regex scan)")

    # Optional functional test run
    tests_failed = False
    if args.run_tests:
        import subprocess
        test_files = [
            ('cycle detection', root / 'tests' / 'agent' / 'test_skill_utils_cycle_detection.py'),
            ('copytree detection', root / 'tests' / 'ci' / 'test_check_followlinks_copytree.py'),
        ]
        for label, test_file in test_files:
            print(f"\n--- Running {label} functional tests ---")
            if not test_file.exists():
                print(f"WARNING: Test file not found: {test_file}", file=sys.stderr)
                continue
            result = subprocess.run(
                [sys.executable, '-m', 'pytest', str(test_file), '-x', '-q'],
                cwd=str(root),
            )
            if result.returncode != 0:
                print(f"\nFAIL: {label} tests failed (exit {result.returncode})")
                tests_failed = True
            else:
                print(f"PASS: {label} functional tests all passed")

    if regex_failed or tests_failed:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
