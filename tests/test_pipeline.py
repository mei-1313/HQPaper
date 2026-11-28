# ------------------------------------------------------------
# File: test_pipeline.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Unit tests for the HQPaper pipeline using mocks (no external network calls)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.collector import exclude_seen_papers, normalize_arxiv_id
from src.filter import evaluate_filter_rules, extract_code_urls, merge_metadata
from src.main import run_pipeline
from src.models import (
    AppConfig,
    AuthorMetrics,
    EnvSecrets,
    EvaluationConfig,
    EvaluatedPaper,
    FilterConfig,
    FilterDecision,
    FilteredPaper,
    PaperEvaluation,
    PaperMetadata,
    PathsConfig,
    RawPaper,
    SearchQueryPlan,
)
from src.query_builder import build_arxiv_query_string, build_query_plan
from src.reporter import render_markdown_report
from src.storage import fetch_seen_ids, init_db, load_recent_recommendations, save_evaluated_paper


def _sample_paper(
    arxiv_id: str = "2601.00001",
    abstract: str = "We study embodied physical AI policies.",
    days_ago: int = 3,
) -> RawPaper:
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    return RawPaper(
        arxiv_id=arxiv_id,
        title="Physical AI Policy Learning",
        abstract=abstract,
        authors=("Alice", "Bob"),
        published_at=now - timedelta(days=days_ago),
        categories=("cs.AI",),
        pdf_url=f"https://arxiv.org/pdf/{arxiv_id}.pdf",
        entry_url=f"https://arxiv.org/abs/{arxiv_id}",
    )


def test_build_arxiv_query_string() -> None:
    q = build_arxiv_query_string(("cs.AI", "cs.RO"), ("physical AI", "robotics"))
    assert q == '(cat:cs.AI OR cat:cs.RO) AND (all:"physical AI" OR all:robotics)'

    q_const = build_arxiv_query_string(
        ("q-fin.TR",),
        ("candlestick", "technical analysis"),
        ("Japan", "Japanese stock market"),
    )
    assert q_const == '(cat:q-fin.TR) AND (all:candlestick OR all:"technical analysis") AND (all:Japan OR all:"Japanese stock market")'


def test_build_query_plan_with_mock_gemini() -> None:
    mock_response = MagicMock()
    mock_response.text = (
        '{"intent_summary_en": "Papers on physical AI and embodied robotics", '
        '"keywords": ["physical AI", "embodied AI", "robotics"]}'
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response

    with patch("src.query_builder.genai.Client", return_value=mock_client):
        plan = build_query_plan(
            query_ja="フィジカルAIに関する論文",
            categories=("cs.AI",),
            api_key="dummy-key",
        )

    assert plan.original_query_ja == "フィジカルAIに関する論文"
    assert "physical AI" in plan.keywords
    assert "cat:cs.AI" in plan.arxiv_query


def test_normalize_and_exclude_seen_papers() -> None:
    assert normalize_arxiv_id("http://arxiv.org/abs/2501.12345v2") == "2501.12345"
    p1 = _sample_paper("2601.00001")
    p2 = _sample_paper("2601.00002")
    filtered = exclude_seen_papers((p1, p2), frozenset({"2601.00001"}))
    assert [p.arxiv_id for p in filtered] == ["2601.00002"]


def test_extract_code_urls_and_filter_conditions() -> None:
    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    cfg = FilterConfig(
        min_h_index=10,
        min_citations_per_year=5,
        top_venues=("NeurIPS", "ICRA"),
        top_institutions=("Google",),
        allow_cold_start_bypass=True,
    )

    # Condition C: GitHub URL in abstract
    p_code = _sample_paper(abstract="Code is at https://github.com/example/physical-ai.")
    urls = extract_code_urls(p_code.abstract)
    assert urls == ("https://github.com/example/physical-ai",)
    meta_c = merge_metadata(p_code.abstract, None, None)
    dec_c = evaluate_filter_rules(p_code, meta_c, cfg, now=now)
    assert dec_c.passed is True
    assert not dec_c.is_cold_start_bypass

    # Condition A: Author h-index >= 10
    p_old = _sample_paper(days_ago=120)
    meta_a = PaperMetadata(
        author_metrics=(AuthorMetrics(name="Alice", h_index=15),),
    )
    dec_a = evaluate_filter_rules(p_old, meta_a, cfg, now=now)
    assert dec_a.passed is True

    # Cold-start bypass for unindexed recent paper
    p_new = _sample_paper(days_ago=2)
    dec_bypass = evaluate_filter_rules(p_new, PaperMetadata(), cfg, now=now)
    assert dec_bypass.passed is True
    assert dec_bypass.is_cold_start_bypass is True

    # Reject old unindexed paper with no code URL
    dec_fail = evaluate_filter_rules(p_old, PaperMetadata(), cfg, now=now)
    assert dec_fail.passed is False


def test_storage_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "papers.db"
    init_db(db_path)

    paper = _sample_paper("2601.99999")
    evaluated = EvaluatedPaper(
        filtered_paper=FilteredPaper(
            paper=paper,
            metadata=PaperMetadata(has_code_url=True, code_urls=("https://github.com/a/b",)),
            decision=FilterDecision(passed=True, reasons=("Condition C: code repository URL found",)),
        ),
        evaluation=PaperEvaluation(
            relevance_score=9,
            novelty_score=8,
            rigor_score=8,
            summary_ja="1行目。\n2行目。\n3行目。",
            key_contributions=("貢献1", "貢献2"),
            is_recommended=True,
        ),
    )
    save_evaluated_paper(db_path, evaluated)
    assert "2601.99999" in fetch_seen_ids(db_path)
    recs = load_recent_recommendations(db_path)
    assert len(recs) == 1


def test_render_markdown_report() -> None:
    plan = SearchQueryPlan(
        original_query_ja="フィジカルAIに関する論文",
        intent_summary_en="Physical AI research",
        keywords=("physical AI",),
        categories=("cs.AI",),
        arxiv_query='(cat:cs.AI) AND (all:"physical AI")',
    )
    item = EvaluatedPaper(
        filtered_paper=FilteredPaper(
            paper=_sample_paper("2601.00001"),
            metadata=PaperMetadata(),
            decision=FilterDecision(passed=True, reasons=("Cold-start bypass",), is_cold_start_bypass=True),
        ),
        evaluation=PaperEvaluation(
            relevance_score=9,
            novelty_score=8,
            rigor_score=7,
            summary_ja="実世界ロボット制御の基盤モデルを提案。",
            key_contributions=("高い汎化性能",),
            is_recommended=True,
        ),
    )
    md = render_markdown_report(plan, (item,), total_collected=5, total_filtered=1)
    assert "フィジカルAIに関する論文" in md
    assert "Physical AI Policy Learning" in md
    assert "9/10" in md


@pytest.mark.asyncio
async def test_run_pipeline_end_to_end_mocked(tmp_path: Path) -> None:
    cfg = AppConfig(
        request_interval_seconds=0.0,
        paths=PathsConfig(
            db_path=str(tmp_path / "papers.db"),
            pdf_dir=str(tmp_path / "pdfs"),
            report_dir=str(tmp_path / "reports"),
        ),
        evaluation=EvaluationConfig(min_relevance_for_pdf=10, max_pdf_reviews=0),
    )
    secrets = EnvSecrets(gemini_api_key="dummy-key")
    plan = SearchQueryPlan(
        original_query_ja="フィジカルAIに関する論文",
        intent_summary_en="Physical AI",
        keywords=("physical AI",),
        categories=("cs.AI",),
        arxiv_query='(cat:cs.AI) AND (all:"physical AI")',
    )
    paper = _sample_paper("2601.11111", abstract="Code: https://github.com/org/repo")
    filtered = FilteredPaper(
        paper=paper,
        metadata=PaperMetadata(has_code_url=True, code_urls=("https://github.com/org/repo",)),
        decision=FilterDecision(passed=True, reasons=("Condition C",)),
    )
    evaluated = EvaluatedPaper(
        filtered_paper=filtered,
        evaluation=PaperEvaluation(
            relevance_score=8,
            novelty_score=8,
            rigor_score=8,
            summary_ja="テスト要約。",
            key_contributions=("テスト貢献",),
            is_recommended=True,
        ),
    )

    with (
        patch("src.main.build_query_plan", return_value=plan),
        patch("src.main.collect_arxiv_papers", return_value=(paper,)),
        patch("src.main.filter_accessible_pdf_papers", side_effect=lambda p, **_: p),
        patch("src.main.enrich_and_filter_papers", return_value=(filtered,)),
        patch("src.main.evaluate_papers", return_value=(evaluated,)),
    ):
        report_path, results = await run_pipeline("フィジカルAIに関する論文", cfg, secrets)

    assert report_path.exists()
    assert len(results) == 1
    assert "2601.11111" in fetch_seen_ids(cfg.paths.db_path)


def test_gui_pdf_save_and_app_render(tmp_path: Path) -> None:
    import tkinter as tk
    from src.gui import DEFAULT_MAX_RESULTS, HQPaperApp, download_paper_pdf, sanitize_filename

    assert sanitize_filename("A / B: Test?", "2601.22222") == "2601.22222_A_B_Test.pdf"

    item = EvaluatedPaper(
        filtered_paper=FilteredPaper(
            paper=_sample_paper("2601.22222"),
            metadata=PaperMetadata(has_code_url=True, code_urls=("https://github.com/a/b",)),
            decision=FilterDecision(passed=True, reasons=("Condition C",)),
        ),
        evaluation=PaperEvaluation(
            relevance_score=9,
            novelty_score=8,
            rigor_score=8,
            summary_ja="テスト要約です。",
            key_contributions=("貢献A",),
            is_recommended=True,
        ),
    )

    # Test PDF copy from local cache
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "2601.22222.pdf").write_bytes(b"%PDF-1.4 dummy")
    dest_dir = tmp_path / "out"
    saved = download_paper_pdf(item, dest_dir, cache_dir)
    assert saved.exists()
    assert saved.read_bytes() == b"%PDF-1.4 dummy"

    root = ctk.CTk() if False else None
    import customtkinter as ctk

    root = ctk.CTk()
    root.withdraw()
    try:
        app = HQPaperApp(root)
        assert app.max_results_var.get() == str(DEFAULT_MAX_RESULTS)
        assert DEFAULT_MAX_RESULTS == 3
        assert app.count_menu.cget("values") == [str(i) for i in range(1, 11)]
        assert app.search_button.cget("text") == "検索を実行"
        assert app.download_button.cget("text") == "PDFを一括保存"
        assert app.open_dir_button.cget("text") == "保存フォルダを開く"

        app._render_results((item,))
        assert len(app._card_widgets) == 1
        assert app.results_scroll._check_if_valid_scroll(".!ctkoptionmenu.!dropdown") is False
    finally:
        root.destroy()


def test_env_merge_and_settings_dialog(tmp_path: Path) -> None:
    import tkinter as tk
    from src.config import load_secrets
    from src.gui import HQPaperApp, merge_env_lines, save_env_secrets

    existing = "# comment\nGEMINI_API_KEY=old\nOTHER_VAR=keep\n"
    merged = merge_env_lines(
        existing,
        {"GEMINI_API_KEY": "new-key", "S2_API_KEY": "s2-key", "OPENALEX_EMAIL": "a@b.c"},
    )
    assert "# comment" in merged
    assert "GEMINI_API_KEY=new-key" in merged
    assert "OTHER_VAR=keep" in merged
    assert "S2_API_KEY=s2-key" in merged
    assert "OPENALEX_EMAIL=a@b.c" in merged

    env_file = tmp_path / ".env"
    save_env_secrets(
        env_file,
        {"GEMINI_API_KEY": "gui-secret", "S2_API_KEY": "", "OPENALEX_EMAIL": "me@example.com"},
    )
    loaded = load_secrets(env_file)
    assert loaded.gemini_api_key == "gui-secret"
    assert loaded.openalex_email == "me@example.com"

    import customtkinter as ctk

    root = ctk.CTk()
    root.withdraw()
    try:
        app = HQPaperApp(root, env_path=str(env_file))
        assert app.settings_button.cget("text") == "APIキー設定"
        win = app.open_settings_window()
        assert win.title() == "APIキー設定 - HQPaper"
        win.destroy()
    finally:
        root.destroy()


def test_evaluator_prompt_includes_academic_style_criteria() -> None:
    from src.evaluator import _build_abstract_prompt

    plan = SearchQueryPlan(
        original_query_ja="フィジカルAIに関する論文",
        intent_summary_en="Physical AI",
        keywords=("physical AI",),
        categories=("cs.AI",),
        arxiv_query='(cat:cs.AI) AND (all:"physical AI")',
    )
    filtered = FilteredPaper(
        paper=_sample_paper("2601.33333"),
        metadata=PaperMetadata(),
        decision=FilterDecision(passed=True, reasons=("Cold-start bypass",)),
    )
    prompt = _build_abstract_prompt(filtered, plan)
    assert "hedging" in prompt
    assert "rigor_score" in prompt
    assert "subjective hype" in prompt


def test_extract_introduction_text() -> None:
    from src.evaluator import extract_introduction_text

    sample = (
        "Title of Paper\n"
        "Abstract\n"
        "Short abstract.\n"
        "1. Introduction\n"
        "Physical AI is important.\n"
        "We propose a novel method.\n"
        "2. Related Work\n"
        "Previous methods did X.\n"
    )
    intro = extract_introduction_text(sample)
    assert "1. Introduction" in intro
    assert "Physical AI is important." in intro
    assert "2. Related Work" not in intro

    fallback = extract_introduction_text("No heading here.\nJust body text.", max_chars=15)
    assert fallback == "No heading here"


def test_sanitize_categories_and_zero_pass_fallback() -> None:
    from src.filter import apply_zero_pass_fallback
    from src.query_builder import sanitize_categories

    cats = sanitize_categories(("q-fin.TR", "invalid category!", "cs.LG", "q-fin.TR"), ("cs.AI",))
    assert cats == ("q-fin.TR", "cs.LG")
    assert sanitize_categories(("???",), ("cs.AI",)) == ("cs.AI",)

    rejected = FilteredPaper(
        paper=_sample_paper("2601.55555", days_ago=120),
        metadata=PaperMetadata(),
        decision=FilterDecision(passed=False, reasons=("Did not meet quantitative thresholds",)),
    )
    rescued = apply_zero_pass_fallback((rejected,))
    assert len(rescued) == 1
    assert rescued[0].decision.passed is True
    assert rescued[0].decision.is_cold_start_bypass is True


def test_estimate_run_cost_and_time_updates() -> None:
    import tkinter as tk
    from src.gui import HQPaperApp, estimate_run_cost_and_time

    cfg = AppConfig()
    est_5 = estimate_run_cost_and_time(5, cfg, fast_mode=True)
    est_1 = estimate_run_cost_and_time(1, cfg, fast_mode=True)
    assert "約" in est_5
    assert "秒" in est_5
    assert "$" in est_5
    assert "円" in est_5
    assert "目安" not in est_5
    assert "所要時間" not in est_5
    assert est_5 != est_1

    import customtkinter as ctk

    root = ctk.CTk()
    root.withdraw()
    try:
        app = HQPaperApp(root)
        assert app.query_var.get() == ""
        assert app.export_dir_button.cget("text") == "保存フォルダ設定"
        assert app.open_dir_button.cget("text") == "保存フォルダを開く"
        assert app.skip_saved_check.cget("text") == "保存フォルダに存在する論文はスキップ"
        assert app.skip_saved_var.get() is True
        assert not hasattr(app, "fast_mode_check")
        est_before = app.estimate_var.get()
        assert "$" in est_before and "秒" in est_before
        app.max_results_var.set("10")
        assert app.estimate_var.get() != est_before
        app._result_queue.put(("progress", (42, "テスト進捗")))
        app.root.update()
        assert app.progress_var.get() == 0.0
    finally:
        root.destroy()


def test_open_folder_in_explorer(tmp_path: Path) -> None:
    from src.gui import open_folder_in_explorer

    target = tmp_path / "open_me"
    with patch("src.gui.platform.system", return_value="Linux"), patch("src.gui.subprocess.Popen") as popen:
        open_folder_in_explorer(target)
        assert target.exists()
        popen.assert_called_once_with(["xdg-open", str(target)])


def test_save_export_dir_to_config(tmp_path: Path) -> None:
    from src.config import load_config
    from src.gui import save_export_dir_to_config

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("max_results: 3\n", encoding="utf-8")
    target_dir = str(tmp_path / "saved_pdfs")
    save_export_dir_to_config(cfg_file, target_dir)
    loaded = load_config(cfg_file)
    assert loaded.paths.export_dir == target_dir


def test_collect_existing_arxiv_ids_in_dir(tmp_path: Path) -> None:
    from src.collector import collect_existing_arxiv_ids_in_dir

    (tmp_path / "2611.30584_Do_Candlestick_Charts.pdf").write_bytes(b"%PDF")
    (tmp_path / "2501.12345v2.pdf").write_bytes(b"%PDF")
    (tmp_path / "notes.txt").write_text("ignore", encoding="utf-8")

    ids = collect_existing_arxiv_ids_in_dir(tmp_path)
    assert ids == frozenset({"2611.30584", "2501.12345"})


@pytest.mark.asyncio
async def test_run_pipeline_excludes_low_relevance_papers(tmp_path: Path) -> None:
    cfg = AppConfig(
        request_interval_seconds=0.0,
        paths=PathsConfig(
            db_path=str(tmp_path / "papers.db"),
            pdf_dir=str(tmp_path / "pdfs"),
            report_dir=str(tmp_path / "reports"),
        ),
        evaluation=EvaluationConfig(
            review_mode="abstract_only",
            min_relevance_to_show=6,
            max_pdf_reviews=0,
        ),
    )
    secrets = EnvSecrets(gemini_api_key="dummy-key")
    plan = SearchQueryPlan(
        original_query_ja="日本株式市場でのローソク足分析",
        intent_summary_en="Candlestick analysis in Japanese stock market",
        keywords=("candlestick",),
        constraint_keywords=("Japan",),
        categories=("q-fin.TR",),
        arxiv_query='(cat:q-fin.TR) AND (all:candlestick) AND (all:Japan)',
    )
    p_rel = _sample_paper("2611.00001")
    p_irrel = _sample_paper("2611.00002")
    ev_rel = EvaluatedPaper(
        filtered_paper=FilteredPaper(
            paper=p_rel,
            metadata=PaperMetadata(),
            decision=FilterDecision(passed=True, reasons=("Fast mode",)),
        ),
        evaluation=PaperEvaluation(
            relevance_score=8,
            novelty_score=7,
            rigor_score=7,
            is_recommended=True,
        ),
    )
    ev_irrel = EvaluatedPaper(
        filtered_paper=FilteredPaper(
            paper=p_irrel,
            metadata=PaperMetadata(),
            decision=FilterDecision(passed=True, reasons=("Fast mode",)),
        ),
        evaluation=PaperEvaluation(
            relevance_score=3,
            novelty_score=8,
            rigor_score=8,
            is_recommended=False,
        ),
    )

    with (
        patch("src.main.build_query_plan", return_value=plan),
        patch("src.main.collect_arxiv_papers", return_value=(p_rel, p_irrel)),
        patch("src.main.filter_accessible_pdf_papers", side_effect=lambda p, **_: p),
        patch("src.main.evaluate_papers", return_value=(ev_rel, ev_irrel)),
    ):
        _, results = await run_pipeline(
            "日本株式市場でのローソク足分析",
            cfg,
            secrets,
            save_report=False,
            top_k=3,
            fast_mode=True,
        )

    assert [r.filtered_paper.paper.arxiv_id for r in results] == ["2611.00001"]


def test_ask_directory_with_create_uses_zenity_on_linux(tmp_path: Path) -> None:
    from src.gui import ask_directory_with_create

    mock_proc = MagicMock(returncode=0, stdout=f"{tmp_path}\n")
    with (
        patch("src.gui.platform.system", return_value="Linux"),
        patch("src.gui.shutil.which", return_value="/usr/bin/zenity"),
        patch("src.gui.subprocess.run", return_value=mock_proc) as run_mock,
    ):
        chosen = ask_directory_with_create("保存先を選択", str(tmp_path))
        assert chosen == str(tmp_path)
        args = run_mock.call_args[0][0]
        assert args[0] == "zenity"
        assert "--directory" in args


def test_download_paper_pdf_with_status_skips_existing(tmp_path: Path) -> None:
    from src.gui import download_paper_pdf_with_status

    item = EvaluatedPaper(
        filtered_paper=FilteredPaper(
            paper=_sample_paper("2611.77777"),
            metadata=PaperMetadata(),
            decision=FilterDecision(passed=True, reasons=("Fast mode",)),
        ),
        evaluation=PaperEvaluation(
            relevance_score=9,
            novelty_score=8,
            rigor_score=8,
            is_recommended=True,
        ),
    )
    dest_dir = tmp_path / "export"
    dest_dir.mkdir()
    existing_file = dest_dir / "2611.77777_Existing.pdf"
    existing_file.write_bytes(b"%PDF-1.4 existing")

    path, skipped = download_paper_pdf_with_status(item, dest_dir, tmp_path / "cache")
    assert skipped is True
    assert path == existing_file


def test_gui_onboarding_dialog_when_api_key_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import customtkinter as ctk
    from src.gui import HQPaperApp

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(f"paths:\n  db_path: {tmp_path / 'papers.db'}\n", encoding="utf-8")

    root = ctk.CTk()
    root.withdraw()
    try:
        app = HQPaperApp(root, config_path=str(cfg_file), env_path=str(env_file))
        win = app._maybe_show_onboarding()
        assert win is not None
        assert win.title() == "HQPaper へようこそ"
        win.destroy()

        env_file.write_text("GEMINI_API_KEY=valid-test-key\n", encoding="utf-8")
        assert app._maybe_show_onboarding() is None
    finally:
        root.destroy()


@pytest.mark.asyncio
async def test_run_pipeline_cancel_event(tmp_path: Path) -> None:
    import threading
    from src.main import SearchCancelledError

    cfg = AppConfig(
        request_interval_seconds=0.0,
        paths=PathsConfig(
            db_path=str(tmp_path / "papers.db"),
            pdf_dir=str(tmp_path / "pdfs"),
            report_dir=str(tmp_path / "reports"),
        ),
    )
    secrets = EnvSecrets(gemini_api_key="dummy-key")
    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(SearchCancelledError):
        await run_pipeline(
            "フィジカルAI",
            cfg,
            secrets,
            cancel_event=cancel_event,
        )


def test_gui_cancel_button_and_search_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import tkinter as tk
    import customtkinter as ctk
    from src.gui import HISTORY_PLACEHOLDER, HQPaperApp
    from src.main import SearchCancelledError
    from src.storage import load_recent_queries, save_search_history

    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    db_path = tmp_path / "papers.db"
    save_search_history(db_path, "過去の検索クエリ1")
    save_search_history(db_path, "過去の検索クエリ2")

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        f"paths:\n  db_path: {db_path}\n  pdf_dir: {tmp_path / 'pdfs'}\n  report_dir: {tmp_path / 'reports'}\n",
        encoding="utf-8",
    )
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=dummy-key\n", encoding="utf-8")

    started = threading.Event()

    async def fake_run_pipeline(*args, **kwargs):
        cancel_ev = kwargs["cancel_event"]
        started.set()
        while not cancel_ev.is_set():
            await __import__("asyncio").sleep(0.01)
        raise SearchCancelledError("検索がキャンセルされました。")

    root = ctk.CTk()
    root.withdraw()
    try:
        app = HQPaperApp(root, config_path=str(cfg_file), env_path=str(env_file))
        assert app.cancel_button.cget("text") == "検索を中止"
        assert app.cancel_button.cget("state") == tk.DISABLED
        assert app.history_menu.cget("values") == ["過去の検索クエリ2", "過去の検索クエリ1"]

        app._on_history_selected("過去の検索クエリ1")
        assert app.query_var.get() == "過去の検索クエリ1"
        assert app.history_var.get() == HISTORY_PLACEHOLDER

        app.query_var.set("新しい検索クエリ")
        with patch("src.gui.run_pipeline", side_effect=fake_run_pipeline):
            app.start_search()
            assert app.cancel_button.cget("state") == tk.NORMAL
            assert "新しい検索クエリ" in load_recent_queries(db_path)
            assert started.wait(timeout=2.0)
            app.cancel_search()
            assert app._cancel_event is not None and app._cancel_event.is_set()

            # Wait for worker to enqueue search_cancelled and process queue
            for _ in range(50):
                root.update()
                if not app._is_running:
                    break
                __import__("time").sleep(0.02)

        assert app._is_running is False
        assert app.cancel_button.cget("state") == tk.DISABLED
        assert app.search_button.cget("state") == tk.NORMAL
        assert "中止" in app.status_var.get()
    finally:
        root.destroy()


def test_friendly_error_formatting_and_gui_display(tmp_path: Path) -> None:
    import customtkinter as ctk
    from src.errors import format_friendly_error
    from src.gui import HQPaperApp
    from src.main import SearchCancelledError

    assert "API" in format_friendly_error(ValueError("API_KEY_INVALID"))
    assert "上限" in format_friendly_error(RuntimeError("429 RESOURCE_EXHAUSTED"))
    assert "ネットワーク" in format_friendly_error(TimeoutError("timed out"))
    assert "404 Not Found" in format_friendly_error(Exception("Client error '404 Not Found'"))
    assert "アクセス制限" in format_friendly_error(
        Exception("Client error '403 Forbidden' for url 'https://example.com/paper.pdf'")
    )
    assert "中止" in format_friendly_error(SearchCancelledError("cancelled"))

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(f"paths:\n  db_path: {tmp_path / 'papers.db'}\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=dummy-key\n", encoding="utf-8")

    root = ctk.CTk()
    root.withdraw()
    try:
        app = HQPaperApp(root, config_path=str(cfg_file), env_path=str(env_file))
        app._is_running = True
        app._result_queue.put(("error", format_friendly_error(RuntimeError("429 quota exceeded"))))
        with patch("src.gui.messagebox.showerror") as showerror_mock:
            for _ in range(20):
                root.update()
                if not app._is_running:
                    break
                __import__("time").sleep(0.02)
            showerror_mock.assert_called_once()
            err_msg = showerror_mock.call_args[0][1]
            assert "上限" in err_msg
    finally:
        root.destroy()


def test_affiliation_constraint_prompt_and_header_extraction() -> None:
    from src.evaluator import _build_abstract_prompt, extract_first_page_header

    plan = SearchQueryPlan(
        original_query_ja="日本企業のフィジカルAIの論文",
        intent_summary_en="Physical AI papers from Japanese companies",
        keywords=("physical AI", "embodied AI"),
        affiliation_constraint="Japanese company",
        categories=("cs.AI", "cs.RO"),
        arxiv_query='(cat:cs.AI OR cat:cs.RO) AND (all:"physical AI" OR all:"embodied AI")',
    )
    filtered = FilteredPaper(
        paper=_sample_paper("2611.88888"),
        metadata=PaperMetadata(),
        decision=FilterDecision(passed=True, reasons=("Fast mode",)),
    )
    prompt = _build_abstract_prompt(
        filtered,
        plan,
        header_text="Taro Yamada\nPreferred Networks, Inc., Tokyo, Japan",
    )
    assert "Japanese company" in prompt
    assert "Preferred Networks, Inc." in prompt
    assert extract_first_page_header(b"not-a-pdf") == ""


def test_openalex_work_conversion_and_inverted_index() -> None:
    from src.collector import _openalex_work_to_raw_paper, reconstruct_abstract_from_inverted_index

    inv = {"Physical": [0], "AI": [1], "for": [2], "robotics.": [3]}
    assert reconstruct_abstract_from_inverted_index(inv) == "Physical AI for robotics."

    work = {
        "id": "https://openalex.org/W12345",
        "title": "Embodied Robot Learning",
        "publication_date": "2026-11-15",
        "ids": {"doi": "https://doi.org/10.48550/arxiv.2611.17638"},
        "abstract_inverted_index": inv,
        "authorships": [
            {
                "author": {"display_name": "Taro Suzuki"},
                "institutions": [{"display_name": "Sony Group Corporation"}],
            }
        ],
        "primary_location": {
            "pdf_url": "https://arxiv.org/pdf/2611.17638",
            "landing_page_url": "https://arxiv.org/abs/2611.17638",
        },
    }
    paper = _openalex_work_to_raw_paper(work)
    assert paper.arxiv_id == "2611.17638"
    assert paper.affiliations == ("Sony Group Corporation",)
    assert paper.abstract == "Physical AI for robotics."


@pytest.mark.asyncio
async def test_filter_accessible_pdf_papers_excludes_blocked() -> None:
    from src.collector import check_pdf_accessible_sync, filter_accessible_pdf_papers

    p_ok = _sample_paper("2611.00001")
    p_blocked = _sample_paper("2611.00002")

    def fake_check(url: str) -> bool:
        return "2611.00001" in url

    with patch("src.collector.check_pdf_accessible_sync", side_effect=fake_check):
        kept = await filter_accessible_pdf_papers((p_ok, p_blocked))
    assert [p.arxiv_id for p in kept] == ["2611.00001"]

    resp_403 = MagicMock(status_code=403, headers={"content-type": "text/html"})
    mock_client = MagicMock()
    mock_client.__enter__.return_value.head.return_value = resp_403
    with patch("src.collector.httpx.Client", return_value=mock_client):
        assert check_pdf_accessible_sync("https://example.com/blocked.pdf") is False

    resp_200 = MagicMock(status_code=200, headers={"content-type": "application/pdf"})
    mock_client.__enter__.return_value.head.return_value = resp_200
    with patch("src.collector.httpx.Client", return_value=mock_client):
        assert check_pdf_accessible_sync("https://arxiv.org/pdf/2611.17638") is True


def test_affiliation_names_group_expansion() -> None:
    from src.collector import _resolve_openalex_institution_ids

    mock_response = MagicMock()
    mock_response.text = (
        '{"intent_summary_en": "Physical AI papers by GAFAM", '
        '"keywords": ["physical AI", "robotics"], '
        '"constraint_keywords": [], '
        '"affiliation_constraint": "GAFAM", '
        '"affiliation_country_code": "", '
        '"affiliation_type": "company", '
        '"affiliation_names": ["Google", "Apple", "Meta", "Amazon", "Microsoft"], '
        '"categories": ["cs.AI", "cs.RO"]}'
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = mock_response

    with patch("src.query_builder.genai.Client", return_value=mock_client):
        plan = build_query_plan("GAFAMの、フィジカルAIに関連する論文", ("cs.AI",), "dummy-key")

    assert plan.affiliation_names == ("Google", "Apple", "Meta", "Amazon", "Microsoft")

    mock_inst_query = MagicMock()
    mock_inst_query.filter.return_value = mock_inst_query
    mock_inst_query.sort.return_value.get.return_value = [{"id": "https://openalex.org/I123"}]
    with patch("src.collector.pyalex.Institutions") as inst_cls:
        inst_cls.return_value.search.return_value = mock_inst_query
        ids = _resolve_openalex_institution_ids(("Google",), "company")
        assert ids == ("I123",)

    from src.collector import collect_openalex_papers

    with patch("src.collector.pyalex.Works", side_effect=RuntimeError("503 Service Unavailable")):
        assert collect_openalex_papers(plan) == ()
