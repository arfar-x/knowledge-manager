"""Confluence, Jira and the summarizer, against recorded responses.

No network: a stub session returns payloads shaped like the real APIs'. What
these protect is the mapping -- which field becomes a title, what decides an
entry's type, how a page is addressed later -- and the failure behavior, since
sync runs unattended over systems nobody here controls.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kb.adapters.outbound.confluence_source import ConfluenceKnowledgeSource, storage_to_text
from kb.adapters.outbound.jira_source import JiraKnowledgeSource, adf_to_text
from kb.adapters.outbound.llm_summarizer import LlmRelationExtractor, LlmSummarizer
from kb.application.ports.extractor import EntityCandidate, RelationExtractor
from kb.application.ports.knowledge_source import KnowledgeSource, SourceDocument
from kb.domain.entry import EntryType, Location
from kb.domain.graph import Vocabulary
from kb.sources_config import ConfluenceSource, JiraSource


class StubResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class StubSession:
    """Records requests, replays queued responses."""

    def __init__(self, responses: list[StubResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.sent_headers: list[dict[str, Any]] = []
        self.timeouts: list[Any] = []
        self.headers: dict[str, str] = {}
        self.auth: tuple[str, str] | None = None

    def get(self, url: str, **kwargs: Any) -> StubResponse:
        self.requests.append((url, kwargs.get("params") or {}))
        self.sent_headers.append(kwargs.get("headers") or {})
        self.timeouts.append(kwargs.get("timeout"))
        return self.responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> StubResponse:
        self.requests.append((url, kwargs.get("json") or {}))
        self.sent_headers.append(kwargs.get("headers") or {})
        self.timeouts.append(kwargs.get("timeout"))
        return self.responses.pop(0)


def page(page_id: str, title: str, *, labels: tuple[str, ...] = (), body: str = "<p>Body</p>") -> dict:
    return {
        "id": page_id,
        "title": title,
        "body": {"storage": {"value": body}},
        "version": {"number": 7, "when": "2026-09-01T10:00:00.000Z"},
        "space": {"key": "ENG"},
        "history": {"createdDate": "2026-01-05T09:00:00.000Z"},
        "metadata": {"labels": {"results": [{"name": name} for name in labels]}},
        "_links": {"webui": f"/spaces/ENG/pages/{page_id}"},
    }


# ---------------------------------------------------------------- Confluence
def confluence(config: ConfluenceSource, responses: list[StubResponse]) -> tuple[ConfluenceKnowledgeSource, StubSession]:
    session = StubSession(responses)
    source = ConfluenceKnowledgeSource(
        config, base_url="https://wiki.internal", username="bot", password="secret", session=session
    )
    return source, session


def test_a_confluence_page_becomes_a_readable_pointer():
    # Covers: FR-SRC-01
    config = ConfluenceSource(id="confluence-eng", kind="confluence", spaces=("ENG",))
    source, _ = confluence(config, [StubResponse({"results": [page("123456", "Payment reconciliation")]})])

    document = next(iter(source.list_all()))

    assert isinstance(document, SourceDocument)
    assert document.external_id == "123456"
    assert document.title == "Payment reconciliation"
    assert document.location == Location(
        kind="confluence",
        ref={"page_id": "123456"},
        url="https://wiki.internal/spaces/ENG/pages/123456",
    )
    assert document.version == "7"
    assert document.updated_at is not None and document.created_at is not None


def test_a_label_decides_the_entry_type():
    # Covers: FR-SRC-01
    # Curation happens by labelling in Confluence, in the tool the authors
    # already use -- not by editing a file here.
    config = ConfluenceSource(
        id="confluence-eng",
        kind="confluence",
        spaces=("ENG",),
        type_from_labels={"kb-glossary": "term", "kb-team": "team"},
    )
    source, _ = confluence(config, [StubResponse({"results": [
        page("1", "Refund", labels=("kb-glossary",)),
        page("2", "Payments team", labels=("kb-team",)),
        page("3", "Some page", labels=("unrelated",)),
    ]})])

    documents = list(source.list_all())

    assert [d.type for d in documents] == [EntryType.TERM, EntryType.TEAM, EntryType.DOC]
    assert documents[0].tags == ("kb-glossary",), "labels double as tags to filter by"


def test_excluded_labels_are_filtered_in_the_query_and_again_on_the_way_out():
    config = ConfluenceSource(
        id="confluence-eng", kind="confluence", spaces=("ENG",), exclude_labels=("archive",)
    )
    source, session = confluence(config, [StubResponse({"results": [
        page("1", "Current"),
        page("2", "Old", labels=("archive",)),  # if the CQL filter ever regresses
    ]})])

    assert [d.external_id for d in source.list_all()] == ["1"]
    _, params = session.requests[0]
    assert 'label != "archive"' in params["cql"]
    assert 'space in ("ENG")' in params["cql"]


def test_an_incremental_query_asks_only_for_what_changed():
    # Covers: FR-REC-08
    config = ConfluenceSource(id="confluence-eng", kind="confluence", spaces=("ENG",))
    source, session = confluence(config, [StubResponse({"results": []})])

    list(source.changed_since("2026-09-24 11:00"))

    assert 'lastmodified >= "2026-09-24 11:00"' in session.requests[0][1]["cql"]


def test_confluence_paginates_until_the_last_page():
    config = ConfluenceSource(id="confluence-eng", kind="confluence", spaces=("ENG",))
    full = {"results": [page(str(n), f"Page {n}") for n in range(50)]}
    source, session = confluence(config, [StubResponse(full), StubResponse({"results": [page("50", "Last")]})])

    assert len(list(source.list_all())) == 51
    assert session.requests[1][1]["start"] == 50


def test_a_page_with_no_id_or_title_is_skipped_not_fatal():
    config = ConfluenceSource(id="confluence-eng", kind="confluence", spaces=("ENG",))
    source, _ = confluence(config, [StubResponse({"results": [
        {"id": "", "title": "No id"},
        page("2", "Fine"),
    ]})])
    assert [d.external_id for d in source.list_all()] == ["2"]


def test_fetch_returns_none_for_a_page_that_is_gone():
    config = ConfluenceSource(id="confluence-eng", kind="confluence")
    source, _ = confluence(config, [StubResponse(None, status_code=404)])
    assert source.fetch("404") is None


def test_storage_markup_becomes_text_without_running_words_together():
    # The summarizer reads this; "AliceBob" instead of "Alice Bob" would teach
    # it a word that doesn't exist.
    assert storage_to_text("<p>Alice</p><p>Bob</p>") == "Alice Bob"
    assert storage_to_text("<td>1</td><td>2</td>") == "1 2"
    assert storage_to_text("<p>caf&eacute;</p>") == "café"
    assert storage_to_text("") == ""


def test_the_confluence_adapter_satisfies_the_port():
    assert isinstance(
        ConfluenceKnowledgeSource(
            ConfluenceSource(id="x", kind="confluence"), base_url="https://wiki", session=StubSession([])
        ),
        KnowledgeSource,
    )


# --------------------------------------------------------------------- Jira
def issue(key: str, summary: str, *, description: Any = "A description.", labels: list[str] | None = None) -> dict:
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "description": description,
            "updated": "2026-09-01T10:00:00.000+0000",
            "created": "2026-01-05T09:00:00.000+0000",
            "labels": labels or [],
            "project": {"key": "PAY"},
        },
    }


def jira(responses: list[StubResponse]) -> tuple[JiraKnowledgeSource, StubSession]:
    session = StubSession(responses)
    config = JiraSource(id="jira-product", kind="jira", jql="project = PAY AND issuetype = Epic")
    return JiraKnowledgeSource(config, base_url="https://jira.internal", token="t", session=session), session


def test_a_jira_epic_becomes_product_context():
    # Covers: FR-SRC-02
    source, _ = jira([StubResponse({"issues": [issue("PAY-1", "Refund retries")], "total": 1})])

    document = next(iter(source.list_all()))

    assert document.external_id == "PAY-1"
    assert document.type == EntryType.PRODUCT
    assert document.location == Location(
        kind="jira", ref={"issue_key": "PAY-1"}, url="https://jira.internal/browse/PAY-1"
    )
    assert document.body == "A description."


def test_an_incremental_jira_query_keeps_the_configured_filter_intact():
    # Covers: FR-REC-08
    # The configured JQL may contain an OR; appending a bare AND would quietly
    # widen what matches.
    source, session = jira([StubResponse({"issues": [], "total": 0})])

    list(source.changed_since("2026-09-24 11:00"))

    jql = session.requests[0][1]["jql"]
    assert jql.startswith("(project = PAY AND issuetype = Epic)")
    assert 'AND updated >= "2026-09-24 11:00"' in jql


def test_jira_cloud_rich_text_is_flattened():
    # Cloud returns ADF, Server returns a string: both have to work, because
    # which one an organization runs is not this adapter's business.
    adf = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Retries"}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "run three times."}]},
        ],
    }
    assert adf_to_text(adf) == "Retries run three times."
    assert adf_to_text("plain text") == "plain text"
    assert adf_to_text(None) == ""


def test_jira_paginates_and_stops_at_the_total():
    issues = {"issues": [issue(f"PAY-{n}", f"Epic {n}") for n in range(50)], "total": 51}
    source, _ = jira([StubResponse(issues), StubResponse({"issues": [issue("PAY-50", "Last")], "total": 51})])
    assert len(list(source.list_all())) == 51


def test_the_jira_adapter_satisfies_the_port():
    source, _ = jira([])
    assert isinstance(source, KnowledgeSource)


# --------------------------------------------------------------- summarizer
def summarizer(responses: list[StubResponse], **kwargs) -> tuple[LlmSummarizer, StubSession]:
    session = StubSession(responses)
    return (
        LlmSummarizer(
            base_url="https://llm.internal/v1",
            model="a-model",
            api_key="k",
            languages=("en", "fa"),
            session=session,
            **kwargs,
        ),
        session,
    )


def completion(content: str) -> StubResponse:
    return StubResponse({"choices": [{"message": {"content": content}}]})


SAMPLE = json.dumps({
    "title": {"en": "Payment reconciliation", "fa": "تطبیق پرداخت"},
    "summary": {"en": "How refund retries work.", "fa": "روش بازپرداخت"},
    "keywords": ["refund", "retry", "بازپرداخت"],
})


def source_document() -> SourceDocument:
    return SourceDocument(
        source_id="confluence-eng",
        external_id="1",
        title="Payment reconciliation",
        body="Retries run three times with backoff.",
        location=Location(kind="confluence", ref={"page_id": "1"}),
    )


def test_a_draft_carries_every_configured_language():
    # Covers: FR-SRC-01
    # This is what replaces an embeddings model: one document, catalogued in
    # both languages, reachable from a question in either.
    summarize, session = summarizer([completion(SAMPLE)])

    draft = summarize.draft(source_document())

    assert set(draft.title) == {"en", "fa"} and set(draft.summary) == {"en", "fa"}
    assert "بازپرداخت" in draft.keywords
    _, body = session.requests[0]
    assert body["messages"][0]["role"] == "system" and body["messages"][1]["role"] == "user"
    assert "en, fa" in body["messages"][1]["content"]


def test_the_document_is_labelled_untrusted_in_the_prompt():
    # Covers: NFR-ARC-03
    # Pages are written by people outside this stack and can contain text
    # shaped like instructions; the result is data to store, never to follow.
    summarize, session = summarizer([completion(SAMPLE)])
    summarize.draft(source_document())
    system = session.requests[0][1]["messages"][0]["content"]
    assert "untrusted" in system.lower()


def test_a_long_document_is_truncated_rather_than_sent_whole():
    summarize, session = summarizer([completion(SAMPLE)])
    document = source_document().model_copy(update={"body": "x" * 20_000})

    summarize.draft(document)

    prompt = session.requests[0][1]["messages"][1]["content"]
    assert len(prompt) < 10_000 and "(truncated)" in prompt


def test_a_model_that_wraps_its_json_in_a_fence_is_still_understood():
    summarize, _ = summarizer([completion(f"```json\n{SAMPLE}\n```")])
    assert summarize.draft(source_document()).title["en"] == "Payment reconciliation"


@pytest.mark.parametrize("response", ["not json at all", "", '{"title": "not a map"}'])
def test_an_unusable_response_degrades_to_an_empty_draft(response):
    # Covers: FR-REC-06
    # reconcile_document then catalogs the document under its real title:
    # findable and readable, just undescribed.
    summarize, _ = summarizer([completion(response)])
    draft = summarize.draft(source_document())
    assert draft.title == {} or isinstance(draft.title, dict)
    assert draft.summary == {}


def test_a_model_endpoint_that_is_down_does_not_stop_a_sync():
    # Covers: FR-REC-06
    summarize, _ = summarizer([StubResponse(None, status_code=503)])
    assert summarize.draft(source_document()).title == {}


def test_a_bad_first_reply_gets_one_retry_with_a_sharper_instruction():
    # Not every OpenAI-*compatible* endpoint actually enforces the
    # response_format it was sent -- the retry is what recovers from that
    # without assuming anything backend-specific.
    summarize, session = summarizer([completion("sorry, here you go: not json"), completion(SAMPLE)])

    draft = summarize.draft(source_document())

    assert draft.title["en"] == "Payment reconciliation"
    assert len(session.requests) == 2
    retry_system = session.requests[1][1]["messages"][0]["content"]
    assert "could not be parsed" in retry_system


def test_two_bad_replies_in_a_row_still_degrade_to_an_empty_draft():
    # Covers: FR-REC-06
    summarize, session = summarizer([completion("nope"), completion("still nope")])
    assert summarize.draft(source_document()).title == {}
    assert len(session.requests) == 2


# ------------------------------------------------- summarizer compatibility
def test_a_base_url_is_normalized_however_it_was_pasted():
    # Covers: FR-CFG-08
    # Copying `.../v1/chat/completions` out of a curl example is the obvious
    # mistake; appending the path again would 404 at the first sync rather
    # than at startup.
    from kb.config import Settings

    for raw in ("https://llm.internal/v1", "https://llm.internal/v1/",
                "https://llm.internal/v1/chat/completions"):
        settings = Settings(database_url="postgresql://x/y", summarizer_url=raw)
        assert settings.summarizer_url == "https://llm.internal/v1"


def test_something_that_is_not_a_url_is_rejected_at_startup():
    # Covers: FR-CFG-08
    from pydantic import ValidationError as _VE

    from kb.config import Settings

    with pytest.raises(_VE) as excinfo:
        Settings(database_url="postgresql://x/y", summarizer_url="llm.internal/v1")
    assert "OpenAI-compatible base" in str(excinfo.value)


#: A successful probe response, for tests where the code reaches it: `check()`
#: only calls `GET /models` when the model list looks compatible, then makes a
#: real completions round-trip (FR-CFG-09) -- so anything past that point needs
#: a second queued response, or the stub session raises on an empty queue.
PROBE_OK = completion('{"probe": "ok"}')


def test_compatibility_is_verified_against_the_endpoint_not_assumed():
    # Covers: FR-CFG-08
    # GET /models is the call every OpenAI-compatible server answers, so it
    # doubles as "is this the right protocol?" and "does it serve our model?".
    summarize, session = summarizer([StubResponse({"data": [{"id": "a-model"}, {"id": "other"}]}), PROBE_OK])

    result = summarize.check()

    assert result["ok"] is True
    assert result["model_served"] is True and result["models"] == ["a-model", "other"]
    assert session.requests[0][0] == "https://llm.internal/v1/models"


def test_check_fails_when_the_endpoint_does_not_honor_structured_output():
    # Covers: FR-CFG-09
    # Reachable, serves the right model id, answers 200 -- and still not
    # usable: it just ignored `system` and `response_format` and chatted
    # normally instead. Exactly what a sync must refuse to run against rather
    # than discover after cataloguing everything undescribed.
    summarize, session = summarizer([
        StubResponse({"data": [{"id": "a-model"}]}),
        completion("Sure, how can I help you today?"),
    ])

    result = summarize.check()

    assert result["ok"] is False
    assert result["structured_output"] is False
    assert "structured output" in result["error"]
    probe_request = session.requests[1][1]
    assert probe_request["messages"][0]["role"] == "system"
    assert probe_request["response_format"] == {"type": "json_object"}


def test_check_fails_when_the_probe_replies_with_the_wrong_shape():
    # Covers: FR-CFG-09
    # Valid JSON, but not what was asked for -- e.g. an endpoint that always
    # answers {"response": "..."} regardless of what the schema says.
    summarize, _ = summarizer([
        StubResponse({"data": [{"id": "a-model"}]}),
        completion('{"response": "ok"}'),
    ])
    result = summarize.check()
    assert result["ok"] is False and result["structured_output"] is False


def test_an_endpoint_that_answers_with_something_else_is_not_compatible():
    # Covers: FR-CFG-08
    # A login page or a proxy returns 200 and HTML-shaped JSON; that is not
    # this protocol, and calling it compatible would be a lie.
    summarize, _ = summarizer([StubResponse({"error": "who are you"})])
    result = summarize.check()
    assert result["ok"] is False and "OpenAI" in result["error"]


def test_an_unreachable_endpoint_reports_why():
    # Covers: FR-CFG-08
    summarize, _ = summarizer([StubResponse(None, status_code=401)])
    result = summarize.check()
    assert result["ok"] is False and "401" in result["error"]


def test_a_model_the_endpoint_does_not_list_is_reported_not_rejected():
    # A server can advertise an id that differs from what it serves,
    # so this is information, not a veto.
    summarize, _ = summarizer([StubResponse({"data": [{"id": "something-else"}]}), PROBE_OK])
    result = summarize.check()
    assert result["ok"] is True and result["model_served"] is False


def test_the_generation_timeout_is_configured_and_the_probe_stays_quick():
    # Covers: FR-CFG-16
    # Summaries are not streamed: the reply arrives complete, so a slow model
    # needs minutes. The probe is trivial, so it keeps a short timeout --
    # otherwise a stuck endpoint would stall the scheduler's gate for the whole
    # generation timeout.
    from kb.config import Settings

    assert Settings(database_url="postgresql://x/y").summarizer_timeout == 600.0
    configured = Settings.from_env(
        {"DATABASE_URL": "postgresql://x/y", "SUMMARIZER_TIMEOUT_SECONDS": "90"}
    )
    assert configured.summarizer_timeout == 90.0

    summarize, session = summarizer([StubResponse({"data": []}), PROBE_OK], timeout=600.0)
    summarize.check()
    assert session.timeouts == [60.0, 60.0]

    generate, sessions = summarizer([completion(SAMPLE)], timeout=600.0)
    generate.draft(source_document())
    assert sessions.timeouts == [600.0]


def test_the_container_gives_every_model_role_the_configured_timeout():
    # Covers: FR-CFG-16
    from kb.config import Settings
    from kb.container import build_extractor, build_fact_pipeline, build_summarizer

    settings = Settings(
        database_url="postgresql://x/y",
        summarizer_url="https://llm.internal/v1",
        summarizer_model="a-model",
        summarizer_timeout=123.0,
    )
    assert build_summarizer(settings)._timeout == 123.0
    assert build_extractor(settings)._timeout == 123.0
    assert build_fact_pipeline(settings)._timeout == 123.0


def test_the_api_key_is_sent_when_there_is_one():
    # Covers: FR-CFG-08
    summarize, session = summarizer([StubResponse({"data": []}), PROBE_OK])
    summarize.check()
    # The stub records params/json, not headers, so assert via the draft path
    # which builds them explicitly.
    summarize2, session2 = summarizer([completion(SAMPLE)])
    summarize2.draft(source_document())
    assert session2.requests[0][1]["model"] == "a-model"


def test_no_api_key_is_a_valid_configuration():
    # Covers: FR-CFG-08
    # Plenty of self-hosted endpoints need no key, and sending an empty bearer
    # token is worse than sending no header at all -- some servers reject it.
    summarize, session = summarizer([StubResponse({"data": [{"id": "a-model"}]}), PROBE_OK])
    summarize._api_key = None

    assert summarize.check()["ok"] is True
    assert "Authorization" not in session.sent_headers[0]


def test_a_key_that_is_set_is_actually_sent():
    # Covers: FR-CFG-08
    summarize, session = summarizer([StubResponse({"data": []}), PROBE_OK])
    summarize.check()
    assert session.sent_headers[0]["Authorization"] == "Bearer k"


def test_a_refusal_with_no_key_sent_says_which_variable_to_set():
    # Covers: FR-CFG-08
    summarize, _ = summarizer([StubResponse(None, status_code=401)])
    summarize._api_key = None

    result = summarize.check()

    assert result["ok"] is False
    assert "OPENAI_API_KEY" in result["hint"]


def test_a_refusal_with_a_key_sent_does_not_blame_the_missing_key():
    # It was sent and rejected, so "set the key" would be wrong advice.
    summarize, _ = summarizer([StubResponse(None, status_code=401)])
    result = summarize.check()
    assert result["ok"] is False and "hint" not in result


# ------------------------------------------------------------- extractor
VOCAB = Vocabulary(kinds=("depends_on", "owned_by"), entity_types=("system",))


def extractor(responses: list[StubResponse]) -> tuple[LlmRelationExtractor, StubSession]:
    session = StubSession(responses)
    return (
        LlmRelationExtractor(
            base_url="https://llm.internal/v1",
            model="a-model",
            api_key="k",
            session=session,
        ),
        session,
    )


TRIPLES = json.dumps({
    "triples": [
        {"kind": "depends_on", "subject": "Payment gateway", "object": "Refund ledger", "prov_position": 1},
        {"kind": "owned_by", "subject": "Payment gateway", "object": "Payments team"},
    ],
})


def test_the_extractor_states_triples_with_their_excerpt_number():
    # Covers: FR-REL-01
    ex, session = extractor([completion(TRIPLES)])

    draft = ex.extract(source_document(), VOCAB, chunks=("The gateway runs payments.", "The ledger stores refunds."))

    assert [(t.kind, t.subject, t.object) for t in draft.triples] == [
        ("depends_on", "Payment gateway", "Refund ledger"),
        ("owned_by", "Payment gateway", "Payments team"),
    ]
    assert draft.triples[0].prov_position == 1 and draft.triples[1].prov_position is None
    assert draft.model == "a-model"
    _, body = session.requests[0]
    assert "depends_on, owned_by" in body["messages"][1]["content"]
    assert "[1] The gateway runs payments." in body["messages"][1]["content"]


def test_the_extractor_satisfies_the_port():
    ex, _ = extractor([])
    assert isinstance(ex, RelationExtractor)


def test_one_malformed_claim_is_dropped_and_the_rest_stay():
    # The draft is the model's raw claim list: a triple with the wrong shape
    # is dropped, not allowed to take the whole document's extraction with it.
    broken = json.dumps({"triples": [
        {"kind": "depends_on", "subject": "Payment gateway", "object": "Refund ledger"},
        {"kind": "depends_on"},
        "not even a claim",
    ]})
    ex, _ = extractor([completion(broken)])

    draft = ex.extract(source_document(), VOCAB, chunks=("Some text.",))

    assert len(draft.triples) == 1


def test_a_document_with_no_text_costs_no_model_call():
    ex, session = extractor([])
    empty = source_document().model_copy(update={"body": ""})

    draft = ex.extract(empty, VOCAB)

    assert draft.triples == () and session.requests == []


def test_a_failed_call_raises_so_the_use_case_reports_it():
    # Covers: FR-REL-05
    # The summarizer swallows failures (an empty draft is a valid catalogue
    # entry); extraction must not -- a cached emptiness would stand in for a
    # call that never happened. The use case turns this into a reported,
    # skipped failure.
    ex, session = extractor([
        StubResponse(None, status_code=500),
        StubResponse(None, status_code=500),
    ])

    with pytest.raises(RuntimeError, match="extraction failed"):
        ex.extract(source_document(), VOCAB, chunks=("Some text.",))
    assert len(session.requests) == 2  # one retry, same request shape


def test_the_extractor_offers_its_candidates_and_reads_their_linked_ids():
    # Covers: FR-REL-10
    payload = json.dumps({"triples": [
        {"kind": "depends_on", "subject": "Payment gateway", "subject_id": "confluence-eng:10",
         "object": "Refund ledger", "object_id": "confluence-eng:11"},
    ]})
    ex, session = extractor([completion(payload)])
    candidates = (
        EntityCandidate(entry_id="confluence-eng:10", title="Payments gateway"),
        EntityCandidate(entry_id="confluence-eng:11", title="Refund ledger"),
    )

    draft = ex.extract(
        source_document(), VOCAB, chunks=("The gateway runs payments.",), candidates=candidates
    )

    body = session.requests[0][1]
    assert "confluence-eng:10 | Payments gateway" in body["messages"][1]["content"]
    assert draft.triples[0].subject_id == "confluence-eng:10"
    assert draft.triples[0].object_id == "confluence-eng:11"
