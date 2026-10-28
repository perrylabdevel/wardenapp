"""Tell students their new @students.mvsu.edu address before it changes.

The migration changes a student's sign-in name, email and username in one
step. Mail to the old address keeps arriving afterwards, but the student has to
know the *new* one to sign in at all — so the useful time to tell them is
before, at the address they read today.

The address in the notice comes from the same planner the migration uses
(`plan_account_migration`), and a sent notice records it as a reservation. The
migration then assigns exactly that address, or reports a CONFLICT if it has
been taken since; it never quietly hands out a different one.

Invariants, shared with the SSO handout dispatch:

* a dry run never sends and never reserves an address;
* a live send is refused while `notifications.pilot_migration_notice.enabled`
  is off, and that switch does not fall back to any other notice's;
* every run is a job (`run_type: pilot_migration_notice`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.audit.logger import ImportJob
from app.audit.pilot_reservations import PilotReservationStore
from app.notifications.message import DEFAULT_PILOT_NOTICE_SUBJECT, compose_pilot_migration_notice
from app.notifications.sender import (
    CREDENTIALS_INCOMPLETE,
    NotificationSender,
    SendResult,
    graph_sender_from_settings,
)
from app.services.base import ConfigBackedService
from app.services.sso_dispatch_service import DEFAULT_FROM
from app.services.student_pilot_migration_service import (
    STATUS_FAILED,
    plan_account_migration,
)

logger = logging.getLogger(__name__)

RUN_TYPE = "pilot_migration_notice"
ACTION = "NOTICE_PILOT_MIGRATION"

STATUS_SENT = "SENT"
STATUS_DRY_SEND = "DRY_SEND"
STATUS_NO_ADDRESS = "NO_ADDRESS"
STATUS_NOT_SENT_CAP = "NOT_SENT_CAP"
STATUS_NOT_ATTEMPTED = "NOT_ATTEMPTED"

DEFAULT_MAX_PER_RUN = 250
DEFAULT_STOP_AFTER_FAILURES = 5
MAX_EFFECTIVE_DATE_LENGTH = 60


def notice_config(config: dict[str, Any]) -> dict[str, Any]:
    """`notifications.pilot_migration_notice`, with the mailbox falling back.

    The sender and reply-to fall back to the account-created notice's, because
    one Help Desk mailbox holds the Mail.Send grant. `enabled` does not.
    """
    notifications = config.get("notifications", {}) or {}
    cfg = dict(notifications.get("pilot_migration_notice", {}) or {})
    created = notifications.get("account_created", {}) or {}
    cfg.setdefault("from_address", created.get("from_address") or DEFAULT_FROM)
    cfg.setdefault("reply_to", created.get("reply_to") or cfg["from_address"])
    cfg.setdefault("subject", DEFAULT_PILOT_NOTICE_SUBJECT)
    cfg.setdefault("max_per_run", DEFAULT_MAX_PER_RUN)
    cfg.setdefault("stop_after_failures", DEFAULT_STOP_AFTER_FAILURES)
    cfg["enabled"] = bool(cfg.get("enabled", False))
    return cfg


def notice_status(config: dict[str, Any]) -> dict[str, Any]:
    cfg = notice_config(config)
    return {
        "enabled": cfg["enabled"],
        "from_address": str(cfg["from_address"]),
        "subject": str(cfg["subject"]),
        "max_per_run": int(cfg["max_per_run"] or 0),
    }


class PilotMigrationNoticeService(ConfigBackedService):
    def __init__(self, *, sender: NotificationSender | None = None) -> None:
        super().__init__()
        self.sender = sender

    def send(
        self,
        user_dns: list[str],
        *,
        effective_date: str = "",
        note: str = "",
        dry_run: bool = True,
    ) -> ImportJob:
        self.reload_config()
        targets: list[str] = []
        seen: set[str] = set()
        for dn in user_dns:
            dn = str(dn or "").strip()
            if dn and dn.casefold() not in seen:
                seen.add(dn.casefold())
                targets.append(dn)
        if not targets:
            raise ValueError("Select at least one account to notify.")
        effective_date = str(effective_date or "").strip()
        if len(effective_date) > MAX_EFFECTIVE_DATE_LENGTH:
            raise ValueError(f"The switch date must be {MAX_EFFECTIVE_DATE_LENGTH} characters or fewer.")
        note = str(note or "").strip()

        cfg = notice_config(self.config)
        if not dry_run and not cfg["enabled"]:
            raise ValueError(
                "Sending migration notices is off. Turn on Settings → Student address change notice "
                "(notifications.pilot_migration_notice.enabled)."
            )
        max_per_run = int(cfg["max_per_run"] or 0)
        stop_after_failures = int(cfg["stop_after_failures"] or 0)
        from_address = str(cfg["from_address"]).strip()
        reply_to = str(cfg["reply_to"] or from_address).strip()
        subject = str(cfg["subject"])

        sender: NotificationSender | None = self.sender
        if not dry_run and sender is None:
            sender = graph_sender_from_settings()
            if sender is None:
                raise ValueError(CREDENTIALS_INCOMPLETE)

        store = PilotReservationStore(self.audit.audit_dir)
        reservations = store.load()
        claimed: set[str] = set()
        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type=RUN_TYPE, target_ou="")
        counts = {"sent": 0, "failed": 0, "no_address": 0, "skipped": 0}
        attempted = 0
        consecutive_failures = 0
        aborted = False

        with self._ad_client() as client:
            for user_dn in targets:
                if aborted:
                    self.audit.append_event(job, {
                        "action": ACTION,
                        "distinguished_name": user_dn,
                        "status": STATUS_NOT_ATTEMPTED,
                        "details": "Stopped after repeated send failures",
                        "messages": ["Stopped after repeated send failures"],
                    })
                    counts["skipped"] += 1
                    continue
                try:
                    planned = plan_account_migration(
                        client, user_dn, self.config, store=store,
                        reservations=reservations, claimed=claimed,
                    )
                except Exception as exc:
                    self.audit.append_event(job, {
                        "action": ACTION,
                        "distinguished_name": user_dn,
                        "status": STATUS_FAILED,
                        "details": str(exc),
                        "messages": [str(exc)],
                    })
                    counts["failed"] += 1
                    continue

                before = planned["before"]
                row: dict[str, Any] = {
                    "action": ACTION,
                    "distinguished_name": user_dn,
                    "display_name": before.get("display_name", ""),
                    "student_id": before.get("extension_attribute3", ""),
                    "extension_attribute3": before.get("extension_attribute3", ""),
                    "sam_account_name": before.get("sam_account_name", ""),
                    "mail": before.get("mail", ""),
                    "user_principal_name": before.get("user_principal_name", ""),
                }
                if planned["status"]:
                    row["status"] = planned["status"]
                    row["details"] = planned["reason"]
                    row["messages"] = [planned["reason"]]
                    counts["skipped"] += 1
                    self.audit.append_event(job, row)
                    continue

                new = planned["plan"]["new"]
                row["new_mail"] = new["mail"]
                row["new_sam_account_name"] = new["sam_account_name"]
                if planned["reservation"]:
                    row["previously_noticed_in_job"] = planned["reservation"].get("notice_job_id", "")

                address = str(before.get("mail") or before.get("user_principal_name") or "").strip()
                row["notification_address"] = address
                if not address:
                    row["status"] = STATUS_NO_ADDRESS
                    row["details"] = "Not sent — the account has no mail or userPrincipalName"
                    row["messages"] = [row["details"]]
                    counts["no_address"] += 1
                    self.audit.append_event(job, row)
                    continue

                if max_per_run and attempted >= max_per_run:
                    row["status"] = STATUS_NOT_SENT_CAP
                    row["details"] = f"Not sent — this run's cap of {max_per_run} was reached"
                    row["messages"] = [row["details"]]
                    counts["skipped"] += 1
                    self.audit.append_event(job, row)
                    continue
                attempted += 1

                if dry_run:
                    row["status"] = STATUS_DRY_SEND
                    row["details"] = (
                        f"Would tell {address} their new address is {new['mail']} "
                        f"(username {new['sam_account_name']})"
                    )
                    row["messages"] = [row["details"]]
                    self.audit.append_event(job, row)
                    continue

                message = compose_pilot_migration_notice(
                    current_email=str(before.get("mail") or address),
                    new_email=new["mail"],
                    new_username=new["sam_account_name"],
                    to_address=address,
                    from_address=from_address,
                    reply_to=reply_to,
                    subject=subject,
                    help_desk=from_address,
                    effective_date=effective_date,
                    note=note,
                )
                try:
                    result = sender.send(message)  # type: ignore[union-attr]
                except Exception as exc:
                    result = SendResult(sent=False, detail=str(exc))

                if result.sent:
                    try:
                        store.reserve({
                            "distinguished_name": user_dn,
                            "student_id": row["student_id"],
                            "display_name": row["display_name"],
                            "local": new["sam_account_name"],
                            "address": new["mail"],
                            "notice_job_id": job.job_id,
                            "noticed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        })
                        reservations = store.load()
                    except Exception as exc:
                        # The mail is out; say loudly that the promise is not
                        # recorded, because the migration will not honour it.
                        self.audit.append_issue(job, {
                            "code": "PILOT_RESERVATION_FAILED",
                            "message": f"{user_dn}: notice sent but address not reserved: {exc}",
                        })
                    row["status"] = STATUS_SENT
                    row["details"] = f"Told {address} their new address is {new['mail']}"
                    row["messages"] = [row["details"]]
                    counts["sent"] += 1
                    consecutive_failures = 0
                else:
                    row["status"] = STATUS_FAILED
                    row["details"] = f"Could not email {address}: {result.detail}"
                    row["messages"] = [row["details"]]
                    counts["failed"] += 1
                    consecutive_failures += 1
                self.audit.append_event(job, row)

                if stop_after_failures and consecutive_failures >= stop_after_failures:
                    aborted = True
                    self.audit.append_issue(job, {
                        "code": "PILOT_NOTICE_ABORTED",
                        "message": (
                            f"Stopped after {consecutive_failures} consecutive send failures; "
                            "remaining accounts were not attempted"
                        ),
                    })

        job.notification_summary = counts
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job


__all__ = ["PilotMigrationNoticeService", "notice_config", "notice_status", "RUN_TYPE"]
