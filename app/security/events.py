"""Structured security events.

Denied and failed operations are attributed exactly like successful ones — an
authorization failure is the event most worth having in the log.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.security.identity import Operator, current_correlation_id

logger = logging.getLogger("warden.security")


def log_security_event(
    event: str,
    *,
    operator: Operator | None,
    method: str,
    path: str,
    outcome: str,
    detail: str = "",
    source_ip: str = "",
    **extra: Any,
) -> dict[str, Any]:
    """Emit one structured security event and return the record."""
    record: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": event,
        "outcome": outcome,
        "method": method,
        "path": path,
        "correlation_id": current_correlation_id(),
        "source_ip": source_ip or (operator.source_ip if operator else ""),
        "operator": operator.user_principal_name if operator else "",
        "operator_object_id": operator.object_id if operator else "",
        "roles": list(operator.roles) if operator else [],
        "device": operator.device if operator else "",
    }
    if detail:
        record["detail"] = detail
    record.update(extra)

    level = logging.WARNING if outcome != "allowed" else logging.INFO
    logger.log(level, "security_event %s", json.dumps(record, sort_keys=True))
    return record
