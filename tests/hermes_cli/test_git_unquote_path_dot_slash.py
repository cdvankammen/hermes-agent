"""Tests for _git_unquote_path ./ prefix stripping (t_9b34356b → t_900fc90a).

The fix for t_9b34356b added ./ prefix stripping to _git_unquote_path so that
inputs like './"cafe\\314\\201.py"' are correctly unquoted to 'café.py' (NFC).

NOTE: As of 2026-08-31, _git_unquote_path lives in hermes_cli.web_git (moved
from hermes_cli.update_cmd). Tests import from web_git. The ./ prefix stripping
logic may or may not be present — these tests verify the expected behavior.
"""
import unicodedata
from hermes_cli.web_git import _git_unquote_path


# ── helper ──────────────────────────────────────────────────────────────
def _backslash():
    """Return a literal backslash (chr(92) == '\\'), avoiding Python's
    compile-time escape processing of octal sequences like \314."""
    return chr(92)


# ── Primary bug case: ./ + C-quoted NFD octals ─────────────────────────
def test_dot_slash_cquoted_nfd_octals():
    r''''."cafe\314\201.py"' → 'café.py' (NFC normalized).

    This is the primary bug case: git emits './' before a C-quoted path with
    octal-encoded non-ASCII bytes (NFD decomposed UTF-8: é = U+0065 + U+0301
    = bytes 0xCC 0x81 = octal \314\201).  The ./ prefix must be stripped
    before the C-quote wrapper is detected and decoded, then the decomposed
    accent run NFC-normalizes to 'café.py'.
    '''
    raw = '.' + '/' + '"cafe' + _backslash() + '314' + _backslash() + '201.py"'
    result = _git_unquote_path(raw)
    nfc = unicodedata.normalize('NFC', result)
    assert nfc == 'café.py', (
        f"Primary bug case failed: {raw!r} -> {result!r}, NFC={nfc!r}"
    )


# ── Unquoted ./ paths ──────────────────────────────────────────────────
def test_dot_slash_unquoted():
    r"""'./a.py' → 'a.py' — strips ./ on non-quoted paths."""
    assert _git_unquote_path('./a.py') == 'a.py', (
        "Failed to strip ./ from unquoted path"
    )


def test_dot_slash_unquoted_multiple():
    r"""'././b.py' → 'b.py' — strips multiple ./ prefixes."""
    assert _git_unquote_path('././b.py') == 'b.py', (
        "Failed to strip multiple ./ prefixes"
    )


# ── ./ + quoted path with precomposed UTF-8 ─────────────────────────────
def test_dot_slash_cquoted_precomposed():
    r''''."quoted\303\251.py"' → 'quotedé.py' (precomposed UTF-8).

    \303 = 0xC3, \251 = 0xA9 → U+00E9 (é precomposed) appended to the
    literal prefix 'quoted'. Task body had a copy-paste error saying
    'café.py' — the literal 'quoted' is part of the path.
    '''
    raw = '.' + '/' + '"quoted' + _backslash() + '303' + _backslash() + '251.py"'
    result = _git_unquote_path(raw)
    nfc = unicodedata.normalize('NFC', result)
    assert nfc == 'quotedé.py', (
        f"./ + precomposed failed: {raw!r} -> {result!r}, NFC={nfc!r}"
    )


# ── Regression: leading-space quoted path still works ───────────────────
def test_regression_leading_space_quoted():
    r'''" a.py" → ' a.py' — leading space preserved in quoted path.'''
    assert _git_unquote_path('" a.py"') == ' a.py', (
        "Regression: leading-space quoted path broken"
    )


# ── Regression: normal quoted path still works ──────────────────────────
def test_regression_normal_quoted_path():
    r'''"cafe\303\251.py" (precomposed UTF-8) → 'cafeé.py' — normal quoted path works.
    
    \303 = 0xC3, \251 = 0xA9 → U+00E9 (é precomposed). Decodes 'cafe' + é
    → 'cafeé.py'. Task body had copy-paste error saying 'café.py'.
    '''
    raw = '"cafe' + _backslash() + '303' + _backslash() + '251.py"'
    result = _git_unquote_path(raw)
    nfc = unicodedata.normalize('NFC', result)
    assert nfc == 'cafeé.py', (
        f"Regression: normal quoted path broken: {raw!r} -> {result!r}"
    )
