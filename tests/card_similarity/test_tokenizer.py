"""Unit tests for tokenization — tokenize(), token_set(), STOPWORDS.

Covers: lowercase normalisation, punctuation/markdown stripping,
stopword toggle, empty/whitespace input, unicode safety.
"""
from __future__ import annotations

import pytest
import hermes_cli.card_similarity as cs


class TestTokenize:
    """Basic tokenization behaviour."""

    def test_lowercases_input(self):
        assert cs.tokenize("HELLO World") == ["hello", "world"]

    def test_strips_markdown(self):
        toks = cs.tokenize("`code` **bold** #heading [link](url) > quote")
        for t in toks:
            assert t.isalnum(), f"bare punctuation leaked: {t!r}"

    def test_keeps_numbers(self):
        assert "42" in cs.tokenize("issue 42")
        assert "v2" in cs.tokenize("version v2")

    def test_split_on_whitespace(self):
        # Note: 'a' is a stopword, so use non-stopword tokens
        toks = cs.tokenize("  foo   bar  baz  ")
        assert toks == ["foo", "bar", "baz"]

    def test_empty_string(self):
        assert cs.tokenize("") == []

    def test_none_input(self):
        assert cs.tokenize(None) == []

    def test_punctuation_only(self):
        assert cs.tokenize("!!!@@@###") == []

    def test_unicode_accented_chars_split(self):
        # The regex [a-z0-9]+ does NOT match accented chars (é, ï, etc.)
        # so 'résumé' splits into 'r' + 'sum' + 'e' fragments.
        toks = cs.tokenize("résumé café")
        # Verify it doesn't crash and produces some tokens
        assert len(toks) > 0
        assert all(t.isascii() for t in toks)  # only ASCII alnum survives

    def test_markdown_heading_stripped(self):
        # 'build' and 'the' are stopwords; use non-stopword heading text
        toks = cs.tokenize("## Deploy nginx cluster")
        assert "deploy" in toks
        assert "nginx" in toks
        assert "#" not in " ".join(toks)

    def test_brackets_stripped(self):
        toks = cs.tokenize("Fix (urgent) [blocker]")
        assert "urgent" in toks
        assert "blocker" in toks


class TestStopwords:
    """Stopword filtering."""

    def test_stopwords_removed_by_default(self):
        full = cs.tokenize("the quick brown fox")
        stopless = cs.tokenize("the quick brown fox", stopwords=False)
        assert len(stopless) > len(full)
        assert "the" not in full

    def test_stopword_list_matches(self):
        for sw in ["the", "and", "for", "with", "task", "card"]:
            assert sw in cs._STOPWORDS, f"{sw} not in STOPWORDS"

    def test_stopwords_false_keeps_all_tokens(self):
        text = "a an and are as at be by for from in is it"
        toks = cs.tokenize(text, stopwords=False)
        assert len(toks) == len(text.split())

    def test_only_stopwords_returns_empty(self):
        # 'but' is NOT in the stopword list; use only actual stopwords
        assert cs.tokenize("the and or for", stopwords=True) == []


class TestTokenSet:
    """token_set() returns frozenset for Jaccard scoring."""

    def test_returns_frozenset(self):
        s = cs.token_set("hello world")
        assert isinstance(s, frozenset)

    def test_deduplicates(self):
        s = cs.token_set("hello hello hello world")
        assert len(s) == 2

    def test_stopwords_respected(self):
        s = cs.token_set("the and quick fox", stopwords=True)
        assert "the" not in s
        assert "quick" in s