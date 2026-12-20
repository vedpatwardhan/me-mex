from app.agents.routing.source_reference import resolve_source_reference


def test_source_reference_uses_url_value_independent_of_custom_field_name():
    ref = resolve_source_reference(
        "Give me a short summary of the linked paper.",
        {"reading_material": "https://arxiv.org/abs/2605.11550"},
        selected_reference="https://arxiv.org/abs/2605.11550",
        selected_field="reading_material",
    )
    assert ref.url == "https://arxiv.org/pdf/2605.11550"
    assert ref.error is None


def test_source_reference_resolves_arxiv_id_from_arbitrary_field():
    ref = resolve_source_reference("Summarize this paper", {"source_key": "2605.11550"})
    assert ref.url == "https://arxiv.org/pdf/2605.11550"


def test_source_reference_reports_multiple_links():
    ref = resolve_source_reference(
        "Summarize these sources",
        {"first": "https://example.com/a", "second": "https://example.com/b"},
    )
    assert ref.url is None
    assert "multiple" in (ref.error or "")


def test_supervisor_selected_reference_must_be_user_supplied():
    ref = resolve_source_reference(
        "Summarize the attached paper.",
        {"reading_material": "https://example.org/paper.pdf"},
        selected_reference="https://example.org/other-paper.pdf",
        selected_field="reading_material",
    )
    assert ref.url is None
    assert "does not match" in (ref.error or "")
