"""Изключения на слоя източници."""
from __future__ import annotations


class SourceError(Exception):
    """Източникът не можа да бъде прочетен (мрежа, формат, неочакван отговор)."""


class RateLimitedError(SourceError):
    """Източникът ни е ограничил достъпа.

    Носи препоръчително изчакване в секунди. Задачата в Celery се пренасрочва
    след толкова, вместо да държи worker процеса зает в sleep.
    """

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after
