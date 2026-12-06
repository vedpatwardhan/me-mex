import json

from app.llm import chains
from app.llm.schemas import IntradocHydrateResult, IntradocManifestConcept, IntradocManifestResult
from langchain_core.runnables import RunnableLambda


def test_manifest_v2_pipeline_invokes_manifest_then_hydrate(monkeypatch):
    monkeypatch.setattr(chains.settings, "INTRADOC_PIPELINE", "manifest_v2")
    monkeypatch.setattr(chains.settings, "INGEST_EXTRACTION_CONCURRENCY", 2)
    manifest_calls = []
    hydrate_calls = []

    def structured_llm(schema, *, caller, **_kwargs):
        if caller == "IntraDoc.manifest":

            def manifest_run(inputs):
                manifest_calls.append(1)
                return IntradocManifestResult(
                    doc_description="Manifest summary.",
                    concepts=[
                        IntradocManifestConcept(
                            concept_id="c1",
                            title="Core idea",
                            section_ids=["s0"],
                        )
                    ],
                )

            return RunnableLambda(manifest_run)
        if caller == "IntraDoc.hydrate":

            def hydrate_run(inputs):
                payload = json.loads(inputs.to_messages()[-1].content)
                hydrate_calls.append(payload["concept_id"])
                return IntradocHydrateResult(
                    concept_id=payload["concept_id"],
                    title=payload["concept_title"],
                    description="Hydrated description.",
                )

            return RunnableLambda(hydrate_run)
        raise AssertionError(f"unexpected caller {caller}")

    monkeypatch.setattr(chains, "structured_llm", structured_llm)
    pipeline = chains._select_intradoc_chain()
    text = "# Paper\n\nBody text for the concept."
    result = pipeline.invoke(
        {
            "text": text,
            "doc_title": "Paper",
            "user_intent": "deep read",
            "structure_sections": [
                {
                    "id": "s0",
                    "title": "Body",
                    "start_char": 0,
                    "end_char": len(text),
                    "include_for_intradoc": True,
                }
            ],
        }
    )
    assert manifest_calls
    assert hydrate_calls == ["c1"]
    assert result["concepts"][0]["title"] == "Core idea"
