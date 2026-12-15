"""Chunking by topic: headings make sections, long sections are cut where the topic shifts."""

import pytest

from exhibition_assistant.ingestion.chunking import (
    CHUNKER_VERSION,
    Chunk,
    TopicChunker,
    Unit,
    pieces_of,
    split_sentences,
)
from tests.search_fakes import FakeEmbedder

CRATES = [
    "Crates stay closed while the crate humidity settles in the crate store.",
    "The crate humidity in the crate store is logged for every crate.",
    "A crate with rising crate humidity stays in the crate store longer.",
]
LIGHT = [
    "Lamps for paper keep the lux level low with lamps on dimmers.",
    "The lux level of the lamps is measured with a lux meter.",
    "Lamps above the lux limit are switched off until the lux level drops.",
]


def chunker(max_tokens: int = 60, min_tokens: int = 3) -> TopicChunker:
    return TopicChunker(FakeEmbedder(), max_tokens=max_tokens, min_tokens=min_tokens)


def words(text: str) -> int:
    return len(text.split())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Dr. Becker checks the logger. Then the crate opens.",
            ["Dr. Becker checks the logger.", "Then the crate opens."],
        ),
        (
            "Wait 24 hours. 2 people carry it! Is it dry? Yes.",
            ["Wait 24 hours.", "2 people carry it!", "Is it dry?", "Yes."],
        ),
        ("Keep it 1.5 m away, e.g. from vents.", ["Keep it 1.5 m away, e.g. from vents."]),
        (
            "Kisten z. B. im Depot lagern. Danach öffnen.",
            ["Kisten z. B. im Depot lagern.", "Danach öffnen."],
        ),
    ],
)
def test_sentences_end_at_punctuation_but_not_after_abbreviations(
    text: str, expected: list[str]
) -> None:
    assert split_sentences(text) == expected


def test_headings_make_sections_and_the_title_is_left_out() -> None:
    units = [
        Unit("title", "Handling guide", page=1),
        Unit("heading", "1. Packing", page=1, level=1),
        Unit("paragraph", CRATES[0], page=1),
        Unit("heading", "2. Lighting", page=1, level=1),
        Unit("paragraph", LIGHT[0], page=1),
    ]

    chunks = chunker().chunk(units)

    assert [(c.heading_path, c.text) for c in chunks] == [
        (("1. Packing",), CRATES[0]),
        (("2. Lighting",), LIGHT[0]),
    ]
    assert [c.ordinal for c in chunks] == [0, 1]


def test_subheadings_extend_the_heading_path() -> None:
    units = [
        Unit("heading", "Climate", page=1, level=1),
        Unit("heading", "Humidity", page=1, level=2),
        Unit("paragraph", CRATES[0], page=1),
        Unit("heading", "Light", page=2, level=1),
        Unit("paragraph", LIGHT[0], page=2),
    ]

    chunks = chunker().chunk(units)

    assert [c.heading_path for c in chunks] == [("Climate", "Humidity"), ("Light",)]


def test_a_long_section_is_cut_where_the_topic_changes() -> None:
    units = [
        Unit("heading", "Care", page=1, level=1),
        Unit("paragraph", " ".join(CRATES + LIGHT), page=1),
    ]
    limit = sum(words(sentence) for sentence in CRATES + LIGHT) - 1

    chunks = chunker(max_tokens=limit).chunk(units)

    assert [c.text for c in chunks] == [" ".join(CRATES), " ".join(LIGHT)]
    assert all(c.heading_path == ("Care",) for c in chunks)


def test_every_chunk_fits_the_limit_and_no_text_is_lost() -> None:
    sentences = (CRATES + LIGHT) * 3
    units = [Unit("paragraph", " ".join(sentences), page=1)]

    chunks = chunker(max_tokens=35).chunk(units)

    assert all(words(c.text) <= 35 for c in chunks)
    assert " ".join(c.text for c in chunks) == " ".join(sentences)


def test_a_small_section_is_merged_into_its_sibling_with_its_heading_as_text() -> None:
    units = [
        Unit("heading", "Rules", page=1, level=1),
        Unit("heading", "Gloves", page=1, level=2),
        Unit("paragraph", "Wear nitrile.", page=1),
        Unit("heading", "Lifting", page=2, level=2),
        Unit("paragraph", CRATES[0], page=2),
    ]

    chunks = chunker(min_tokens=5).chunk(units)

    assert len(chunks) == 1
    assert chunks[0].heading_path == ("Rules",)
    assert chunks[0].text == f"Gloves\nWear nitrile.\nLifting\n{CRATES[0]}"
    assert (chunks[0].page_start, chunks[0].page_end) == (1, 2)


def test_sections_under_different_parents_are_not_merged() -> None:
    units = [
        Unit("heading", "Rules", page=1, level=1),
        Unit("heading", "Gloves", page=1, level=2),
        Unit("paragraph", "Wear nitrile.", page=1),
        Unit("heading", "Lighting", page=1, level=1),
        Unit("paragraph", LIGHT[0], page=1),
    ]

    chunks = chunker(min_tokens=5).chunk(units)

    assert [c.heading_path for c in chunks] == [("Rules", "Gloves"), ("Lighting",)]


def test_list_items_and_paragraphs_keep_their_shape() -> None:
    units = [
        Unit("paragraph", "Before moving:", page=1),
        Unit("item", "Clear the route.", page=1),
        Unit("item", "Book the lift.", page=1),
    ]

    chunks = chunker().chunk(units)

    assert chunks[0].text == "Before moving:\n- Clear the route.\n- Book the lift."


def test_every_piece_keeps_its_start_and_page_for_sentence_citations() -> None:
    # ADR-0021: an answer cites one sentence, list item or table row, on its own page.
    units = [
        Unit("paragraph", "Before moving: clear the route. Dr. Becker books the lift.", page=1),
        Unit("item", "Wrap the frame.", page=2),
        Unit("row", "Room: Hall 1; Lux: 150", page=2),
    ]

    (chunk,) = chunker().chunk(units)

    assert chunk.sentences() == [
        ("Before moving: clear the route.", 1),
        ("Dr. Becker books the lift.", 1),
        ("- Wrap the frame.", 2),
        ("Room: Hall 1; Lux: 150", 2),
    ]
    assert chunk.sentence_starts == (0, 32, 59, 77)
    assert chunk.sentence_pages == (1, 1, 2, 2)


def test_merged_headings_are_pieces_too() -> None:
    units = [
        Unit("heading", "Rules", page=1, level=1),
        Unit("heading", "Gloves", page=1, level=2),
        Unit("paragraph", "Wear gloves.", page=1),
        Unit("heading", "Masks", page=3, level=2),
        Unit("paragraph", "Wear masks.", page=3),
    ]

    (chunk,) = chunker(min_tokens=10).chunk(units)

    assert chunk.sentences() == [
        ("Gloves", 1),
        ("Wear gloves.", 1),
        ("Masks", 3),
        ("Wear masks.", 3),
    ]


def test_a_chunk_without_offsets_is_one_piece() -> None:
    chunk = Chunk(0, (), 4, 4, " Old chunk. Two sentences. ", frozenset())
    assert chunk.sentences() == [("Old chunk. Two sentences.", 4)]
    assert pieces_of("a b", (0, 2), (1,), 7) == [("a b", 7)]  # offsets and pages disagree


def test_flags_travel_with_the_text_they_came_from() -> None:
    units = [
        Unit("heading", "Dock", page=1, level=1, flags=frozenset({"a"})),
        Unit("paragraph", CRATES[0], page=1, flags=frozenset({"b"})),
        Unit("heading", "Light", page=1, level=1),
        Unit("paragraph", LIGHT[0], page=1),
    ]

    chunks = chunker().chunk(units)

    assert [c.flags for c in chunks] == [frozenset({"a", "b"}), frozenset()]


def test_no_text_gives_no_chunks() -> None:
    assert chunker().chunk([Unit("title", "Only a title", page=1)]) == []


def test_the_identity_names_the_settings() -> None:
    assert chunker(max_tokens=60, min_tokens=3).identity() == {
        "version": str(CHUNKER_VERSION),
        "max_tokens": "60",
        "min_tokens": "3",
    }


@pytest.mark.parametrize(("max_tokens", "min_tokens"), [(10, 10), (10, 0), (10, 20)])
def test_impossible_limits_are_refused(max_tokens: int, min_tokens: int) -> None:
    with pytest.raises(ValueError, match="min_tokens"):
        chunker(max_tokens=max_tokens, min_tokens=min_tokens)
