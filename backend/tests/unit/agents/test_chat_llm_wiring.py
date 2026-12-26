import pytest
from app.llm import get_chains
from app.prompts import _read_raw_prompt, load_prompt
from langchain_core.prompts import ChatPromptTemplate


def test_intradoc_prompt_json_examples_compatible_with_chat_template():
    """JSON schema blocks use literal braces; LangChain f-string templates require doubling."""
    _read_raw_prompt.cache_clear()
    for name, human, kwargs in (
        ("passage_concept_extraction", "{chunk_payload}", {"doc_title": "{doc_title}"}),
        ("consolidate_concepts", "{reduce_payload}", {"doc_title": "{doc_title}"}),
        (
            "worker_route",
            "{payload}",
            {
                "project_scope": "{project_scope}",
                "intent_guide": "static intent guide for template test",
            },
        ),
        (
            "document_structure",
            (
                "Purpose: {purpose}\n"
                "Max sections: {max_sections}\n\n"
                "Session context:\n{session_context_json}\n\n"
                "Outline (id, level, title):\n{outline_json}\n\n"
                "{body_block}"
            ),
            {},
        ),
    ):
        template = ChatPromptTemplate.from_messages(
            [
                ("system", load_prompt(name, **kwargs)),
                ("human", human),
            ]
        )
        if name == "document_structure":
            template.invoke(
                {
                    "purpose": "gist",
                    "max_sections": 4,
                    "session_context_json": '{"current_utterance": "gist"}',
                    "outline_json": ('{"outline": [{"id": "c0", "level": 1, "title": "A"}]}'),
                    "body_block": "Body excerpts omitted",
                }
            )


@pytest.mark.llm
def test_intradoc_chain_invoke():
    analysis = get_chains().intradoc.invoke(
        {
            "text": "We propose a new manipulation policy.",
            "doc_title": "Paper",
            "user_intent": "deep read",
        }
    )
    assert len(analysis["concepts"]) >= 1
    assert analysis["concepts"][0]["title"]
    assert analysis["doc_description"]
    assert analysis["passages"]
