"""Unit tests for similarity measures — jaccard() and cosine_multiset().

Covers: identity, disjoint, partial overlap, empty inputs, symmetrics,
multiset handling.
"""
from __future__ import annotations

import pytest
import hermes_cli.card_similarity as cs


class TestJaccard:
    """Jaccard set similarity."""

    def test_identical_sets(self):
        a = frozenset({"a", "b", "c"})
        assert cs.jaccard(a, a) == 1.0

    def test_disjoint_sets(self):
        a = frozenset({"a", "b"})
        b = frozenset({"c", "d"})
        assert cs.jaccard(a, b) == 0.0

    def test_partial_overlap(self):
        a = frozenset({"a", "b", "c"})
        b = frozenset({"b", "c", "d"})
        # intersection = {b,c} = 2, union = {a,b,c,d} = 4
        assert abs(cs.jaccard(a, b) - 0.5) < 1e-9

    def test_one_empty(self):
        assert cs.jaccard(frozenset(), frozenset({"a"})) == 0.0
        assert cs.jaccard(frozenset({"a"}), frozenset()) == 0.0

    def test_both_empty(self):
        assert cs.jaccard(frozenset(), frozenset()) == 0.0

    def test_symmetric(self):
        a = frozenset({"x", "y"})
        b = frozenset({"y", "z"})
        assert cs.jaccard(a, b) == cs.jaccard(b, a)

    def test_subset_relationship(self):
        """A ⊂ B: |A∩B| / |A∪B| = |A| / |B|."""
        a = frozenset({"a", "b"})
        b = frozenset({"a", "b", "c", "d"})
        assert abs(cs.jaccard(a, b) - 0.5) < 1e-9

    def test_single_element_common(self):
        a = frozenset({"x"})
        b = frozenset({"x", "y", "z"})
        assert abs(cs.jaccard(a, b) - 1 / 3) < 1e-9


class TestCosineMultiset:
    """Cosine similarity over term frequencies."""

    def test_identical_multisets(self):
        a = ["x", "x", "y"]
        assert abs(cs.cosine_multiset(a, a) - 1.0) < 1e-9

    def test_disjoint_multisets(self):
        assert cs.cosine_multiset(["a", "a"], ["b", "b"]) == 0.0

    def test_partial_overlap(self):
        a = ["x", "x", "y"]
        b = ["x", "z"]
        score = cs.cosine_multiset(a, b)
        assert 0.0 < score < 1.0

    def test_empty_input(self):
        assert cs.cosine_multiset([], ["a"]) == 0.0
        assert cs.cosine_multiset(["a"], []) == 0.0

    def test_symmetric(self):
        a = ["m", "m", "n"]
        b = ["m", "o"]
        assert abs(cs.cosine_multiset(a, b) - cs.cosine_multiset(b, a)) < 1e-9

    def test_repeated_term_amplifies(self):
        """More repetitions of shared term → higher cosine."""
        shared = ["x"]
        a = shared + ["a"]
        b_high = shared * 3 + ["b"]
        b_low = shared + ["b"]
        score_high = cs.cosine_multiset(a, b_high)
        score_low = cs.cosine_multiset(a, b_low)
        assert score_high > score_low

    def test_identical_single_token(self):
        assert cs.cosine_multiset(["hello"], ["hello"]) == 1.0

    def test_many_unique_tokens(self):
        a = list("abcdefgh")
        b = list("ijklmnop")
        assert cs.cosine_multiset(a, b) == 0.0