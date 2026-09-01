"""Regression tests for t_c95e42bf: _git_unquote_path must preserve quoted-form
whitespace.  The L2477 .strip() was stripping leading/trailing spaces that the
decoder preserved; fixed to .rstrip('\r\n') so only subprocess CR/LF noise is
removed and filenames with spaces are preserved intact.

Also covers t_1745ddf7: _canonical_numstat_path must preserve whitespace in
filenames (L2301, L2666, L2723, L2727, L2735, L2738, L2819, L4597 .strip()
sites replaced with .rstrip('\r\n')).
"""
from hermes_cli.web_git import _git_unquote_path, resolve_rename_path

# t_1745ddf7 originally referenced _canonical_numstat_path (update_cmd).
# That symbol was ported to web_git.resolve_rename_path (GAP-DEEP2-C/D).


def test_quoted_leading_space_unquotes_correctly():
    """'\" a.py\"' must decode to ' a.py' — leading space preserved."""
    assert _git_unquote_path('" a.py"') == ' a.py', (
        "Leading space in quoted path was stripped by .strip()"
    )


def test_quoted_trailing_space_unquotes_correctly():
    """'\"a.py \"' must decode to 'a.py ' — trailing space preserved."""
    assert _git_unquote_path('"a.py "') == 'a.py ', (
        "Trailing space in quoted path was stripped by .strip()"
    )


def test_quoted_both_leading_trailing_space_preserved():
    """'\" a.py \"' must decode to ' a.py ' — both spaces preserved."""
    assert _git_unquote_path('" a.py "') == ' a.py ', (
        "Both leading and trailing spaces stripped"
    )


def test_quoted_multiple_spaces_preserved():
    """Internal multiple spaces preserved: '\"a  b.py\"' -> 'a  b.py'."""
    assert _git_unquote_path('"a  b.py"') == 'a  b.py', (
        "Internal multiple spaces collapsed"
    )


def test_bare_path_unchanged():
    """Bare unquoted path is returned unchanged (no quote wrapping)."""
    assert _git_unquote_path('a.py') == 'a.py', "Bare path modified"


def test_bare_path_with_trailing_space_preserved():
    """Bare 'a.py ' — only \r\n would be stripped by the early return;
    a literal trailing space is preserved (the early-return branch at
    L2370-2371 only strips \r\n, not spaces)."""
    assert _git_unquote_path('a.py ') == 'a.py ', "Bare trailing space stripped"


def test_quoted_crlf_trailing_stripped():
    """Quoted path with trailing CRLF (subprocess noise) should be stripped."""
    # Simulate git output that ends with \r\n — the only thing that should be stripped
    result = _git_unquote_path('"a.py"\r\n')
    assert result == 'a.py', f"CRLF not stripped: got {result!r}"


def test_quoted_crlf_only_trailing_stripped():
    """Quoted path with trailing \r\n leaves leading spaces intact."""
    result = _git_unquote_path('" a.py"\r\n')
    assert result == ' a.py', f"CRLF stripping corrupted leading space: got {result!r}"


def test_real_git_checkout_leading_space():
    """End-to-end-like: a real git C-quoted path with a leading space
    (e.g. a file literally named ' readme.md').

    Git quotes the whole path when core.quotePath=true: the raw output is
    '\" readme.md\"'.  After unquoting the leading space must survive.
    """
    assert _git_unquote_path('" readme.md"') == ' readme.md', (
        "Leading space lost on real-git-style quoted path"
    )


def test_quoted_tab_and_space_combined():
    """Mixed whitespace: '\"\\ta.py \"' -> '\\ta.py ' (tab preserved, trailing space preserved)."""
    result = _git_unquote_path('"\ta.py "')
    assert result == '\ta.py ', f"Mixed whitespace corrupted: got {result!r}"


# ====================================================================
# t_1745ddf7: _canonical_numstat_path whitespace preservation tests
# ====================================================================

def test_canonical_numstat_path_leading_space_preserved():
    """' a.py' must stay ' a.py' — leading space is part of the filename."""
    assert resolve_rename_path(' a.py') == ' a.py', (
        "Leading space mangled by .strip()"
    )


def test_canonical_numstat_path_trailing_space_preserved():
    """'a.py ' must stay 'a.py ' — trailing space is part of the filename."""
    assert resolve_rename_path('a.py ') == 'a.py ', (
        "Trailing space mangled by .strip()"
    )


def test_canonical_numstat_path_both_spaces_preserved():
    """' a.py ' must stay ' a.py ' — both spaces are part of the filename."""
    assert resolve_rename_path(' a.py ') == ' a.py ', (
        "Both leading/trailing spaces mangled"
    )


def test_canonical_numstat_path_brace_rename_preserves_whitespace():
    """Brace-form rename: 'src/{old.py => new .py}' must produce
    'src/new .py' (destination filename, trailing space preserved)."""
    result = resolve_rename_path('src/{old.py => new .py}')
    assert result == 'src/new .py', f"Brace rename mangled space: got {result!r}"


def test_canonical_numstat_path_flat_rename_preserves_whitespace():
    """Flat-form rename: 'old.py => new .py' must produce
    'new .py' (destination filename, trailing space preserved)."""
    result = resolve_rename_path('old.py => new .py')
    assert result == 'new .py', f"Flat rename mangled space: got {result!r}"


def test_canonical_numstat_path_crlf_stripped():
    """CRLF from subprocess output must be stripped: 'a.py\\r\\n' -> 'a.py'."""
    result = resolve_rename_path('a.py\r\n')
    assert result == 'a.py', f"CRLF not stripped: got {result!r}"


def test_canonical_numstat_path_crlf_leading_space():
    """CRLF stripped but leading space preserved: ' a.py\\r\\n' -> ' a.py'."""
    result = resolve_rename_path(' a.py\r\n')
    assert result == ' a.py', f"CRLF+space handling wrong: got {result!r}"


def test_canonical_numstat_path_normal_path_unchanged():
    """Normal path with no whitespace is returned unchanged."""
    assert resolve_rename_path('src/deep/file.py') == 'src/deep/file.py', (
        "Normal path modified"
    )


def test_canonical_numstat_path_flat_rename_normal():
    """Normal flat rename works: 'a.py => b.py' -> 'b.py'."""
    assert resolve_rename_path('a.py => b.py') == 'b.py', (
        "Normal flat rename broken"
    )
