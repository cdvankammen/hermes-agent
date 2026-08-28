#!/usr/bin/env python3
"""Unit tests for check_followlinks_safety.py copytree detection."""

import sys
import tempfile
import textwrap
from pathlib import Path

# Add scripts/ci to path so we can import the checker
# tests/ci/ -> scripts/ci/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts" / "ci"))
from check_followlinks_safety import check_file


def _write_tmp(content: str) -> Path:
    """Write content to a temp .py file and return its path."""
    f = tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False)
    f.write(textwrap.dedent(content))
    f.close()
    return Path(f.name)


def test_copytree_no_symlinks_arg_flagged():
    """shutil.copytree without symlinks= should be flagged."""
    p = _write_tmp("""\
        import shutil
        shutil.copytree(src, dst)
    """)
    violations = check_file(p)
    assert len(violations) == 1, f"Expected 1 violation, got {len(violations)}: {violations}"
    assert "copytree" in violations[0]["content"]
    p.unlink()
    print("PASS: test_copytree_no_symlinks_arg_flagged")


def test_copytree_symlinks_false_not_flagged():
    """shutil.copytree with symlinks=False should NOT be flagged."""
    p = _write_tmp("""\
        import shutil
        shutil.copytree(src, dst, symlinks=False)
    """)
    violations = check_file(p)
    assert len(violations) == 0, f"Expected 0 violations, got {len(violations)}: {violations}"
    p.unlink()
    print("PASS: test_copytree_symlinks_false_not_flagged")


def test_copytree_symlinks_true_not_flagged():
    """shutil.copytree with symlinks=True should NOT be flagged (explicit intent)."""
    p = _write_tmp("""\
        import shutil
        shutil.copytree(src, dst, symlinks=True)
    """)
    violations = check_file(p)
    assert len(violations) == 0, f"Expected 0 violations, got {len(violations)}: {violations}"
    p.unlink()
    print("PASS: test_copytree_symlinks_true_not_flagged")


def test_copytree_multiline_symlinks_true_not_flagged():
    """Multi-line copytree with symlinks=True and nested parens should NOT be flagged."""
    p = _write_tmp("""\
        import shutil
        shutil.copytree(
            str(src_resolved),
            str(dst),
            symlinks=True,
            dirs_exist_ok=False,
        )
    """)
    violations = check_file(p)
    assert len(violations) == 0, f"Expected 0 violations, got {len(violations)}: {violations}"
    p.unlink()
    print("PASS: test_copytree_multiline_symlinks_true_not_flagged")


def test_copytree_safety_comment_not_flagged():
    """copytree with # SAFETY: comment should NOT be flagged."""
    p = _write_tmp("""\
        import shutil
        # SAFETY: source is read-only install bridge
        shutil.copytree(src, dst)
    """)
    violations = check_file(p)
    assert len(violations) == 0, f"Expected 0 violations, got {len(violations)}: {violations}"
    p.unlink()
    print("PASS: test_copytree_safety_comment_not_flagged")


def test_copytree_in_string_not_flagged():
    """copytree inside a docstring or comment should NOT be flagged."""
    p = _write_tmp('''\
        def foo():
            """This function wraps shutil.copytree(src, dst) safely."""
            pass
    ''')
    violations = check_file(p)
    assert len(violations) == 0, f"Expected 0 violations, got {len(violations)}: {violations}"
    p.unlink()
    print("PASS: test_copytree_in_string_not_flagged")


def test_copytree_multiline_no_symlinks_flagged():
    """Multi-line copytree WITHOUT symlinks= should be flagged."""
    p = _write_tmp("""\
        import shutil
        shutil.copytree(
            src,
            dst,
            dirs_exist_ok=True,
        )
    """)
    violations = check_file(p)
    assert len(violations) == 1, f"Expected 1 violation, got {len(violations)}: {violations}"
    p.unlink()
    print("PASS: test_copytree_multiline_no_symlinks_flagged")


if __name__ == "__main__":
    test_copytree_no_symlinks_arg_flagged()
    test_copytree_symlinks_false_not_flagged()
    test_copytree_symlinks_true_not_flagged()
    test_copytree_multiline_symlinks_true_not_flagged()
    test_copytree_safety_comment_not_flagged()
    test_copytree_in_string_not_flagged()
    test_copytree_multiline_no_symlinks_flagged()
    print("\nAll 7 tests passed.")
