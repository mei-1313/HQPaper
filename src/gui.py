"""Desktop GUI application for HQPaper (White, Red, and Black theme)."""

from __future__ import annotations

import asyncio
import os
import queue
import re
import shutil
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

import httpx
import yaml

from src.config import load_config, load_secrets
from src.main import run_pipeline
from src.models import AppConfig, EvaluatedPaper

# Color palette: White base, Black text/frames, Red primary accents
COLOR_BG = "#FFFFFF"
COLOR_SURFACE = "#F8F8F8"
COLOR_BLACK = "#111111"
COLOR_MUTED = "#555555"
COLOR_BORDER = "#DCDCDC"
COLOR_RED = "#D92027"
COLOR_RED_HOVER = "#B71C1C"
COLOR_WHITE = "#FFFFFF"

DEFAULT_MAX_RESULTS = 3
USD_TO_JPY = 150.0
FLASH_LITE_INPUT_PRICE_PER_M = 0.30
FLASH_LITE_OUTPUT_PRICE_PER_M = 2.50


def compute_candidate_fetch_count(target_count: int) -> int:
    """Pure function determining how many arXiv candidates to fetch for top-K selection."""
    return min(max(target_count, 1) * 2, 20)


def estimate_run_cost_and_time(
    target_count: int,
    config: AppConfig,
    fast_mode: bool = True,
) -> str:
    """Pure function estimating execution time and Gemini API cost for top-K search."""
    k = max(1, min(target_count, 10))
    n = compute_candidate_fetch_count(k)
    interval = max(config.request_interval_seconds, 1.5)
    mode = config.evaluation.review_mode
    review_count = (
        0 if mode == "abstract_only" else min(n, max(config.evaluation.max_pdf_reviews, 0))
    )

    # Time estimate in seconds (Stage 0-1 + Stage 2 [unless fast_mode] + 2-parallel Stage 3)
    stage2_min = 0 if fast_mode else n * (interval + 1.0)
    stage2_max = 0 if fast_mode else n * (interval + 2.5)
    eval_batches = (n + 1) // 2
    min_sec = int(4 + stage2_min + eval_batches * (interval + 1.0))
    max_sec = int(8 + stage2_max + eval_batches * (interval + 2.5))
    if mode == "introduction_only":
        min_sec += int(review_count * (interval * 2 + 3))
        max_sec += int(review_count * (interval * 2 + 6))
    elif mode == "full_pdf":
        min_sec += int(review_count * (interval * 2 + 6))
        max_sec += int(review_count * (interval * 2 + 12))

    def _fmt_sec(sec: int) -> str:
        if sec < 60:
            return f"{sec}秒"
        mins, rem = divmod(sec, 60)
        return f"{mins}分{rem}秒" if rem else f"{mins}分"

    # Token & cost estimate (Gemini 3.5 Flash-Lite Paid Tier)
    in_min = 150 + n * 350
    in_max = 200 + n * 500
    out_min = 80 + n * 40
    out_max = 120 + n * 80

    if mode == "introduction_only":
        in_min += review_count * 1500
        in_max += review_count * 2500
        out_min += review_count * 900
        out_max += review_count * 1500
    elif mode == "full_pdf":
        in_min += review_count * 6000
        in_max += review_count * 15000
        out_min += review_count * 1200
        out_max += review_count * 2000

    usd_min = (
        in_min * FLASH_LITE_INPUT_PRICE_PER_M + out_min * FLASH_LITE_OUTPUT_PRICE_PER_M
    ) / 1_000_000
    usd_max = (
        in_max * FLASH_LITE_INPUT_PRICE_PER_M + out_max * FLASH_LITE_OUTPUT_PRICE_PER_M
    ) / 1_000_000
    jpy_min = max(1, round(usd_min * USD_TO_JPY))
    jpy_max = max(1, round(usd_max * USD_TO_JPY))

    mode_label = "高速" if fast_mode else "通常"
    return (
        f"目安（上位{k}件表示 / 候補{n}件 / {mode_label}）: 所要時間 約{_fmt_sec(min_sec)}〜{_fmt_sec(max_sec)}  |  "
        f"Gemini API料金 約${usd_min:.3f}〜${usd_max:.3f}（約{jpy_min}〜{jpy_max}円 / Paid Tier換算・Free Tierは無料）"
    )


def sanitize_filename(title: str, arxiv_id: str) -> str:
    """Pure function generating a safe PDF filename from arXiv ID and paper title."""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")
    short_title = cleaned[:60] if cleaned else "paper"
    return f"{arxiv_id}_{short_title}.pdf"


def merge_env_lines(existing_text: str, updates: dict[str, str]) -> str:
    """Pure function updating .env key=value lines while preserving comments and other keys."""
    remaining = dict(updates)
    output_lines: list[str] = []

    for line in existing_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            output_lines.append(line)
            continue
        key, _, _ = stripped.partition("=")
        key = key.strip()
        if key in remaining:
            output_lines.append(f"{key}={remaining.pop(key)}")
        else:
            output_lines.append(line)

    for key, val in remaining.items():
        output_lines.append(f"{key}={val}")

    return "\n".join(output_lines).rstrip() + "\n"


def save_env_secrets(env_path: Path, updates: dict[str, str]) -> None:
    """Write API keys to .env and synchronize current process environment."""
    existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    new_content = merge_env_lines(existing, updates)
    env_path.write_text(new_content, encoding="utf-8")
    for key, val in updates.items():
        if val:
            os.environ[key] = val
        else:
            os.environ.pop(key, None)


def save_export_dir_to_config(config_path: Path, export_dir: str) -> None:
    """Persist the selected PDF export directory into config.yaml."""
    raw: dict[str, object] = {}
    if config_path.exists():
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    paths_section = raw.get("paths")
    if not isinstance(paths_section, dict):
        paths_section = {}
        raw["paths"] = paths_section
    paths_section["export_dir"] = export_dir
    config_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def download_paper_pdf(
    item: EvaluatedPaper,
    dest_dir: Path,
    cache_dir: Path,
) -> Path:
    """Save a single paper's PDF to dest_dir, reusing local cache when available."""
    paper = item.filtered_paper.paper
    if not paper.pdf_url:
        raise ValueError(f"{paper.arxiv_id} の PDF URL が見つかりません。")

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / sanitize_filename(paper.title, paper.arxiv_id)
    cached_path = cache_dir / f"{paper.arxiv_id}.pdf"

    if cached_path.exists():
        shutil.copy2(cached_path, dest_path)
        return dest_path

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        resp = client.get(paper.pdf_url)
        resp.raise_for_status()
        dest_path.write_bytes(resp.content)
    return dest_path


class HQPaperApp:
    """Tkinter desktop GUI for searching, evaluating, and downloading arXiv PDFs."""

    def __init__(
        self,
        root: tk.Tk,
        config_path: str = "config.yaml",
        env_path: str = ".env",
    ) -> None:
        self.root = root
        self.config_path = config_path
        self.env_path = env_path
        self.config: AppConfig = load_config(config_path)

        self._result_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._evaluated_papers: tuple[EvaluatedPaper, ...] = ()
        self._export_dir: str = self.config.paths.export_dir
        self._is_running = False
        self._link_counter = 0

        self._configure_window()
        self._build_ui()
        self.root.after(150, self._poll_queue)

    def _configure_window(self) -> None:
        self.root.title("HQPaper - Gemini arXiv Curator")
        self.root.geometry("960x760")
        self.root.minsize(780, 600)
        self.root.configure(bg=COLOR_BG)

    def _build_ui(self) -> None:
        # Header
        header = tk.Frame(self.root, bg=COLOR_BG, padx=24, pady=16)
        header.pack(fill=tk.X)

        title_row = tk.Frame(header, bg=COLOR_BG)
        title_row.pack(fill=tk.X)
        tk.Label(
            title_row,
            text="HQPaper",
            font=("Sans", 20, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_BG,
        ).pack(side=tk.LEFT)
        tk.Label(
            title_row,
            text="  |  Gemini-Powered arXiv Curator",
            font=("Sans", 11),
            fg=COLOR_MUTED,
            bg=COLOR_BG,
        ).pack(side=tk.LEFT, pady=(6, 0))

        self.settings_button = tk.Button(
            title_row,
            text="APIキー設定",
            command=self.open_settings_window,
            font=("Sans", 10, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_WHITE,
            activebackground=COLOR_SURFACE,
            activeforeground=COLOR_BLACK,
            relief=tk.SOLID,
            bd=1,
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self.settings_button.pack(side=tk.RIGHT)

        self.export_dir_button = tk.Button(
            title_row,
            text="保存フォルダ設定",
            command=self.select_export_dir,
            font=("Sans", 10, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_WHITE,
            activebackground=COLOR_SURFACE,
            activeforeground=COLOR_BLACK,
            relief=tk.SOLID,
            bd=1,
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self.export_dir_button.pack(side=tk.RIGHT, padx=(0, 8))

        self.export_dir_var = tk.StringVar()
        self._refresh_export_dir_label()
        tk.Label(
            header,
            textvariable=self.export_dir_var,
            font=("Sans", 8),
            fg=COLOR_MUTED,
            bg=COLOR_BG,
            anchor=tk.E,
        ).pack(fill=tk.X, pady=(4, 0))

        # Red accent divider
        tk.Frame(self.root, bg=COLOR_RED, height=3).pack(fill=tk.X, padx=24)

        # Search controls card
        controls = tk.Frame(
            self.root,
            bg=COLOR_SURFACE,
            padx=20,
            pady=16,
            highlightbackground=COLOR_BORDER,
            highlightthickness=1,
        )
        controls.pack(fill=tk.X, padx=24, pady=(16, 12))

        tk.Label(
            controls,
            text="検索したい論文の内容（日本語の文章で入力 / 例: フィジカルAIに関する論文）",
            font=("Sans", 10, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_SURFACE,
        ).pack(anchor=tk.W, pady=(0, 6))

        self.query_var = tk.StringVar(value="")
        self.query_entry = tk.Entry(
            controls,
            textvariable=self.query_var,
            font=("Sans", 12),
            fg=COLOR_BLACK,
            bg=COLOR_WHITE,
            insertbackground=COLOR_RED,
            relief=tk.SOLID,
            bd=1,
        )
        self.query_entry.pack(fill=tk.X, ipady=7)
        self.query_entry.bind("<Return>", lambda _event: self.start_search())

        # Options & action buttons row
        action_row = tk.Frame(controls, bg=COLOR_SURFACE)
        action_row.pack(fill=tk.X, pady=(12, 0))

        tk.Label(
            action_row,
            text="検索数:",
            font=("Sans", 10, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_SURFACE,
        ).pack(side=tk.LEFT)

        self.max_results_var = tk.StringVar(value=str(DEFAULT_MAX_RESULTS))
        self.count_spinbox = tk.Spinbox(
            action_row,
            from_=1,
            to=10,
            width=5,
            textvariable=self.max_results_var,
            font=("Sans", 11),
            fg=COLOR_BLACK,
            bg=COLOR_WHITE,
            relief=tk.SOLID,
            bd=1,
        )
        self.count_spinbox.pack(side=tk.LEFT, padx=(6, 16))

        self.skip_saved_var = tk.BooleanVar(value=True)
        self.skip_saved_check = tk.Checkbutton(
            action_row,
            text="保存フォルダに存在する論文はスキップ",
            variable=self.skip_saved_var,
            font=("Sans", 10),
            fg=COLOR_BLACK,
            bg=COLOR_SURFACE,
            activebackground=COLOR_SURFACE,
            selectcolor=COLOR_WHITE,
        )
        self.skip_saved_check.pack(side=tk.LEFT)

        self.fast_mode_var = tk.BooleanVar(value=True)
        self.fast_mode_check = tk.Checkbutton(
            action_row,
            text="高速モード",
            variable=self.fast_mode_var,
            font=("Sans", 10),
            fg=COLOR_BLACK,
            bg=COLOR_SURFACE,
            activebackground=COLOR_SURFACE,
            selectcolor=COLOR_WHITE,
        )
        self.fast_mode_check.pack(side=tk.LEFT, padx=(10, 0))
        self.fast_mode_var.trace_add("write", lambda *_args: self._update_estimate_label())

        self.download_button = tk.Button(
            action_row,
            text="PDFを一括保存",
            command=self.download_all_pdfs,
            font=("Sans", 10, "bold"),
            fg=COLOR_WHITE,
            bg=COLOR_BLACK,
            activebackground="#333333",
            activeforeground=COLOR_WHITE,
            relief=tk.FLAT,
            padx=16,
            pady=7,
            cursor="hand2",
            state=tk.DISABLED,
        )
        self.download_button.pack(side=tk.RIGHT, padx=(8, 0))

        self.search_button = tk.Button(
            action_row,
            text="検索を実行",
            command=self.start_search,
            font=("Sans", 10, "bold"),
            fg=COLOR_WHITE,
            bg=COLOR_RED,
            activebackground=COLOR_RED_HOVER,
            activeforeground=COLOR_WHITE,
            relief=tk.FLAT,
            padx=20,
            pady=7,
            cursor="hand2",
        )
        self.search_button.pack(side=tk.RIGHT)

        self.estimate_var = tk.StringVar()
        self.estimate_label = tk.Label(
            controls,
            textvariable=self.estimate_var,
            font=("Sans", 8),
            fg=COLOR_MUTED,
            bg=COLOR_SURFACE,
            anchor=tk.W,
        )
        self.estimate_label.pack(fill=tk.X, pady=(8, 0))
        self.max_results_var.trace_add("write", lambda *_args: self._update_estimate_label())
        self._update_estimate_label()

        # Status bar & progress bar
        status_frame = tk.Frame(self.root, bg=COLOR_BG, padx=24)
        status_frame.pack(fill=tk.X, pady=(0, 6))

        self.status_var = tk.StringVar(value="待機中: 検索文を入力して「検索を実行」を押してください。")
        self.status_label = tk.Label(
            status_frame,
            textvariable=self.status_var,
            font=("Sans", 10),
            fg=COLOR_MUTED,
            bg=COLOR_BG,
            anchor=tk.W,
        )
        self.status_label.pack(fill=tk.X)

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Red.Horizontal.TProgressbar",
            troughcolor=COLOR_SURFACE,
            background=COLOR_RED,
            bordercolor=COLOR_BORDER,
            lightcolor=COLOR_RED,
            darkcolor=COLOR_RED,
        )
        self.progress_var = tk.IntVar(value=0)
        self.progress_bar = ttk.Progressbar(
            status_frame,
            variable=self.progress_var,
            maximum=100,
            mode="determinate",
            style="Red.Horizontal.TProgressbar",
        )
        self.progress_bar.pack(fill=tk.X, pady=(4, 0))

        # Results display area
        results_frame = tk.Frame(self.root, bg=COLOR_BG, padx=24, pady=4)
        results_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 20))

        tk.Label(
            results_frame,
            text="検索結果",
            font=("Sans", 11, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_BG,
        ).pack(anchor=tk.W, pady=(0, 6))

        self.result_text = scrolledtext.ScrolledText(
            results_frame,
            wrap=tk.WORD,
            font=("Sans", 10),
            fg=COLOR_BLACK,
            bg=COLOR_WHITE,
            relief=tk.SOLID,
            bd=1,
            padx=14,
            pady=12,
            state=tk.DISABLED,
        )
        self.result_text.pack(fill=tk.BOTH, expand=True)

        # Configure text tags
        self.result_text.tag_configure("title", font=("Sans", 12, "bold"), foreground=COLOR_BLACK)
        self.result_text.tag_configure("black_bold", font=("Sans", 10, "bold"), foreground=COLOR_BLACK)
        self.result_text.tag_configure("red_bold", font=("Sans", 10, "bold"), foreground=COLOR_RED)
        self.result_text.tag_configure("red", font=("Sans", 10), foreground=COLOR_RED)
        self.result_text.tag_configure("meta", font=("Sans", 9, "bold"), foreground=COLOR_MUTED)
        self.result_text.tag_configure("muted", font=("Sans", 9), foreground=COLOR_MUTED)
        self.result_text.tag_configure("body", font=("Sans", 10), foreground=COLOR_BLACK)
        self.result_text.tag_configure("border", font=("Sans", 9), foreground=COLOR_BORDER)

    def start_search(self) -> None:
        if self._is_running:
            return

        query_ja = self.query_var.get().strip()
        if not query_ja:
            messagebox.showwarning("入力エラー", "検索したい文章を入力してください。")
            return

        try:
            target_count = int(self.max_results_var.get())
            if target_count < 1 or target_count > 10:
                raise ValueError
        except ValueError:
            messagebox.showwarning("入力エラー", "検索数は 1〜10 の整数で指定してください。")
            return

        fetch_count = compute_candidate_fetch_count(target_count)
        self._is_running = True
        self.search_button.configure(state=tk.DISABLED, text="検索中...")
        self.download_button.configure(state=tk.DISABLED)
        self.progress_var.set(0)
        self.status_var.set(f"実行中 (0%): 候補{fetch_count}件の検索を開始しています...")
        self._set_plain_message("論文を収集・評価しています。完了までしばらくお待ちください...\n", "muted")

        config = load_config(self.config_path).model_copy(update={"max_results": fetch_count})
        self.config = config
        secrets = load_secrets(self.env_path)
        skip_dir = self._export_dir if (self.skip_saved_var.get() and self._export_dir) else None
        is_fast = self.fast_mode_var.get()

        def on_progress(pct: int, msg: str) -> None:
            self._result_queue.put(("progress", (pct, msg)))

        def worker() -> None:
            try:
                _, evaluated = asyncio.run(
                    run_pipeline(
                        query_ja=query_ja,
                        config=config,
                        secrets=secrets,
                        use_cache=False,
                        save_report=False,
                        progress_callback=on_progress,
                        top_k=target_count,
                        skip_existing_dir=skip_dir,
                        fast_mode=is_fast,
                    )
                )
                self._result_queue.put(("search_success", evaluated))
            except Exception as exc:
                self._result_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _update_estimate_label(self) -> None:
        raw = self.max_results_var.get().strip()
        try:
            count = int(raw)
        except ValueError:
            self.estimate_var.set("目安: 検索数に 1〜10 の整数を入力してください。")
            return
        if count < 1 or count > 10:
            self.estimate_var.set("目安: 検索数は 1〜10 の範囲で指定してください。")
            return
        self.estimate_var.set(
            estimate_run_cost_and_time(count, self.config, fast_mode=self.fast_mode_var.get())
        )

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self._result_queue.get_nowait()

                if kind == "progress":
                    pct, msg = payload  # type: ignore[misc]
                    self.progress_var.set(pct)
                    self.status_var.set(f"実行中 ({pct}%): {msg}")

                elif kind == "search_success":
                    self._is_running = False
                    self.progress_var.set(100)
                    self.search_button.configure(state=tk.NORMAL, text="検索を実行")
                    evaluated: tuple[EvaluatedPaper, ...] = payload  # type: ignore[assignment]
                    self._evaluated_papers = evaluated
                    if evaluated:
                        self.download_button.configure(state=tk.NORMAL)

                    rec_count = sum(1 for e in evaluated if e.evaluation.is_recommended)
                    self.status_var.set(
                        f"完了 (100%): {len(evaluated)}件を評価し、{rec_count}件を推奨しました。"
                    )
                    self._render_results(evaluated)

                elif kind == "pdf_batch_success":
                    saved_paths: list[Path] = payload  # type: ignore[assignment]
                    self.download_button.configure(state=tk.NORMAL, text="PDFを一括保存")
                    self.status_var.set(f"{len(saved_paths)}件の PDF を保存しました。")
                    messagebox.showinfo(
                        "保存完了",
                        f"{len(saved_paths)}件の論文 PDF を保存しました。",
                    )

                elif kind == "pdf_single_success":
                    saved_path: Path = payload  # type: ignore[assignment]
                    self.status_var.set(f"PDF を保存しました: {saved_path}")
                    messagebox.showinfo("保存完了", f"PDF を保存しました:\n{saved_path}")

                elif kind == "error":
                    self._is_running = False
                    self.search_button.configure(state=tk.NORMAL, text="検索を実行")
                    if self._evaluated_papers:
                        self.download_button.configure(state=tk.NORMAL, text="PDFを一括保存")
                    self.status_var.set(f"エラーが発生しました: {payload}")
                    self._set_plain_message(f"エラー: {payload}\n", "red_bold")
                    messagebox.showerror("実行エラー", str(payload))
        except queue.Empty:
            pass
        finally:
            self.root.after(150, self._poll_queue)

    def _set_plain_message(self, text: str, tag: str) -> None:
        self.result_text.configure(state=tk.NORMAL)
        self.result_text.delete("1.0", tk.END)
        self.result_text.insert(tk.END, text, tag)
        self.result_text.configure(state=tk.DISABLED)

    def _insert_clickable_link(self, label: str, url: str) -> None:
        self._link_counter += 1
        tag_name = f"link_{self._link_counter}"
        self.result_text.tag_configure(
            tag_name,
            font=("Sans", 9, "underline"),
            foreground=COLOR_RED,
        )
        self.result_text.tag_bind(
            tag_name,
            "<Button-1>",
            lambda _e, target=url: webbrowser.open(target),
        )
        self.result_text.tag_bind(
            tag_name,
            "<Enter>",
            lambda _e: self.result_text.configure(cursor="hand2"),
        )
        self.result_text.tag_bind(
            tag_name,
            "<Leave>",
            lambda _e: self.result_text.configure(cursor=""),
        )
        self.result_text.insert(tk.END, label, tag_name)

    def _render_results(self, evaluated_papers: tuple[EvaluatedPaper, ...]) -> None:
        self.result_text.configure(state=tk.NORMAL)
        self.result_text.delete("1.0", tk.END)
        self._link_counter = 0

        if not evaluated_papers:
            self.result_text.insert(tk.END, "条件に一致する論文が見つかりませんでした。\n", "muted")
            self.result_text.configure(state=tk.DISABLED)
            return

        sorted_papers = sorted(
            evaluated_papers,
            key=lambda e: (e.evaluation.is_recommended, e.evaluation.relevance_score),
            reverse=True,
        )

        for idx, item in enumerate(sorted_papers, start=1):
            paper = item.filtered_paper.paper
            ev = item.evaluation
            decision = item.filtered_paper.decision

            badge = "[推奨] " if ev.is_recommended else "[参考] "
            self.result_text.insert(
                tk.END, f"{idx}. {badge}", "red_bold" if ev.is_recommended else "black_bold"
            )
            self.result_text.insert(tk.END, f"{paper.title}\n", "title")
            self.result_text.insert(
                tk.END,
                f"   arXiv: {paper.arxiv_id}  |  公開日: {paper.published_at.strftime('%Y-%m-%d')}  |  "
                f"関連度: {ev.relevance_score}/10  新規性: {ev.novelty_score}/10  妥当性: {ev.rigor_score}/10\n",
                "meta",
            )
            self.result_text.insert(tk.END, "   リンク: ", "muted")
            self._insert_clickable_link("arXivページを開く", paper.entry_url)
            if paper.pdf_url:
                self.result_text.insert(tk.END, "  |  ", "muted")
                self._insert_clickable_link("ブラウザでPDFを開く", paper.pdf_url)
                self.result_text.insert(tk.END, "  |  ", "muted")
                save_btn = tk.Button(
                    self.result_text,
                    text="PDFを保存",
                    command=lambda target=item: self.download_single_pdf(target),
                    font=("Sans", 9, "bold"),
                    fg=COLOR_WHITE,
                    bg=COLOR_BLACK,
                    activebackground="#333333",
                    activeforeground=COLOR_WHITE,
                    relief=tk.FLAT,
                    padx=8,
                    pady=2,
                    cursor="hand2",
                )
                self.result_text.window_create(tk.END, window=save_btn)
            self.result_text.insert(tk.END, "\n", "muted")

            self.result_text.insert(
                tk.END, f"   通過理由: {', '.join(decision.reasons)}\n", "muted"
            )

            self.result_text.insert(tk.END, "\n" + "─" * 78 + "\n\n", "border")

        self.result_text.configure(state=tk.DISABLED)

    def _refresh_export_dir_label(self) -> None:
        if self._export_dir:
            self.export_dir_var.set(f"PDF保存先: {self._export_dir}")
        else:
            self.export_dir_var.set("PDF保存先: 未設定（保存時にフォルダを選択）")

    def select_export_dir(self) -> None:
        initial = self._export_dir if self._export_dir and Path(self._export_dir).exists() else None
        chosen = filedialog.askdirectory(
            title="論文 PDF の保存先フォルダを選択",
            initialdir=initial,
        )
        if not chosen:
            return
        self._export_dir = chosen
        save_export_dir_to_config(Path(self.config_path), chosen)
        self._refresh_export_dir_label()
        self.status_var.set(f"PDF保存先フォルダを設定しました: {chosen}")

    def _resolve_export_dir(self, dialog_title: str) -> Path | None:
        if self._export_dir:
            return Path(self._export_dir)
        chosen = filedialog.askdirectory(title=dialog_title)
        if not chosen:
            return None
        self._export_dir = chosen
        save_export_dir_to_config(Path(self.config_path), chosen)
        self._refresh_export_dir_label()
        return Path(chosen)

    def download_single_pdf(self, item: EvaluatedPaper) -> None:
        dest_dir = self._resolve_export_dir("論文 PDF の保存先フォルダを選択")
        if not dest_dir:
            return

        self.status_var.set(f"ダウンロード中: {item.filtered_paper.paper.arxiv_id}...")
        cache_dir = Path(self.config.paths.pdf_dir)

        def worker() -> None:
            try:
                saved = download_paper_pdf(item, dest_dir, cache_dir)
                self._result_queue.put(("pdf_single_success", saved))
            except Exception as exc:
                self._result_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def download_all_pdfs(self) -> None:
        if not self._evaluated_papers:
            messagebox.showinfo("情報", "保存できる検索結果がまだありません。")
            return

        dest_dir = self._resolve_export_dir("論文 PDF の一括保存先フォルダを選択")
        if not dest_dir:
            return

        self.download_button.configure(state=tk.DISABLED, text="保存中...")
        self.status_var.set("一括ダウンロード中: 論文 PDF を保存しています...")
        papers = self._evaluated_papers
        cache_dir = Path(self.config.paths.pdf_dir)
        interval = max(self.config.request_interval_seconds, 1.5)

        def worker() -> None:
            try:
                saved_paths: list[Path] = []
                for idx, item in enumerate(papers):
                    if not item.filtered_paper.paper.pdf_url:
                        continue
                    if idx > 0 and not (cache_dir / f"{item.filtered_paper.paper.arxiv_id}.pdf").exists():
                        time.sleep(interval)
                    saved_paths.append(download_paper_pdf(item, dest_dir, cache_dir))
                self._result_queue.put(("pdf_batch_success", saved_paths))
            except Exception as exc:
                self._result_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def open_settings_window(self) -> tk.Toplevel:
        """Open a modal dialog window to configure API keys and save them to .env."""
        secrets = load_secrets(self.env_path)
        win = tk.Toplevel(self.root)
        win.title("APIキー設定 - HQPaper")
        win.geometry("520x340")
        win.resizable(False, False)
        win.configure(bg=COLOR_BG)
        win.transient(self.root)
        win.grab_set()

        header = tk.Frame(win, bg=COLOR_BG, padx=20, pady=14)
        header.pack(fill=tk.X)
        tk.Label(
            header,
            text="APIキー設定 (.env)",
            font=("Sans", 14, "bold"),
            fg=COLOR_BLACK,
            bg=COLOR_BG,
        ).pack(anchor=tk.W)
        tk.Frame(win, bg=COLOR_RED, height=2).pack(fill=tk.X, padx=20)

        form = tk.Frame(win, bg=COLOR_BG, padx=20, pady=14)
        form.pack(fill=tk.BOTH, expand=True)

        gemini_var = tk.StringVar(value=secrets.gemini_api_key or "")
        s2_var = tk.StringVar(value=secrets.s2_api_key or "")
        openalex_var = tk.StringVar(value=secrets.openalex_email or "")
        show_keys_var = tk.BooleanVar(value=False)

        entries: list[tk.Entry] = []
        fields = [
            ("GEMINI_API_KEY (必須)", gemini_var, True),
            ("S2_API_KEY (任意: Semantic Scholar)", s2_var, True),
            ("OPENALEX_EMAIL (任意: OpenAlex)", openalex_var, False),
        ]
        for label_text, var, is_secret in fields:
            tk.Label(
                form,
                text=label_text,
                font=("Sans", 9, "bold"),
                fg=COLOR_BLACK,
                bg=COLOR_BG,
            ).pack(anchor=tk.W, pady=(6, 2))
            entry = tk.Entry(
                form,
                textvariable=var,
                font=("Sans", 10),
                fg=COLOR_BLACK,
                bg=COLOR_WHITE,
                insertbackground=COLOR_RED,
                relief=tk.SOLID,
                bd=1,
                show="*" if is_secret else "",
            )
            entry.pack(fill=tk.X, ipady=4)
            if is_secret:
                entries.append(entry)

        def toggle_mask() -> None:
            mask = "" if show_keys_var.get() else "*"
            for ent in entries:
                ent.configure(show=mask)

        tk.Checkbutton(
            form,
            text="APIキーを表示する",
            variable=show_keys_var,
            command=toggle_mask,
            font=("Sans", 9),
            fg=COLOR_MUTED,
            bg=COLOR_BG,
            activebackground=COLOR_BG,
            selectcolor=COLOR_WHITE,
        ).pack(anchor=tk.W, pady=(8, 0))

        btn_row = tk.Frame(win, bg=COLOR_BG, padx=20, pady=14)
        btn_row.pack(fill=tk.X)

        def on_save() -> None:
            updates = {
                "GEMINI_API_KEY": gemini_var.get().strip(),
                "S2_API_KEY": s2_var.get().strip(),
                "OPENALEX_EMAIL": openalex_var.get().strip(),
            }
            save_env_secrets(Path(self.env_path), updates)
            self.status_var.set("APIキーを .env に保存しました。")
            win.destroy()

        tk.Button(
            btn_row,
            text="キャンセル",
            command=win.destroy,
            font=("Sans", 10),
            fg=COLOR_BLACK,
            bg=COLOR_SURFACE,
            activebackground=COLOR_BORDER,
            relief=tk.SOLID,
            bd=1,
            padx=14,
            pady=5,
            cursor="hand2",
        ).pack(side=tk.RIGHT, padx=(8, 0))

        tk.Button(
            btn_row,
            text="保存",
            command=on_save,
            font=("Sans", 10, "bold"),
            fg=COLOR_WHITE,
            bg=COLOR_RED,
            activebackground=COLOR_RED_HOVER,
            activeforeground=COLOR_WHITE,
            relief=tk.FLAT,
            padx=18,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        return win


def main() -> int:
    root = tk.Tk()
    HQPaperApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
