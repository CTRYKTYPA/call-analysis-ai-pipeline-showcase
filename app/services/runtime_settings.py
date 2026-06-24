from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class RuntimeSettings:
    prompt: str
    min_duration_seconds: int
    analysis_enabled: bool = True


class RuntimeSettingsProvider(Protocol):
    def load(self) -> RuntimeSettings: ...


class FileRuntimeSettingsProvider:
    def __init__(
        self,
        *,
        prompt_path: str | Path,
        min_duration_seconds: int,
        analysis_enabled: bool = True,
    ) -> None:
        self.prompt_path = Path(prompt_path)
        self.min_duration_seconds = min_duration_seconds
        self.analysis_enabled = analysis_enabled

    def load(self) -> RuntimeSettings:
        return RuntimeSettings(
            prompt=self.prompt_path.read_text(encoding="utf-8"),
            min_duration_seconds=self.min_duration_seconds,
            analysis_enabled=self.analysis_enabled,
        )
