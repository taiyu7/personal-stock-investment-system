"""Phase-one research source analysis entrypoint."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Callable, Literal

from personal_stock_investment_system.research.analysis_provider import (
    ResearchAnalysisClient,
    ResearchAnalysisResult,
    ResearchAnalysisSettings,
    analyze_research_source_with_provider,
)
from personal_stock_investment_system.research.markdown import render_research_report
from personal_stock_investment_system.research.output import ResearchReportOutputSettings, WrittenResearchReport, write_research_report_outputs
from personal_stock_investment_system.research.pdf import build_pdf_research_source
from personal_stock_investment_system.research.quote_check import verify_research_report_quotes
from personal_stock_investment_system.research.sources import ResearchReport, ResearchSource, ResearchSourceImportResult
from personal_stock_investment_system.research.stock_validation import (
    TaiwanStockDirectory,
    verify_research_report_stock_mentions,
)
from personal_stock_investment_system.research.asr import build_transcript_json_research_source
from personal_stock_investment_system.research.youtube import (
    YouTubePublicClient,
    YouTubeTranscriptSegment,
    YouTubeVideoMetadata,
    build_youtube_research_source,
)

ResearchInputKind = Literal["manual_text", "pdf", "youtube_public", "asr_transcript_json"]
ResearchPipelineProgressCallback = Callable[[str, str, str], None]


@dataclass(frozen=True)
class PhaseOneResearchInput:
    input_kind: ResearchInputKind
    title: str = ""
    manual_text: str = ""
    youtube_url: str = ""
    pdf_path: Path | str | None = None
    transcript_json_path: Path | str | None = None
    source_url: str = ""
    publisher: str = ""
    speaker: str = ""
    speakers: tuple[str, ...] = ()
    published_date: str = ""
    notes: str = ""


@dataclass(frozen=True)
class PhaseOneResearchResult:
    source: ResearchSource
    report: ResearchReport
    markdown: str
    import_result: ResearchSourceImportResult
    analysis_result: ResearchAnalysisResult
    written_outputs: tuple[WrittenResearchReport, ...] = ()
    statuses: tuple[str, ...] = ()


class TranscriptUnavailableYouTubeClient:
    def __init__(self, title: str = "", channel: str = "", published_date: str = "") -> None:
        self._metadata = YouTubeVideoMetadata(title=title, channel=channel, published_date=published_date)

    def fetch_metadata(self, video_id: str, youtube_url: str) -> YouTubeVideoMetadata:
        if self._metadata.title:
            return self._metadata
        return YouTubeVideoMetadata(title=f"YouTube 影片 {video_id}", channel=self._metadata.channel, published_date=self._metadata.published_date)

    def fetch_transcript(self, video_id: str) -> tuple[YouTubeTranscriptSegment, ...]:
        raise RuntimeError("transcript_unavailable")


class AvailableYouTubeCaptionClient(TranscriptUnavailableYouTubeClient):
    """Use existing public captions in the advanced YouTube URL import."""

    def __init__(self, title: str = "", channel: str = "", published_date: str = "", browser_config=None) -> None:
        super().__init__(title, channel, published_date)
        self.browser_config = browser_config

    def fetch_transcript(self, video_id: str) -> tuple[YouTubeTranscriptSegment, ...]:
        from personal_stock_investment_system.research.youtube_captions import (
            fetch_youtube_captions, fetch_youtube_captions_in_browser,
        )

        result = fetch_youtube_captions(f"https://www.youtube.com/watch?v={video_id}")
        if not result.segments and self.browser_config is not None:
            result = fetch_youtube_captions_in_browser(
                f"https://www.youtube.com/watch?v={video_id}", self.browser_config,
            )
        if not result.segments:
            raise RuntimeError(result.error or "transcript_unavailable")
        return tuple(
            YouTubeTranscriptSegment(segment.text, segment.start_seconds,
                                     (segment.end_seconds - segment.start_seconds)
                                     if segment.end_seconds is not None and segment.start_seconds is not None else None)
            for segment in result.segments
        )


def run_phase_one_research_source_analysis(
    source_input: PhaseOneResearchInput,
    *,
    output_settings: ResearchReportOutputSettings | None = None,
    youtube_client: YouTubePublicClient | None = None,
    analysis_settings: ResearchAnalysisSettings | None = None,
    analysis_client: ResearchAnalysisClient | None = None,
    stock_directory: TaiwanStockDirectory | None = None,
    report_date: date | None = None,
    progress_callback: ResearchPipelineProgressCallback | None = None,
    stop_on_analysis_failure: bool = False,
) -> PhaseOneResearchResult:
    statuses: list[str] = []
    import_result = _build_source_import_result(source_input, youtube_client=youtube_client)
    source = import_result.source
    statuses.append(import_result.status_message)
    if source_input.input_kind == "youtube_public" and import_result.status == "transcript_unavailable":
        statuses.append("未取得公開逐字稿，請手動貼上逐字稿或摘要後再分析。")
    _emit_progress(progress_callback, "analysis", "running", "正在使用研究彙整 provider 分析逐字稿。")
    analysis_result = analyze_research_source_with_provider(
        source,
        settings=analysis_settings,
        client=analysis_client,
    )
    _emit_progress(
        progress_callback,
        "analysis",
        "success" if analysis_result.is_available() else "failed",
        analysis_result.status_message,
    )
    report = analysis_result.report
    statuses.append(analysis_result.status_message)
    if stop_on_analysis_failure and not analysis_result.is_available():
        statuses.append("研究彙整未完成，未進行股票身分查核、報告輸出或本機寫檔。")
        return PhaseOneResearchResult(
            source=source,
            report=report,
            markdown=analysis_result.markdown or render_research_report(report),
            import_result=import_result,
            analysis_result=analysis_result,
            statuses=tuple(statuses),
        )
    report = verify_research_report_quotes(report)
    analysis_result = replace(analysis_result, report=report)
    report_style = (analysis_settings or ResearchAnalysisSettings()).report_style
    if stock_directory is not None and report_style == "structured_report":
        _emit_progress(progress_callback, "stock_validation", "running", "正在查核股票代號與公司名稱並產生 Markdown。")
        report = verify_research_report_stock_mentions(report, stock_directory)
        markdown = render_research_report(report)
        analysis_result = replace(analysis_result, report=report, markdown=markdown)
        statuses.append(
            f"已用官方上市／上櫃公司清單查核股票代號與公司名稱（{len(stock_directory.companies)} 筆）。"
        )
        _emit_progress(progress_callback, "stock_validation", "success", statuses[-1])
    else:
        markdown = analysis_result.markdown or render_research_report(report)
    written_outputs = write_research_report_outputs(
        report,
        settings=output_settings or ResearchReportOutputSettings.no_local_files(),
        markdown=markdown,
        report_date=report_date,
    )
    if written_outputs:
        statuses.append(f"已輸出 {len(written_outputs)} 份 Markdown。")
    else:
        statuses.append("未輸出本機檔案，可在介面顯示或提供一次性下載。")
    return PhaseOneResearchResult(
        source=source,
        report=report,
        markdown=markdown,
        import_result=import_result,
        analysis_result=analysis_result,
        written_outputs=written_outputs,
        statuses=tuple(statuses),
    )


def _emit_progress(
    callback: ResearchPipelineProgressCallback | None,
    stage: str,
    status: str,
    message: str,
) -> None:
    if callback is not None:
        callback(stage, status, message)


def _build_source_import_result(
    source_input: PhaseOneResearchInput,
    *,
    youtube_client: YouTubePublicClient | None,
) -> ResearchSourceImportResult:
    if source_input.input_kind == "manual_text":
        status_message = "手動文字來源可用。"
        if not source_input.manual_text.strip():
            status_message = "手動文字為空，分析結果會標記為未判定。"
        source = ResearchSource(
            source_type="manual_text",
            title=source_input.title or "手動研究文字",
            source_url=source_input.source_url,
            publisher=source_input.publisher,
            speaker=source_input.speaker,
            speakers=source_input.speakers,
            published_date=source_input.published_date,
            raw_text=source_input.manual_text.strip(),
            markdown_text=source_input.manual_text.strip(),
            notes=source_input.notes,
        )
        return ResearchSourceImportResult(
            source=source,
            status="manual_fallback",
            source_identifier="manual_text",
            status_message=status_message,
        )
    if source_input.input_kind == "pdf":
        if source_input.pdf_path is None:
            raise ValueError("PDF input requires pdf_path.")
        source = build_pdf_research_source(
            source_input.pdf_path,
            title=source_input.title or None,
            source_url=source_input.source_url,
            publisher=source_input.publisher,
            speaker=source_input.speaker,
            speakers=source_input.speakers,
            published_date=source_input.published_date,
            notes=source_input.notes,
        )
        status = "available"
        status_message = "PDF to Markdown 前處理完成。"
        if not source.raw_text.strip():
            status = "media_unavailable"
            status_message = "PDF 未抽取到文字，後續分析會標記為未判定或待查證。"
        return ResearchSourceImportResult(
            source=source,
            status=status,
            source_identifier=str(source_input.pdf_path),
            status_message=status_message,
        )
    if source_input.input_kind == "youtube_public":
        if not source_input.youtube_url.strip():
            raise ValueError("YouTube input requires youtube_url.")
        client = youtube_client or AvailableYouTubeCaptionClient(
            title=source_input.title,
            channel=source_input.publisher,
            published_date=source_input.published_date,
        )
        result = build_youtube_research_source(
            source_input.youtube_url,
            client=client,
            manual_text=source_input.manual_text,
            optional_title=source_input.title,
            optional_speaker=source_input.speaker,
            optional_notes=source_input.notes,
        )
        status_message = f"YouTube 逐字稿狀態：{result.transcript_status}"
        return ResearchSourceImportResult(
            source=result.source,
            status=result.import_result.status,
            source_identifier=result.import_result.source_identifier,
            status_message=status_message,
            error=result.import_result.error,
        )
    if source_input.input_kind == "asr_transcript_json":
        if source_input.transcript_json_path is None:
            raise ValueError("ASR transcript JSON input requires transcript_json_path.")
        return build_transcript_json_research_source(
            source_input.transcript_json_path,
            title=source_input.title or "",
            source_url=source_input.source_url,
            publisher=source_input.publisher,
            speaker=source_input.speaker,
            speakers=source_input.speakers,
            published_date=source_input.published_date,
            notes=source_input.notes,
        )
    raise ValueError(f"Unsupported input kind: {source_input.input_kind}")
