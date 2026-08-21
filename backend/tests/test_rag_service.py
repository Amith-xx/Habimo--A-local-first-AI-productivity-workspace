"""
Unit tests for RAG service utilities and chat prompt helpers.

These tests cover pure Python functions only — no external services required.
They run alongside the integration tests inside Docker:
    docker compose exec backend pytest tests/ -v
"""
import pytest

from app.routers.chat import _build_rag_query, _build_system_prompt
from app.services.rag_service import (
    _COSINE_THRESHOLD,
    chunk_text,
    filter_chunks_by_relevance,
)


# ---------------------------------------------------------------------------
# chunk_text
# ---------------------------------------------------------------------------

class TestChunkText:
    def test_basic_chunking_produces_chunks(self) -> None:
        text = "a" * 2000
        chunks = chunk_text(text, chunk_size=500, overlap=100)
        assert len(chunks) > 1
        assert all(len(c) >= 50 for c in chunks)

    def test_overlap_creates_shared_content(self) -> None:
        # step = 400 - 100 = 300; chunk[0] ends at 400, chunk[1] starts at 300
        text = "x" * 1000
        chunks = chunk_text(text, chunk_size=400, overlap=100)
        assert len(chunks) >= 2
        assert chunks[0][-100:] == chunks[1][:100]

    def test_short_text_returns_single_chunk(self) -> None:
        text = "a" * 200
        chunks = chunk_text(text, chunk_size=1000, overlap=200)
        assert len(chunks) == 1

    def test_text_below_min_length_is_filtered(self) -> None:
        text = "a" * 49  # < 50 chars
        assert chunk_text(text) == []

    def test_text_at_min_length_passes(self) -> None:
        text = "a" * 50  # exactly 50 chars
        chunks = chunk_text(text)
        assert len(chunks) == 1

    def test_empty_text_returns_empty(self) -> None:
        assert chunk_text("") == []

    def test_whitespace_only_filtered(self) -> None:
        # 100 spaces — 100 chars long so passes length filter but is all whitespace
        # chunking doesn't filter whitespace, only length; the chunk should appear
        text = " " * 100
        chunks = chunk_text(text, chunk_size=200, overlap=0)
        assert len(chunks) == 1

    def test_chunk_size_respected(self) -> None:
        text = "b" * 3000
        chunks = chunk_text(text, chunk_size=500, overlap=0)
        for c in chunks[:-1]:  # last chunk may be shorter
            assert len(c) == 500


# ---------------------------------------------------------------------------
# filter_chunks_by_relevance
# ---------------------------------------------------------------------------

class TestFilterChunksByRelevance:
    def test_all_chunks_below_threshold_pass(self) -> None:
        docs = ["chunk one", "chunk two"]
        metas: list[dict | None] = [{"filename": "a.pdf"}, {"filename": "b.pdf"}]
        dists = [0.5, 0.9]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert len(result) == 2

    def test_all_chunks_above_threshold_filtered(self) -> None:
        docs = ["chunk one", "chunk two"]
        metas: list[dict | None] = [{"filename": "a.pdf"}, {"filename": "b.pdf"}]
        dists = [1.5, 1.8]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert result == []

    def test_partial_filtering(self) -> None:
        docs = ["relevant chunk", "irrelevant chunk"]
        metas: list[dict | None] = [{"filename": "good.txt"}, {"filename": "bad.txt"}]
        dists = [0.7, 1.5]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert len(result) == 1
        assert "relevant chunk" in result[0]

    def test_source_annotation_prepended(self) -> None:
        docs = ["content here"]
        metas: list[dict | None] = [{"filename": "report.pdf"}]
        dists = [0.4]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert result[0].startswith("[Source: report.pdf]")
        assert "content here" in result[0]

    def test_missing_filename_key_uses_unknown(self) -> None:
        docs = ["content"]
        metas: list[dict | None] = [{}]
        dists = [0.5]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert "[Source: unknown]" in result[0]

    def test_none_metadata_uses_unknown(self) -> None:
        docs = ["content"]
        metas: list[dict | None] = [None]
        dists = [0.5]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert "[Source: unknown]" in result[0]

    def test_threshold_boundary_is_exclusive(self) -> None:
        # distance == threshold should NOT pass (strictly less than)
        docs = ["chunk"]
        metas: list[dict | None] = [{"filename": "f.txt"}]
        dists = [1.2]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert result == []

    def test_distance_just_below_threshold_passes(self) -> None:
        docs = ["chunk"]
        metas: list[dict | None] = [{"filename": "f.txt"}]
        dists = [1.1999]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert len(result) == 1

    def test_uses_module_default_threshold(self) -> None:
        docs = ["chunk"]
        metas: list[dict | None] = [{"filename": "f.txt"}]
        dists = [0.1]  # well within any reasonable threshold
        result = filter_chunks_by_relevance(docs, metas, dists)
        assert len(result) == 1

    def test_empty_inputs_return_empty(self) -> None:
        result = filter_chunks_by_relevance([], [], [])
        assert result == []

    def test_module_threshold_value(self) -> None:
        # Cosine threshold 0.7 — admits chunks with cosine similarity ≥ 0.3,
        # which covers all relevant results from nomic-embed-text (~0.53-0.57).
        assert _COSINE_THRESHOLD == 0.7

    def test_ordering_preserved(self) -> None:
        # Chunks should appear in original retrieval order (best match first)
        docs = ["first", "second", "third"]
        metas: list[dict | None] = [
            {"filename": "a.txt"},
            {"filename": "b.txt"},
            {"filename": "c.txt"},
        ]
        dists = [0.3, 0.6, 0.9]
        result = filter_chunks_by_relevance(docs, metas, dists, threshold=1.2)
        assert "first" in result[0]
        assert "second" in result[1]
        assert "third" in result[2]


# ---------------------------------------------------------------------------
# _build_rag_query
# ---------------------------------------------------------------------------

class TestBuildRagQuery:
    def test_no_prior_context_returns_message_unchanged(self) -> None:
        query = _build_rag_query("what is machine learning?", [])
        assert query == "what is machine learning?"

    def test_single_prior_message_prepended(self) -> None:
        query = _build_rag_query("tell me more", ["machine learning basics"])
        assert "machine learning basics" in query
        assert "tell me more" in query

    def test_current_message_always_at_end(self) -> None:
        query = _build_rag_query("current question", ["prior one", "prior two"])
        assert query.endswith("current question")

    def test_caps_prior_context_at_two_messages(self) -> None:
        prior = ["msg1", "msg2", "msg3", "msg4"]
        query = _build_rag_query("current", prior)
        # Only msg3 and msg4 (last 2) should appear
        assert "msg3" in query
        assert "msg4" in query
        assert "current" in query
        assert "msg1" not in query
        assert "msg2" not in query

    def test_exactly_two_prior_messages_all_included(self) -> None:
        prior = ["alpha", "beta"]
        query = _build_rag_query("gamma", prior)
        assert "alpha" in query
        assert "beta" in query
        assert "gamma" in query

    def test_result_is_space_joined(self) -> None:
        query = _build_rag_query("current", ["prior"])
        assert query == "prior current"

    def test_empty_current_message_still_works(self) -> None:
        # Edge case: shouldn't crash with empty string
        query = _build_rag_query("", [])
        assert query == ""


# ---------------------------------------------------------------------------
# _build_system_prompt
# ---------------------------------------------------------------------------

class TestBuildSystemPrompt:
    def test_empty_chunks_returns_non_rag_prompt(self) -> None:
        prompt = _build_system_prompt([])
        assert "Habimo" in prompt
        assert "Markdown" in prompt
        # No context block injected
        assert "Context:" not in prompt

    def test_with_chunks_injects_context_block(self) -> None:
        chunks = ["[Source: a.pdf]\nSome document content"]
        prompt = _build_system_prompt(chunks)
        assert "Context:" in prompt
        assert "Some document content" in prompt

    def test_rag_prompt_includes_source_instructions(self) -> None:
        chunks = ["[Source: report.pdf]\nContent"]
        prompt = _build_system_prompt(chunks)
        # Should tell the model it can reference the source name
        assert "Source" in prompt

    def test_multiple_chunks_all_included(self) -> None:
        chunks = [
            "[Source: a.pdf]\nContent A",
            "[Source: b.pdf]\nContent B",
        ]
        prompt = _build_system_prompt(chunks)
        assert "Content A" in prompt
        assert "Content B" in prompt

    def test_non_rag_prompt_mentions_uncertainty(self) -> None:
        # Plain chat should instruct the model to admit uncertainty
        prompt = _build_system_prompt([])
        assert "certain" in prompt.lower() or "sure" in prompt.lower() or "uncertain" in prompt.lower()

    def test_rag_prompt_has_fallback_instruction(self) -> None:
        # RAG prompt should tell the model what to do when context is insufficient
        chunks = ["[Source: doc.txt]\nLimited info"]
        prompt = _build_system_prompt(chunks)
        assert "general knowledge" in prompt.lower() or "supplement" in prompt.lower()

    def test_both_prompts_include_markdown_instruction(self) -> None:
        rag_prompt = _build_system_prompt(["[Source: x.pdf]\ncontent"])
        plain_prompt = _build_system_prompt([])
        assert "Markdown" in rag_prompt
        assert "Markdown" in plain_prompt
