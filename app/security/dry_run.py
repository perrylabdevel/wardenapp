"""The one place a request is allowed to stop being a preview.

Route-level permission answers "which endpoint may you call". For almost every
mutating feature in Warden that is not the question worth asking, because the
dry run and the live write are the *same endpoint* — they differ by a `dry_run`
field in the body, which the client chooses. So the permission that lets someone
preview a disable is the permission that lets them perform it, and there is no
way to hand out the first without the second.

``WRITE_EXECUTE`` is the missing half. It gates no route; it is checked here,
once, at the moment a body arrives asking for ``dry_run: false``. Every request
model whose live mode writes to Active Directory, Entra or an inbox inherits
``DryRunnable`` and drops its own ``dry_run`` line, so the rule is stated once
rather than at seventeen call sites — which is the invariant
``app/security/permissions.py`` opens with and the reason this is not a pile of
per-handler ``if`` checks.

The operator is already on a context variable by the time a body is parsed:
``SecurityMiddleware`` calls ``set_operator`` before invoking the app, which is
exactly why it is raw ASGI middleware. Raising ``HTTPException`` from inside a
Pydantic v2 validator propagates as a 403 rather than being folded into a 422,
because Pydantic only converts ``ValueError`` and ``AssertionError``; the test
suite pins that behaviour so an upgrade cannot quietly turn every denial into a
validation error.
"""

from __future__ import annotations

from fastapi import HTTPException
from pydantic import BaseModel, model_validator

from app.security.events import log_security_event
from app.security.identity import current_operator
from app.security.permissions import WRITE_EXECUTE

#: Shown to the operator on denial, and worth keeping specific: "403" alone
#: reads as a bug in the app, and this is not one.
COMMIT_DENIED_DETAIL = (
    "Training mode — this account runs everything as a rehearsal and never "
    "writes to Active Directory or Entra. Re-run with dry run on, or ask for "
    "the Operator role to apply changes."
)

#: A 409 rather than a 403: nothing is missing, the operator has asked for this
#: and can lift it themselves. Saying so is the difference between a guardrail
#: and a bug report.
FORCED_DRY_RUN_DETAIL = (
    "Your account has 'force dry run' switched on, so live mode is refused. "
    "Turn it off in your preferences to apply changes."
)


def _operator_forced_dry_run(operator) -> bool:
    """Whether this operator has opted into the Observer's guardrails.

    A preference, not a permission — a full Operator asking to be held to
    previews for an afternoon, which is a useful thing to have while people are
    learning. It only ever removes capability, which is why a preference is
    allowed to set it at all: the rule next to the preference store is that a
    preference may narrow what you do and never widen it, and this is the same
    rule as ``write.execute`` seen from the other side.

    Imported here rather than at module scope because the preference store reads
    the operator context this module also uses; keeping it local avoids tying
    the security layer's import order to the preferences package.
    """
    from app.preferences.store import FORCE_DRY_RUN, load_preferences

    if not operator.object_id:
        return False
    try:
        return bool(load_preferences(operator.object_id).get(FORCE_DRY_RUN, False))
    except Exception:  # pragma: no cover - a preference must never break a request
        return False


class DryRunnable(BaseModel):
    """A request whose live mode is a real write.

    Inheriting this is the whole contract: the ``dry_run`` field comes from
    here, defaults to a preview, and cannot be turned off by an operator without
    ``WRITE_EXECUTE``.
    """

    #: Defaults to a preview on purpose. A client that forgets to send the field
    #: gets the harmless behaviour, not the destructive one.
    dry_run: bool = True

    @model_validator(mode="after")
    def _enforce_commit_permission(self) -> "DryRunnable":
        if self.dry_run:
            return self
        operator = current_operator()
        if operator is None:
            # No request context — a service or a test constructing the model
            # directly. Authorization is a request-time decision and the
            # middleware has already made it for anything arriving over HTTP.
            return self
        if _operator_forced_dry_run(operator):
            # Not the enforcement, and not a denial either: the operator asked
            # for this. Silently forcing the field would be worse than refusing,
            # because the response would report a preview as though it were the
            # commit that was asked for.
            raise HTTPException(status_code=409, detail=FORCED_DRY_RUN_DETAIL)
        if operator.has(WRITE_EXECUTE):
            return self
        # The request path is not reachable from a validator, but the correlation
        # id on every record is — this event and the middleware's request.completed
        # for the same request carry the same one, so the endpoint is one grep away.
        log_security_event(
            "authz.dry_run_only",
            operator=operator,
            method="",
            path="",
            outcome="denied",
            detail="requested dry_run: false without write.execute",
            required_permission=WRITE_EXECUTE,
            request_model=type(self).__name__,
        )
        raise HTTPException(status_code=403, detail=COMMIT_DENIED_DETAIL)
