"""Versioned system prompts shipped inside this standalone project."""

from pathlib import Path

PROMPT_VERSION = "internal-1"
QUESTION_GENERATION_PROMPT_VERSION = PROMPT_VERSION
BLIND_VALIDATION_PROMPT_VERSION = PROMPT_VERSION
CONTENT_VALIDATION_PROMPT_VERSION = PROMPT_VERSION

_TEXTS = Path(__file__).resolve().parent / "prompt_texts"

QUESTION_GENERATION_SYSTEM_PROMPT = (_TEXTS / "generator.txt").read_text(encoding="utf-8")
BLIND_VALIDATION_SYSTEM_PROMPT = (_TEXTS / "blind_validator.txt").read_text(encoding="utf-8")
CONTENT_VALIDATION_SYSTEM_PROMPT = (_TEXTS / "content_validator.txt").read_text(encoding="utf-8")
