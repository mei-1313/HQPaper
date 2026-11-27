"""Rich Desktop GUI application for HQPaper using CustomTkinter (White, Red, and Black theme)."""

from __future__ import annotations

import asyncio
import os
import platform
import queue
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
import httpx
import yaml

from src.collector import collect_existing_arxiv_ids_in_dir
from src.config import load_config, load_secrets
from src.errors import format_friendly_error
from src.main import SearchCancelledError, run_pipeline
from src.models import AppConfig, EvaluatedPaper
from src.storage import init_db, load_recent_queries, save_search_history

# Color palette: White base, Black text/frames, Red primary accents
COLOR_BG = "#FFFFFF"
COLOR_SURFACE = "#F7F7F9"
COLOR_CARD = "#FFFFFF"
COLOR_BLACK = "#111111"
COLOR_MUTED = "#555555"
COLOR_BORDER = "#DCDCDC"
COLOR_RED = "#D92027"
COLOR_RED_HOVER = "#B71C1C"
COLOR_WHITE = "#FFFFFF"

DEFAULT_MAX_RESULTS = 3
HISTORY_PLACEHOLDER = "履歴から選択..."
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
    jpy_str = f"約{jpy_min}円" if jpy_min == jpy_max else f"約{jpy_min}〜{jpy_max}円"

    return f"約{_fmt_sec(min_sec)}〜{_fmt_sec(max_sec)}  |  約${usd_min:.3f}〜${usd_max:.3f}（{jpy_str}）"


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


def open_folder_in_explorer(folder: Path) -> None:
    """Open the given folder in the OS file explorer."""
    folder.mkdir(parents=True, exist_ok=True)
    system = platform.system()
    if system == "Windows":
        os.startfile(str(folder))  # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.Popen(["open", str(folder)])
    else:
        subprocess.Popen(["xdg-open", str(folder)])


def ask_directory_with_create(title: str, initialdir: str | None = None) -> str:
    """Open a directory picker that supports creating new folders (zenity on Linux)."""
    if platform.system() == "Linux" and shutil.which("zenity"):
        cmd = ["zenity", "--file-selection", "--directory", f"--title={title}"]
        if initialdir and Path(initialdir).exists():
            cmd.append(f"--filename={initialdir.rstrip('/')}/")
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return res.stdout.strip() if res.returncode == 0 else ""
    return filedialog.askdirectory(title=title, initialdir=initialdir)


def find_existing_pdf_in_dir(dest_dir: Path, arxiv_id: str) -> Path | None:
    """Return the path to an existing PDF matching arxiv_id in dest_dir, if present."""
    if not dest_dir.exists() or not dest_dir.is_dir():
        return None
    for pdf_file in dest_dir.glob(f"{arxiv_id}*.pdf"):
        if arxiv_id in collect_existing_arxiv_ids_in_dir(dest_dir):
            return pdf_file
    return None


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

    candidate_urls = tuple(
        dict.fromkeys(
            url
            for url in (
                paper.pdf_url,
                f"https://arxiv.org/pdf/{paper.arxiv_id}",
                f"https://arxiv.org/pdf/{paper.arxiv_id}.pdf",
            )
            if url
        )
    )
    last_exc: Exception | None = None
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        for url in candidate_urls:
            try:
                resp = client.get(url)
                resp.raise_for_status()
                dest_path.write_bytes(resp.content)
                return dest_path
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                if exc.response.status_code != 404:
                    raise
    if last_exc is not None:
        raise last_exc
    return dest_path


def download_paper_pdf_with_status(
    item: EvaluatedPaper,
    dest_dir: Path,
    cache_dir: Path,
) -> tuple[Path, bool]:
    """Save PDF unless an existing PDF for the same arXiv ID is already in dest_dir."""
    existing = find_existing_pdf_in_dir(dest_dir, item.filtered_paper.paper.arxiv_id)
    if existing is not None:
        return existing, True
    return download_paper_pdf(item, dest_dir, cache_dir), False


class _SafeScrollableFrame(ctk.CTkScrollableFrame):
    """CTkScrollableFrame guarding against Tk string widget events on Linux."""

    def _check_if_valid_scroll(self, widget: object) -> bool:
        if isinstance(widget, str) or not hasattr(widget, "master"):
            return False
        return super()._check_if_valid_scroll(widget)


class HQPaperApp:
    """Rich CustomTkinter desktop GUI for searching, evaluating, and downloading arXiv PDFs."""

    def __init__(
        self,
        root: ctk.CTk,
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
        self._cancel_event: threading.Event | None = None
        self._onboarding_window: ctk.CTkToplevel | None = None
        self._card_widgets: list[ctk.CTkFrame] = []

        self._configure_window()
        self._build_ui()
        self.root.after(150, self._poll_queue)
        self.root.after(200, self._maybe_show_onboarding)

    @staticmethod
    def _font(size: int, bold: bool = False) -> ctk.CTkFont:
        return ctk.CTkFont(size=size, weight="bold" if bold else "normal")

    def _configure_window(self) -> None:
        ctk.set_appearance_mode("light")
        self.root.title("HQPaper - Gemini arXiv Curator")
        self.root.geometry("1100x860")
        self.root.minsize(920, 720)
        self.root.configure(fg_color=COLOR_BG)

    def _build_ui(self) -> None:
        # Header
        header = ctk.CTkFrame(self.root, fg_color=COLOR_BG, corner_radius=0)
        header.pack(fill=tk.X, padx=24, pady=(16, 10))

        title_row = ctk.CTkFrame(header, fg_color=COLOR_BG, corner_radius=0)
        title_row.pack(fill=tk.X)

        ctk.CTkLabel(
            title_row,
            text="HQPaper",
            font=self._font(32, bold=True),
            text_color=COLOR_BLACK,
        ).pack(side=tk.LEFT)
        ctk.CTkLabel(
            title_row,
            text="  |  Gemini-Powered arXiv Curator",
            font=self._font(16),
            text_color=COLOR_MUTED,
        ).pack(side=tk.LEFT, pady=(10, 0))

        self.settings_button = ctk.CTkButton(
            title_row,
            text="APIキー設定",
            command=self.open_settings_window,
            font=self._font(15, bold=True),
            fg_color=COLOR_WHITE,
            hover_color=COLOR_SURFACE,
            text_color=COLOR_BLACK,
            border_width=1,
            border_color=COLOR_BLACK,
            corner_radius=8,
            height=40,
            width=140,
        )
        self.settings_button.pack(side=tk.RIGHT)

        self.export_dir_button = ctk.CTkButton(
            title_row,
            text="保存フォルダ設定",
            command=self.select_export_dir,
            font=self._font(15, bold=True),
            fg_color=COLOR_WHITE,
            hover_color=COLOR_SURFACE,
            text_color=COLOR_BLACK,
            border_width=1,
            border_color=COLOR_BLACK,
            corner_radius=8,
            height=40,
            width=165,
        )
        self.export_dir_button.pack(side=tk.RIGHT, padx=(0, 8))

        self.open_dir_button = ctk.CTkButton(
            title_row,
            text="保存フォルダを開く",
            command=self.open_export_dir,
            font=self._font(15, bold=True),
            fg_color=COLOR_WHITE,
            hover_color=COLOR_SURFACE,
            text_color=COLOR_RED,
            border_width=1,
            border_color=COLOR_RED,
            corner_radius=8,
            height=40,
            width=180,
        )
        self.open_dir_button.pack(side=tk.RIGHT, padx=(0, 8))

        self.export_dir_var = tk.StringVar()
        self._refresh_export_dir_label()
        ctk.CTkLabel(
            header,
            textvariable=self.export_dir_var,
            font=self._font(13),
            text_color=COLOR_MUTED,
            anchor="e",
        ).pack(fill=tk.X, pady=(6, 0))

        # Red accent divider
        ctk.CTkFrame(self.root, fg_color=COLOR_RED, height=3, corner_radius=0).pack(
            fill=tk.X, padx=24
        )

        # Search controls box (sharp corners)
        controls = ctk.CTkFrame(
            self.root,
            fg_color=COLOR_SURFACE,
            border_width=1,
            border_color=COLOR_BORDER,
            corner_radius=0,
        )
        controls.pack(fill=tk.X, padx=24, pady=(14, 10))

        ctk.CTkLabel(
            controls,
            text="検索したい論文の内容（日本語の文章で入力 / 例: フィジカルAIに関する論文）",
            font=self._font(16, bold=True),
            text_color=COLOR_BLACK,
            anchor="w",
        ).pack(fill=tk.X, padx=18, pady=(14, 6))

        self.query_var = tk.StringVar(value="")
        self.query_entry = ctk.CTkEntry(
            controls,
            textvariable=self.query_var,
            placeholder_text="例: フィジカルAIに関する論文 / 日本株式市場におけるテクニカル分析",
            font=self._font(18),
            fg_color=COLOR_WHITE,
            text_color=COLOR_BLACK,
            border_color=COLOR_BLACK,
            border_width=1,
            corner_radius=0,
            height=48,
        )
        self.query_entry.pack(fill=tk.X, padx=18)
        self.query_entry.bind("<Return>", lambda _event: self.start_search())

        # Search history row
        history_row = ctk.CTkFrame(controls, fg_color=COLOR_SURFACE, corner_radius=0)
        history_row.pack(fill=tk.X, padx=18, pady=(8, 0))

        ctk.CTkLabel(
            history_row,
            text="検索履歴:",
            font=self._font(14, bold=True),
            text_color=COLOR_MUTED,
        ).pack(side=tk.LEFT)

        self.history_var = tk.StringVar(value=HISTORY_PLACEHOLDER)
        history_border = ctk.CTkFrame(
            history_row,
            fg_color=COLOR_BLACK,
            corner_radius=0,
        )
        history_border.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))
        self.history_menu = ctk.CTkOptionMenu(
            history_border,
            values=[HISTORY_PLACEHOLDER],
            variable=self.history_var,
            command=self._on_history_selected,
            font=self._font(14),
            fg_color=COLOR_WHITE,
            button_color="#E5E5E5",
            button_hover_color="#D0D0D0",
            text_color=COLOR_BLACK,
            dropdown_fg_color=COLOR_WHITE,
            dropdown_text_color=COLOR_BLACK,
            dropdown_hover_color=COLOR_SURFACE,
            dropdown_font=self._font(14),
            height=34,
            corner_radius=0,
            dynamic_resizing=False,
        )
        self.history_menu.pack(fill=tk.X, padx=1, pady=1)
        self._refresh_history_menu()

        # Options & action buttons row
        action_row = ctk.CTkFrame(controls, fg_color=COLOR_SURFACE, corner_radius=0)
        action_row.pack(fill=tk.X, padx=18, pady=(12, 6))

        ctk.CTkLabel(
            action_row,
            text="検索数:",
            font=self._font(16, bold=True),
            text_color=COLOR_BLACK,
        ).pack(side=tk.LEFT)

        self.max_results_var = tk.StringVar(value=str(DEFAULT_MAX_RESULTS))
        count_border = ctk.CTkFrame(
            action_row,
            fg_color=COLOR_BLACK,
            corner_radius=0,
        )
        count_border.pack(side=tk.LEFT, padx=(8, 16))
        self.count_menu = ctk.CTkOptionMenu(
            count_border,
            values=[str(i) for i in range(1, 11)],
            variable=self.max_results_var,
            font=self._font(16, bold=True),
            fg_color=COLOR_WHITE,
            button_color="#E5E5E5",
            button_hover_color="#D0D0D0",
            text_color=COLOR_BLACK,
            dropdown_fg_color=COLOR_WHITE,
            dropdown_text_color=COLOR_BLACK,
            dropdown_hover_color=COLOR_SURFACE,
            dropdown_font=self._font(15),
            width=82,
            height=38,
            corner_radius=0,
        )
        self.count_menu.pack(padx=1, pady=1)

        self.skip_saved_var = tk.BooleanVar(value=True)
        self.skip_saved_check = ctk.CTkCheckBox(
            action_row,
            text="保存フォルダに存在する論文はスキップ",
            variable=self.skip_saved_var,
            font=self._font(15),
            text_color=COLOR_BLACK,
            fg_color=COLOR_RED,
            hover_color=COLOR_RED_HOVER,
            border_color=COLOR_BLACK,
            checkmark_color=COLOR_WHITE,
            corner_radius=0,
        )
        self.skip_saved_check.pack(side=tk.LEFT)

        self.download_button = ctk.CTkButton(
            action_row,
            text="PDFを一括保存",
            command=self.download_all_pdfs,
            font=self._font(15, bold=True),
            fg_color=COLOR_BLACK,
            hover_color="#333333",
            text_color=COLOR_WHITE,
            corner_radius=8,
            height=42,
            width=165,
            state=tk.DISABLED,
        )
        self.download_button.pack(side=tk.RIGHT, padx=(8, 0))

        self.search_button = ctk.CTkButton(
            action_row,
            text="検索を実行",
            command=self.start_search,
            font=self._font(15, bold=True),
            fg_color=COLOR_RED,
            hover_color=COLOR_RED_HOVER,
            text_color=COLOR_WHITE,
            corner_radius=8,
            height=42,
            width=145,
        )
        self.search_button.pack(side=tk.RIGHT)

        self.cancel_button = ctk.CTkButton(
            action_row,
            text="検索を中止",
            command=self.cancel_search,
            font=self._font(15, bold=True),
            fg_color=COLOR_WHITE,
            hover_color=COLOR_SURFACE,
            text_color=COLOR_RED,
            border_width=1,
            border_color=COLOR_RED,
            corner_radius=8,
            height=42,
            width=125,
            state=tk.DISABLED,
        )
        self.cancel_button.pack(side=tk.RIGHT, padx=(0, 8))

        self.estimate_var = tk.StringVar()
        self.estimate_label = ctk.CTkLabel(
            controls,
            textvariable=self.estimate_var,
            font=self._font(13),
            text_color=COLOR_MUTED,
            anchor="w",
        )
        self.estimate_label.pack(fill=tk.X, padx=18, pady=(2, 12))
        self.max_results_var.trace_add("write", lambda *_args: self._update_estimate_label())
        self._update_estimate_label()

        # Status bar & progress bar
        status_frame = ctk.CTkFrame(self.root, fg_color=COLOR_BG, corner_radius=0)
        status_frame.pack(fill=tk.X, padx=24, pady=(0, 8))

        self.status_var = tk.StringVar(value="待機中: 検索文を入力して「検索を実行」を押してください。")
        ctk.CTkLabel(
            status_frame,
            textvariable=self.status_var,
            font=self._font(15),
            text_color=COLOR_MUTED,
            anchor="w",
        ).pack(fill=tk.X)

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ctk.CTkProgressBar(
            status_frame,
            variable=self.progress_var,
            height=10,
            corner_radius=0,
            fg_color=COLOR_SURFACE,
            progress_color=COLOR_RED,
        )
        self.progress_bar.pack(fill=tk.X, pady=(6, 0))

        # Results display area (Scrollable Cards)
        results_header = ctk.CTkFrame(self.root, fg_color=COLOR_BG, corner_radius=0)
        results_header.pack(fill=tk.X, padx=24, pady=(2, 4))
        ctk.CTkLabel(
            results_header,
            text="検索結果",
            font=self._font(17, bold=True),
            text_color=COLOR_BLACK,
            anchor="w",
        ).pack(side=tk.LEFT)

        self.results_scroll = _SafeScrollableFrame(
            self.root,
            fg_color=COLOR_SURFACE,
            border_width=1,
            border_color=COLOR_BORDER,
            corner_radius=0,
        )
        self.results_scroll.pack(fill=tk.BOTH, expand=True, padx=24, pady=(0, 20))
        self._show_placeholder_message("検索を実行すると、ここに論文カードが表示されます。")

    def _clear_cards(self) -> None:
        for widget in self._card_widgets:
            widget.destroy()
        self._card_widgets.clear()

    def _show_placeholder_message(self, message: str, text_color: str = COLOR_MUTED) -> None:
        self._clear_cards()
        card = ctk.CTkFrame(
            self.results_scroll,
            fg_color=COLOR_CARD,
            border_width=1,
            border_color=COLOR_BORDER,
            corner_radius=0,
        )
        card.pack(fill=tk.X, padx=8, pady=8)
        ctk.CTkLabel(
            card,
            text=message,
            font=self._font(15),
            text_color=text_color,
            anchor="w",
            justify="left",
        ).pack(fill=tk.X, padx=16, pady=16)
        self._card_widgets.append(card)

    def _refresh_export_dir_label(self) -> None:
        if self._export_dir:
            self.export_dir_var.set(f"PDF保存先: {self._export_dir}")
        else:
            self.export_dir_var.set("PDF保存先: 未設定（保存時にフォルダを選択）")

    def select_export_dir(self) -> None:
        initial = self._export_dir if self._export_dir and Path(self._export_dir).exists() else None
        chosen = ask_directory_with_create(
            title="論文 PDF の保存先フォルダを選択",
            initialdir=initial,
        )
        if not chosen:
            return
        self._export_dir = chosen
        save_export_dir_to_config(Path(self.config_path), chosen)
        self._refresh_export_dir_label()
        self.status_var.set(f"PDF保存先フォルダを設定しました: {chosen}")

    def open_export_dir(self) -> None:
        if not self._export_dir:
            messagebox.showinfo(
                "保存フォルダ未設定",
                "先に「保存フォルダ設定」からフォルダを選択してください。",
            )
            return
        open_folder_in_explorer(Path(self._export_dir))

    def _resolve_export_dir(self, dialog_title: str) -> Path | None:
        if self._export_dir:
            return Path(self._export_dir)
        chosen = ask_directory_with_create(title=dialog_title)
        if not chosen:
            return None
        self._export_dir = chosen
        save_export_dir_to_config(Path(self.config_path), chosen)
        self._refresh_export_dir_label()
        return Path(chosen)

    def _update_estimate_label(self) -> None:
        raw = self.max_results_var.get().strip()
        try:
            count = int(raw)
        except ValueError:
            self.estimate_var.set("検索数に 1〜10 の整数を指定してください。")
            return
        if count < 1 or count > 10:
            self.estimate_var.set("検索数は 1〜10 の範囲で指定してください。")
            return
        self.estimate_var.set(estimate_run_cost_and_time(count, self.config, fast_mode=True))

    def _refresh_history_menu(self) -> None:
        db_path = Path(self.config.paths.db_path)
        if db_path.exists():
            init_db(db_path)
            queries = load_recent_queries(db_path)
        else:
            queries = ()
        if queries:
            self.history_menu.configure(values=list(queries), state=tk.NORMAL)
        else:
            self.history_menu.configure(values=[HISTORY_PLACEHOLDER], state=tk.DISABLED)
        self.history_var.set(HISTORY_PLACEHOLDER)

    def _on_history_selected(self, selected_query: str) -> None:
        if not selected_query or selected_query == HISTORY_PLACEHOLDER:
            return
        self.query_var.set(selected_query)
        self.query_entry.focus_set()
        self.history_var.set(HISTORY_PLACEHOLDER)

    def _maybe_show_onboarding(self) -> ctk.CTkToplevel | None:
        secrets = load_secrets(self.env_path)
        if secrets.gemini_api_key:
            return None
        return self.open_onboarding_window()

    def open_onboarding_window(self) -> ctk.CTkToplevel:
        """Show a first-run welcome dialog guiding the user to configure GEMINI_API_KEY."""
        if self._onboarding_window is not None and self._onboarding_window.winfo_exists():
            self._onboarding_window.focus_set()
            return self._onboarding_window

        win = ctk.CTkToplevel(self.root)
        win.title("HQPaper へようこそ")
        win.geometry("560x340")
        win.resizable(False, False)
        win.configure(fg_color=COLOR_BG)
        win.transient(self.root)
        win.grab_set()
        self._onboarding_window = win

        header = ctk.CTkFrame(win, fg_color=COLOR_BG, corner_radius=0)
        header.pack(fill=tk.X, padx=22, pady=(18, 10))
        ctk.CTkLabel(
            header,
            text="HQPaper へようこそ",
            font=self._font(22, bold=True),
            text_color=COLOR_BLACK,
            anchor="w",
        ).pack(fill=tk.X)
        ctk.CTkFrame(win, fg_color=COLOR_RED, height=2, corner_radius=0).pack(
            fill=tk.X, padx=22
        )

        body = ctk.CTkFrame(
            win,
            fg_color=COLOR_SURFACE,
            border_width=1,
            border_color=COLOR_BORDER,
            corner_radius=0,
        )
        body.pack(fill=tk.BOTH, expand=True, padx=22, pady=14)

        guide_text = (
            "HQPaper は Gemini API を使って arXiv 論文の検索クエリ生成と\n"
            "定性評価を行うデスクトップアプリです。\n\n"
            "はじめに GEMINI_API_KEY が未設定のため、下のボタンから\n"
            "「APIキー設定」を開いてキーを登録してください。\n"
            "（右上の「APIキー設定」ボタンからいつでも変更できます）"
        )
        ctk.CTkLabel(
            body,
            text=guide_text,
            font=self._font(15),
            text_color=COLOR_BLACK,
            anchor="w",
            justify="left",
        ).pack(fill=tk.BOTH, expand=True, padx=16, pady=16)

        btn_row = ctk.CTkFrame(win, fg_color=COLOR_BG, corner_radius=0)
        btn_row.pack(fill=tk.X, padx=22, pady=(0, 18))

        def on_open_settings() -> None:
            win.destroy()
            self._onboarding_window = None
            self.open_settings_window()

        def on_close() -> None:
            win.destroy()
            self._onboarding_window = None

        ctk.CTkButton(
            btn_row,
            text="あとで設定する",
            command=on_close,
            font=self._font(15),
            fg_color=COLOR_WHITE,
            hover_color=COLOR_SURFACE,
            text_color=COLOR_BLACK,
            border_width=1,
            border_color=COLOR_BLACK,
            corner_radius=8,
            height=40,
            width=140,
        ).pack(side=tk.RIGHT, padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="APIキー設定を開く",
            command=on_open_settings,
            font=self._font(15, bold=True),
            fg_color=COLOR_RED,
            hover_color=COLOR_RED_HOVER,
            text_color=COLOR_WHITE,
            corner_radius=8,
            height=40,
            width=180,
        ).pack(side=tk.RIGHT)

        return win

    def cancel_search(self) -> None:
        if not self._is_running or self._cancel_event is None:
            return
        self._cancel_event.set()
        self.cancel_button.configure(state=tk.DISABLED)
        self.status_var.set("中止処理中: 現在のステージ完了後に停止します...")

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
        self._cancel_event = threading.Event()
        self.search_button.configure(state=tk.DISABLED, text="検索中...")
        self.cancel_button.configure(state=tk.NORMAL)
        self.download_button.configure(state=tk.DISABLED)
        self.progress_var.set(0.0)
        self.status_var.set(f"実行中 (0%): 候補{fetch_count}件の検索を開始しています...")
        self._show_placeholder_message("論文を収集・評価しています。完了までしばらくお待ちください...")

        config = load_config(self.config_path).model_copy(update={"max_results": fetch_count})
        self.config = config
        save_search_history(config.paths.db_path, query_ja)
        self._refresh_history_menu()
        secrets = load_secrets(self.env_path)
        skip_dir = self._export_dir if (self.skip_saved_var.get() and self._export_dir) else None
        cancel_event = self._cancel_event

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
                        fast_mode=True,
                        cancel_event=cancel_event,
                    )
                )
                self._result_queue.put(("search_success", evaluated))
            except SearchCancelledError as exc:
                self._result_queue.put(("search_cancelled", format_friendly_error(exc)))
            except Exception as exc:
                self._result_queue.put(("error", format_friendly_error(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self._result_queue.get_nowait()

                if kind == "progress":
                    pct, msg = payload  # type: ignore[misc]
                    self.progress_var.set(max(0.0, min(pct / 100.0, 1.0)))
                    self.status_var.set(f"実行中 ({pct}%): {msg}")

                elif kind == "search_success":
                    self._is_running = False
                    self._cancel_event = None
                    self.progress_var.set(1.0)
                    self.search_button.configure(state=tk.NORMAL, text="検索を実行")
                    self.cancel_button.configure(state=tk.DISABLED)
                    evaluated: tuple[EvaluatedPaper, ...] = payload  # type: ignore[assignment]
                    self._evaluated_papers = evaluated
                    if evaluated:
                        self.download_button.configure(state=tk.NORMAL)

                    rec_count = sum(1 for e in evaluated if e.evaluation.is_recommended)
                    self.status_var.set(
                        f"完了 (100%): {len(evaluated)}件を表示しました（うち推奨 {rec_count}件）。"
                    )
                    self._render_results(evaluated)

                elif kind == "search_cancelled":
                    self._is_running = False
                    self._cancel_event = None
                    self.progress_var.set(0.0)
                    self.search_button.configure(state=tk.NORMAL, text="検索を実行")
                    self.cancel_button.configure(state=tk.DISABLED)
                    if self._evaluated_papers:
                        self.download_button.configure(state=tk.NORMAL, text="PDFを一括保存")
                    cancel_msg = str(payload)
                    self.status_var.set(cancel_msg)
                    self._show_placeholder_message(cancel_msg, text_color=COLOR_MUTED)

                elif kind == "pdf_batch_success":
                    saved_paths, skipped_count, failed_ids = payload  # type: ignore[misc]
                    self.download_button.configure(state=tk.NORMAL, text="PDFを一括保存")
                    notes: list[str] = []
                    if skipped_count > 0:
                        notes.append(f"保存済みスキップ: {skipped_count}件")
                    if failed_ids:
                        notes.append(f"PDF取得不可: {', '.join(failed_ids)}")
                    suffix = f"（{' / '.join(notes)}）" if notes else ""
                    msg = f"{len(saved_paths)}件の PDF を保存しました{suffix}。"
                    self.status_var.set(msg)
                    messagebox.showinfo("保存完了", msg)

                elif kind == "pdf_single_success":
                    saved_path: Path = payload  # type: ignore[assignment]
                    self.status_var.set(f"PDF を保存しました: {saved_path}")
                    messagebox.showinfo("保存完了", f"PDF を保存しました:\n{saved_path}")

                elif kind == "pdf_single_skipped":
                    existing_path: Path = payload  # type: ignore[assignment]
                    self.status_var.set(f"スキップ: すでに保存済みです ({existing_path.name})")
                    messagebox.showinfo(
                        "保存済み",
                        f"この論文はすでに保存されています:\n{existing_path}",
                    )

                elif kind == "pdf_error":
                    self.download_button.configure(state=tk.NORMAL, text="PDFを一括保存")
                    self.status_var.set(str(payload))
                    messagebox.showerror("PDF保存エラー", str(payload))

                elif kind == "error":
                    self._is_running = False
                    self._cancel_event = None
                    self.search_button.configure(state=tk.NORMAL, text="検索を実行")
                    self.cancel_button.configure(state=tk.DISABLED)
                    if self._evaluated_papers:
                        self.download_button.configure(state=tk.NORMAL, text="PDFを一括保存")
                    self.status_var.set(str(payload))
                    self._show_placeholder_message(str(payload), text_color=COLOR_RED)
                    messagebox.showerror("実行エラー", str(payload))
        except queue.Empty:
            pass
        finally:
            self.root.after(150, self._poll_queue)

    def _render_results(self, evaluated_papers: tuple[EvaluatedPaper, ...]) -> None:
        self._clear_cards()
        if not evaluated_papers:
            self._show_placeholder_message("条件に一致する論文が見つかりませんでした。")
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

            card = ctk.CTkFrame(
                self.results_scroll,
                fg_color=COLOR_CARD,
                border_width=1,
                border_color=COLOR_RED if ev.is_recommended else COLOR_BORDER,
                corner_radius=0,
            )
            card.pack(fill=tk.X, padx=8, pady=6)
            self._card_widgets.append(card)

            # Top row: badge + title
            top_row = ctk.CTkFrame(card, fg_color=COLOR_CARD, corner_radius=0)
            top_row.pack(fill=tk.X, padx=14, pady=(12, 6))

            badge_text = "推奨" if ev.is_recommended else "参考"
            ctk.CTkLabel(
                top_row,
                text=f"{idx}. {badge_text}",
                font=self._font(15, bold=True),
                fg_color=COLOR_RED if ev.is_recommended else COLOR_BLACK,
                text_color=COLOR_WHITE,
                corner_radius=0,
                padx=10,
                pady=3,
            ).pack(side=tk.LEFT, anchor="n", padx=(0, 10))

            ctk.CTkLabel(
                top_row,
                text=paper.title,
                font=self._font(18, bold=True),
                text_color=COLOR_BLACK,
                anchor="w",
                justify="left",
                wraplength=820,
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)

            # Meta & scores row
            meta_text = (
                f"arXiv: {paper.arxiv_id}  |  公開日: {paper.published_at.strftime('%Y-%m-%d')}  |  "
                f"関連度 {ev.relevance_score}/10  ・  新規性 {ev.novelty_score}/10  ・  妥当性 {ev.rigor_score}/10"
            )
            ctk.CTkLabel(
                card,
                text=meta_text,
                font=self._font(15, bold=True),
                text_color=COLOR_MUTED,
                anchor="w",
            ).pack(fill=tk.X, padx=14, pady=(0, 4))

            if ev.affiliations_summary:
                ctk.CTkLabel(
                    card,
                    text=f"所属: {ev.affiliations_summary}",
                    font=self._font(14, bold=True),
                    text_color=COLOR_BLACK,
                    anchor="w",
                ).pack(fill=tk.X, padx=14, pady=(0, 4))

            ctk.CTkLabel(
                card,
                text=f"通過理由: {', '.join(decision.reasons)}",
                font=self._font(14),
                text_color=COLOR_MUTED,
                anchor="w",
            ).pack(fill=tk.X, padx=14, pady=(0, 10))

            # Action buttons row
            btn_row = ctk.CTkFrame(card, fg_color=COLOR_CARD, corner_radius=0)
            btn_row.pack(fill=tk.X, padx=14, pady=(0, 12))

            page_label = "arXivページを開く" if "arxiv.org" in paper.entry_url else "論文ページを開く"
            ctk.CTkButton(
                btn_row,
                text=page_label,
                command=lambda url=paper.entry_url: webbrowser.open(url),
                font=self._font(14, bold=True),
                fg_color=COLOR_WHITE,
                hover_color=COLOR_SURFACE,
                text_color=COLOR_BLACK,
                border_width=1,
                border_color=COLOR_BLACK,
                corner_radius=6,
                height=36,
                width=165,
            ).pack(side=tk.LEFT)

            if paper.pdf_url:
                ctk.CTkButton(
                    btn_row,
                    text="ブラウザでPDFを開く",
                    command=lambda url=paper.pdf_url: webbrowser.open(url),
                    font=self._font(14, bold=True),
                    fg_color=COLOR_WHITE,
                    hover_color=COLOR_SURFACE,
                    text_color=COLOR_RED,
                    border_width=1,
                    border_color=COLOR_RED,
                    corner_radius=6,
                    height=36,
                    width=185,
                ).pack(side=tk.LEFT, padx=(8, 0))

                ctk.CTkButton(
                    btn_row,
                    text="PDFを保存",
                    command=lambda target=item: self.download_single_pdf(target),
                    font=self._font(14, bold=True),
                    fg_color=COLOR_BLACK,
                    hover_color="#333333",
                    text_color=COLOR_WHITE,
                    corner_radius=6,
                    height=36,
                    width=130,
                ).pack(side=tk.RIGHT)

    def download_single_pdf(self, item: EvaluatedPaper) -> None:
        dest_dir = self._resolve_export_dir("論文 PDF の保存先フォルダを選択")
        if not dest_dir:
            return

        self.status_var.set(f"ダウンロード中: {item.filtered_paper.paper.arxiv_id}...")
        cache_dir = Path(self.config.paths.pdf_dir)

        def worker() -> None:
            try:
                saved, skipped = download_paper_pdf_with_status(item, dest_dir, cache_dir)
                if skipped:
                    self._result_queue.put(("pdf_single_skipped", saved))
                else:
                    self._result_queue.put(("pdf_single_success", saved))
            except Exception as exc:
                self._result_queue.put(("pdf_error", format_friendly_error(exc)))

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
                skipped_count = 0
                failed_ids: list[str] = []
                fetched_any = False
                for item in papers:
                    paper = item.filtered_paper.paper
                    if not paper.pdf_url:
                        failed_ids.append(paper.arxiv_id)
                        continue
                    if find_existing_pdf_in_dir(dest_dir, paper.arxiv_id) is not None:
                        skipped_count += 1
                        continue
                    if fetched_any and not (cache_dir / f"{paper.arxiv_id}.pdf").exists():
                        time.sleep(interval)
                    try:
                        saved_paths.append(download_paper_pdf(item, dest_dir, cache_dir))
                    except httpx.HTTPStatusError:
                        failed_ids.append(paper.arxiv_id)
                    fetched_any = True
                self._result_queue.put(("pdf_batch_success", (saved_paths, skipped_count, failed_ids)))
            except Exception as exc:
                self._result_queue.put(("pdf_error", format_friendly_error(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def open_settings_window(self) -> ctk.CTkToplevel:
        """Open a modal dialog window to configure API keys and save them to .env."""
        secrets = load_secrets(self.env_path)
        win = ctk.CTkToplevel(self.root)
        win.title("APIキー設定 - HQPaper")
        win.geometry("600x450")
        win.resizable(False, False)
        win.configure(fg_color=COLOR_BG)
        win.transient(self.root)
        win.grab_set()

        header = ctk.CTkFrame(win, fg_color=COLOR_BG, corner_radius=0)
        header.pack(fill=tk.X, padx=20, pady=(16, 10))
        ctk.CTkLabel(
            header,
            text="APIキー設定 (.env)",
            font=self._font(20, bold=True),
            text_color=COLOR_BLACK,
            anchor="w",
        ).pack(fill=tk.X)
        ctk.CTkFrame(win, fg_color=COLOR_RED, height=2, corner_radius=0).pack(
            fill=tk.X, padx=20
        )

        form = ctk.CTkFrame(win, fg_color=COLOR_BG, corner_radius=0)
        form.pack(fill=tk.BOTH, expand=True, padx=20, pady=14)

        gemini_var = tk.StringVar(value=secrets.gemini_api_key or "")
        s2_var = tk.StringVar(value=secrets.s2_api_key or "")
        openalex_var = tk.StringVar(value=secrets.openalex_email or "")
        show_keys_var = tk.BooleanVar(value=False)

        entries: list[ctk.CTkEntry] = []
        fields = [
            ("GEMINI_API_KEY (必須)", gemini_var, True),
            ("S2_API_KEY (任意: Semantic Scholar)", s2_var, True),
            ("OPENALEX_EMAIL (任意: OpenAlex)", openalex_var, False),
        ]
        for label_text, var, is_secret in fields:
            ctk.CTkLabel(
                form,
                text=label_text,
                font=self._font(15, bold=True),
                text_color=COLOR_BLACK,
                anchor="w",
            ).pack(fill=tk.X, pady=(6, 2))
            entry = ctk.CTkEntry(
                form,
                textvariable=var,
                font=self._font(16),
                fg_color=COLOR_WHITE,
                text_color=COLOR_BLACK,
                border_color=COLOR_BLACK,
                border_width=1,
                corner_radius=0,
                height=42,
                show="*" if is_secret else "",
            )
            entry.pack(fill=tk.X)
            if is_secret:
                entries.append(entry)

        def toggle_mask() -> None:
            mask = "" if show_keys_var.get() else "*"
            for ent in entries:
                ent.configure(show=mask)

        ctk.CTkCheckBox(
            form,
            text="APIキーを表示する",
            variable=show_keys_var,
            command=toggle_mask,
            font=self._font(15),
            text_color=COLOR_MUTED,
            fg_color=COLOR_RED,
            hover_color=COLOR_RED_HOVER,
            border_color=COLOR_BLACK,
            checkmark_color=COLOR_WHITE,
            corner_radius=0,
        ).pack(anchor="w", pady=(10, 0))

        btn_row = ctk.CTkFrame(win, fg_color=COLOR_BG, corner_radius=0)
        btn_row.pack(fill=tk.X, padx=20, pady=(0, 16))

        def on_save() -> None:
            updates = {
                "GEMINI_API_KEY": gemini_var.get().strip(),
                "S2_API_KEY": s2_var.get().strip(),
                "OPENALEX_EMAIL": openalex_var.get().strip(),
            }
            save_env_secrets(Path(self.env_path), updates)
            self.status_var.set("APIキーを .env に保存しました。")
            win.destroy()

        ctk.CTkButton(
            btn_row,
            text="キャンセル",
            command=win.destroy,
            font=self._font(15),
            fg_color=COLOR_WHITE,
            hover_color=COLOR_SURFACE,
            text_color=COLOR_BLACK,
            border_width=1,
            border_color=COLOR_BLACK,
            corner_radius=8,
            height=38,
            width=120,
        ).pack(side=tk.RIGHT, padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="保存",
            command=on_save,
            font=self._font(15, bold=True),
            fg_color=COLOR_RED,
            hover_color=COLOR_RED_HOVER,
            text_color=COLOR_WHITE,
            corner_radius=8,
            height=38,
            width=120,
        ).pack(side=tk.RIGHT)

        return win


def main() -> int:
    root = ctk.CTk()
    HQPaperApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
