# ------------------------------------------------------------
# File: config.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Configuration and environment secret loaders."""

from __future__ import annotations

import os
from pathlib import Path
import yaml
from dotenv import load_dotenv

from src.models import AppConfig, EnvSecrets


def load_config(config_path: str | Path = "config.yaml") -> AppConfig:
    """Load application configuration from a YAML file into an immutable AppConfig."""
    path = Path(config_path)
    if not path.exists():
        return AppConfig()
    with path.open("r", encoding="utf-8") as f:
        raw_data = yaml.safe_load(f) or {}
    return AppConfig.model_validate(raw_data)


def load_secrets(env_path: str | Path = ".env", override: bool = True) -> EnvSecrets:
    """Load API keys and credentials from .env and environment variables."""
    path = Path(env_path)
    if path.exists():
        load_dotenv(dotenv_path=path, override=override)
    else:
        load_dotenv(override=False)

    return EnvSecrets(
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        s2_api_key=os.getenv("S2_API_KEY") or None,
        openalex_email=os.getenv("OPENALEX_EMAIL") or None,
    )
