"""Regression tests for #80, #81 and #82."""

import json
from types import SimpleNamespace

import pytest

from personal_stock_investment_system.research.analysis_provider import (
    OpenAIResearchAnalysisClient,
    ResearchAnalysisSettings,
    build_research_analysis_client,
)
from personal_stock_investment_system.research.correction_rules import (
    ResearchCorrectionRule,
    apply_research_correction_rules,
)
from personal_stock_investment_system.research.entrypoint import (
    PhaseOneResearchInput,
    run_phase_one_research_source_analysis,
)
from personal_stock_investment_system.research.quote_check import QUOTE_ISSUE_TYPE, verify_research_report_quotes
from personal_stock_investment_system.research.sources import (
    ResearchReport,
    ResearchSource,
    SourceReference,
    StockOpinion,
    TechnicalAnalysisNote,
)
from personal_stock_investment_system.research.statistical_report import (
    build_stock_consensus,
    generate_statistical_report,
)
from personal_stock_investment_system.research.stock_validation import (
    TaiwanListedCompany,
    TaiwanStockDirectory,
    verify_research_report_stock_mentions,
)

DIRECTORY = TaiwanStockDirectory(
    (TaiwanListedCompany("2330", "台積電", "listed"), TaiwanListedCompany("3037", "欣興", "listed")),
    "2026-12-22T00:00:00+00:00",
)


def _source(raw_text="逐字稿", publisher="節目甲"):
    return ResearchSource("youtube_public", "測試影片", raw_text, source_id="src_test", publisher=publisher)


def _opinion(speaker, code, name, locator, quote=""):
    return StockOpinion(
        speaker, code, name, "偏多", reference=SourceReference("src_test", "timestamp", locator, quote)
    )


def _consensus(opinions, publisher="節目甲"):
    return build_stock_consensus((ResearchReport(_source(publisher=publisher), stock_opinions=opinions),), DIRECTORY)[0]


@pytest.mark.parametrize("unknown", ["", "未判定", " 未提供 "])
def test_unidentified_speaker_is_not_counted(unknown):
    only_unknown = _consensus((_opinion(unknown, "2330", "台積電", "01:00"),))
    mixed = _consensus((_opinion("王老師", "2330", "台積電", "01:00"), _opinion(unknown, "2330", "台積電", "02:00")))

    assert (only_unknown.speaker_count, only_unknown.mention_count) == (0, 1)
    assert (mixed.speaker_count, mixed.mention_count) == (1, 2)


def test_unidentified_program_is_not_counted():
    assert _consensus((_opinion("王老師", "2330", "台積電", "01:00"),), publisher="未判定").program_count == 0


def test_every_name_used_for_one_code_is_verified_and_counted():
    report = verify_research_report_stock_mentions(
        ResearchReport(
            _source(),
            stock_opinions=(
                _opinion("王老師", "2330", "台積電", "01:00"),
                _opinion("李老師", "2330", "護國神山", "02:00"),
            ),
        ),
        DIRECTORY,
    )

    assert [item.company for item in report.stock_opinions] == ["台積電", "台積電"]
    assert "2330 護國神山" in [issue.target for issue in report.verification_issues]
    assert build_stock_consensus((report,), DIRECTORY)[0].speaker_count == 2


def test_code_only_mention_does_not_add_a_duplicate_issue():
    report = verify_research_report_stock_mentions(
        ResearchReport(
            _source(),
            stock_opinions=(_opinion("王", "2330", "", "01:00"), _opinion("李", "2330", "台積電", "02:00")),
        ),
        DIRECTORY,
    )

    assert [item.company for item in report.stock_opinions] == ["台積電", "台積電"]
    assert len(report.verification_issues) == 1


def test_corrected_company_keeps_its_technical_note():
    report = verify_research_report_stock_mentions(
        ResearchReport(
            _source(),
            stock_opinions=(_opinion("王老師", "3037", "新興電", "01:00"),),
            technical_notes=(TechnicalAnalysisNote("3037", "新興電", "均線", rationale="守月線"),),
        ),
        DIRECTORY,
    )

    assert report.technical_notes[0].company == "欣興"
    assert build_stock_consensus((report,), DIRECTORY)[0].evidence[0].technical_note == "守月線"


@pytest.mark.parametrize(
    ("env", "explicit", "expected"),
    [("false", None, False), (None, None, True), ("false", True, True), ("true", False, False)],
)
def test_web_search_setting_prefers_explicit_value_then_environment(monkeypatch, env, explicit, expected):
    monkeypatch.delenv("OPENAI_RESEARCH_ANALYSIS_WEB_SEARCH", raising=False)
    if env is not None:
        monkeypatch.setenv("OPENAI_RESEARCH_ANALYSIS_WEB_SEARCH", env)

    overrides = {} if explicit is None else {"enable_web_search": explicit}
    client = build_research_analysis_client(ResearchAnalysisSettings(provider="openai", **overrides))

    assert client.enable_web_search is expected


@pytest.mark.parametrize(
    "quote",
    ["台積電站上月線,量能放大", "站上月線，量能放大。", "台積電站上月線……可以留意"],
)
def test_quote_matches_across_segments_and_punctuation(quote):
    source = _source("[00:01:00] 台積電站上月線，\n[00:01:04] 量能放大，可以留意")
    report = verify_research_report_quotes(
        ResearchReport(source, stock_opinions=(_opinion("王", "2330", "台積電", "00:01:00", quote),))
    )

    assert report.verification_issues == ()
    assert report.stock_opinions[0].reference.quote_status == "已核對"


def test_fabricated_quote_is_flagged_in_report_and_statistics():
    source = _source("[00:01:00] 台積電站上月線")
    report = verify_research_report_quotes(
        ResearchReport(source, stock_opinions=(_opinion("王", "2330", "台積電", "00:01:00", "明年上看三千元"),))
    )

    issue = report.verification_issues[0]
    assert (issue.item_type, issue.status) == (QUOTE_ISSUE_TYPE, "待查證")
    assert report.stock_opinions[0].opinion == "未判定"

    class FakeClient:
        responses = SimpleNamespace(create=lambda **kwargs: SimpleNamespace(output_text='{"stocks": []}'))

    markdown = generate_statistical_report((report,), DIRECTORY, client=FakeClient()).markdown
    assert "引文在原文中找不到" in markdown
    assert "- 可追溯提及次數：1" in markdown
    assert "個別報告" in markdown and "網路搜尋" in markdown


def test_missing_source_text_is_not_treated_as_a_failed_quote():
    report = ResearchReport(_source(""), stock_opinions=(_opinion("王", "2330", "台積電", "01:00", "引文"),))

    assert verify_research_report_quotes(report) == report


def test_stock_correction_rule_does_not_resolve_a_quote_issue():
    source = _source("原文")
    report = verify_research_report_quotes(
        ResearchReport(source, stock_opinions=(_opinion("王", "2303", "台積電", "01:00", "不存在的引文"),))
    )
    target = report.verification_issues[0].target
    code, _, name = target.partition(" ")
    rules = tuple(
        ResearchCorrectionRule(raw_code, raw_name, "taiwan_stock", "2330", "台積電")
        for raw_code, raw_name in (("2303", "台積電"), (code, name))
    )

    corrected = apply_research_correction_rules(report, rules, DIRECTORY)

    assert corrected.stock_opinions[0].stock == "2330"
    assert [issue.status for issue in corrected.verification_issues] == ["待查證"]


def test_pipeline_checks_quotes_from_the_analysis_provider():
    reference = {"locator_type": "timestamp", "locator": "00:01:00", "quote": "原文沒有這句", "confidence": "高"}
    payload = {
        "summary": "摘要",
        "stock_opinions": [
            {
                "speaker": "王", "stock": "2330", "company": "台積電", "direction": "偏多",
                "opinion": "看多", "rationale": "站上月線", "reference": reference, "confidence": "高",
            }
        ],
    }
    fake = SimpleNamespace(
        responses=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(output_text=json.dumps(payload)))
    )

    result = run_phase_one_research_source_analysis(
        PhaseOneResearchInput("manual_text", title="測試", manual_text="[00:01:00] 台積電站上月線"),
        analysis_client=OpenAIResearchAnalysisClient(client=fake, enable_web_search=False),
        stock_directory=DIRECTORY,
    )

    assert QUOTE_ISSUE_TYPE in [issue.item_type for issue in result.report.verification_issues]
    assert QUOTE_ISSUE_TYPE in result.markdown
