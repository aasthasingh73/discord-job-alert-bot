"""External delivery outcomes are not equivalent to database commit outcomes."""
from dataclasses import dataclass


@dataclass(frozen=True)
class DeliveryResult:
    state: str
    message_id: str | None = None
    error: str | None = None
    retry_after: float | None = None
    sent_ids: tuple[str, ...] = ()
    suppressed_ids: tuple[str, ...] = ()
