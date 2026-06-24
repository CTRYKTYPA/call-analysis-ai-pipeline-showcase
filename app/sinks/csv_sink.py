from __future__ import annotations

import csv
from pathlib import Path
from typing import Sequence

from app.domain import REQUIRED_COLUMNS


class CSVResultSink:
    def __init__(self, path: str | Path, *, columns: Sequence[str] = REQUIRED_COLUMNS) -> None:
        self.path = Path(path)
        self.columns = list(columns)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    async def append_row(self, row: dict[str, object]) -> None:
        file_exists = self.path.exists() and self.path.stat().st_size > 0
        with self.path.open("a", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=self.columns, delimiter=";")
            if not file_exists:
                writer.writeheader()
            writer.writerow({column: row.get(column) for column in self.columns})
