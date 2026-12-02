"""Send the student SSO handout on demand, for one account or many.

The automatic notice in `app.notifications.service` fires once, at the end of a
live create, and never again. Everything after that — a student who never opened
it, an account created before the notice was switched on, a whole cohort a dean
asks for on a Tuesday — had no path at all: the PDF existed inside a job's
artifact bundle and the only way to deliver it was to download it and attach it
by hand.

This is that path. It takes accounts rather than job rows, re-reads each one from
Active Directory so the handout carries what the account *is* now rather than
what an import once planned, renders the same PDF, and mails it. Every run is a
job (`run_type: sso_dispatch`), so who sent what to which address is in the same
history as every other write.

Two invariants carried over from the automatic notice, for the same reasons:

* a **dry run never sends** — it resolves addresses and reports what it would do;
* the mail body carries a password **formula** at most, and only for an account
  the operator has said is new. An existing account's password is not knowable
  here and is never guessed at.
"""

from __future__ import annotations

import logging
from contextlib import ExitStack
from typing import Any, Callable

from app.audit.logger import AuditLogger, ImportJob
from app.config_store import password_reset_url
from app.documents.student_sso import StudentSsoDocumentService, document_from_row
from app.notifications.addresses import (
    campus_domains_from_config,
    is_deliverable,
    resolve_address,
    split_addresses,
)
from app.notifications.message import Attachment, compose_sso_document
from app.notifications.sender import (
    CREDENTIALS_INCOMPLETE,
    NotificationSender,
    SendResult,
    graph_sender_from_settings,
)
from app.notifications.service import _safe_attachment_name
from app.services.base import ConfigBackedService

logger = logging.getLogger(__name__)

#: Where the message goes.
#:
#: `campus` is the account's own mailbox — right for someone who can already
#: sign in and simply lost the handout. `personal` asks Banner first — the
#: student's active GOREMAL rows in `banner.personal_email_codes` order (HOM1,
#: then HOM2) — and falls back to the FINAID / WORK1 an import recorded only
#: when Banner has none or cannot be read. `custom` is a typed address: the Help
#: Desk taking a call, or an advisor collecting a batch.
ADDRESS_CAMPUS = "campus"
ADDRESS_PERSONAL = "personal"
ADDRESS_CUSTOM = "custom"
ADDRESS_MODES = (ADDRESS_CAMPUS, ADDRESS_PERSONAL, ADDRESS_CUSTOM)

STATUS_SENT = "SENT"
STATUS_DRY_SEND = "DRY_SEND"
STATUS_FAILED = "FAILED"
STATUS_NO_ADDRESS = "NO_ADDRESS"
STATUS_NOT_ELIGIBLE = "NOT_ELIGIBLE"
STATUS_NOT_SENT_CAP = "NOT_SENT_CAP"
STATUS_NOT_ATTEMPTED = "NOT_ATTEMPTED"

DEFAULT_SUBJECT = "Your MVSU SSO account — login instructions"
DEFAULT_FROM = "helpdesk@mvsu.edu"

#: A handout dispatch is a mailing, so the same per-run ceiling the automatic
#: notice uses applies. It is lower here: this path is driven by a selection an
#: operator made by hand, and a four-figure one is far more likely to be a
#: mis-click than an intent.
DEFAULT_MAX_PER_RUN = 250
DEFAULT_STOP_AFTER_FAILURES = 5


#: What the handout cannot be written without, and what to call each one.
#:
#: These four are the *whole* eligibility rule. Staff accounts carry all of them
#: — `extensionAttribute3` holds an employee ID exactly as it holds a student
#: one — and the document's own wording says "University ID" throughout, so it
#: reads correctly for either. There is no student-only clause here on purpose.
_REQUIRED_FIELDS: tuple[tuple[str, str], ...] = (
    ("extension_attribute3", "a campus ID (extensionAttribute3)"),
    ("sam_account_name", "a username"),
    ("display_name", "a display name"),
    ("mail", "a campus email"),
)


def _missing_fields_phrase(row: dict[str, Any]) -> str:
    """Name what this account lacks, so the row says what to fix.

    "not eligible" is not an answer an operator can act on; "needs a campus ID
    (extensionAttribute3)" is. Display name falls back the way
    `document_from_row` does, from given name and surname.
    """
    display = row.get("display_name") or " ".join(
        part for part in (row.get("given_name") or "", row.get("surname") or "") if part
    )
    present = {
        "extension_attribute3": row.get("extension_attribute3") or row.get("student_id") or "",
        "sam_account_name": row.get("sam_account_name") or "",
        "display_name": display,
        "mail": row.get("mail") or row.get("user_principal_name") or "",
    }
    missing = [label for key, label in _REQUIRED_FIELDS if not str(present.get(key) or "").strip()]
    if not missing:
        return "a campus ID, a username, a display name, and a campus email"
    if len(missing) == 1:
        return missing[0]
    return f"{', '.join(missing[:-1])} and {missing[-1]}"


def dispatch_config(config: dict[str, Any]) -> dict[str, Any]:
    """The `notifications.sso_document` block, with mailbox fallbacks.

    `from_address` and `reply_to` fall back to the account-created notice's —
    one Help Desk mailbox holds the Graph `Mail.Send` grant and it would be a
    trap to make an operator configure it twice. `enabled` deliberately does not
    fall back: turning on the automatic notice is a decision about new accounts,
    and it must not silently also arm a button that mails an arbitrary selection.
    """
    notifications = config.get("notifications", {}) or {}
    dispatch = dict(notifications.get("sso_document", {}) or {})
    created = notifications.get("account_created", {}) or {}
    dispatch.setdefault("from_address", created.get("from_address") or DEFAULT_FROM)
    dispatch.setdefault("reply_to", created.get("reply_to") or dispatch["from_address"])
    dispatch.setdefault("subject", DEFAULT_SUBJECT)
    dispatch.setdefault("max_per_run", DEFAULT_MAX_PER_RUN)
    dispatch.setdefault("stop_after_failures", DEFAULT_STOP_AFTER_FAILURES)
    dispatch.setdefault("allow_work1", bool(created.get("allow_work1", False)))
    dispatch["enabled"] = bool(dispatch.get("enabled", False))
    return dispatch


def dispatch_status(config: dict[str, Any]) -> dict[str, Any]:
    """What the UI needs to render the control honestly before anyone clicks it."""
    cfg = dispatch_config(config)
    return {
        "enabled": cfg["enabled"],
        "from_address": str(cfg["from_address"]),
        "subject": str(cfg["subject"]),
        "max_per_run": int(cfg["max_per_run"] or 0),
    }


class SsoDispatchService(ConfigBackedService):
    def __init__(
        self,
        *,
        sender: NotificationSender | None = None,
        banner_lookup: Callable[[set[str]], tuple[list[str], dict[str, list[tuple[str, str]]]]] | None = None,
    ) -> None:
        super().__init__()
        self.sender = sender
        #: (codes, campus ID -> [(code, address)]) for a set of campus IDs. A
        #: seam for tests; the default reads GOREMAL over the direct connection.
        self.banner_lookup = banner_lookup
        #: Personal addresses recovered from job history for this run, or None
        #: when the mode does not need them. Primed once in `dispatch`.
        self._recovered: dict[str, dict[str, Any]] | None = None
        #: Banner's personal addresses for this run's accounts, or None when
        #: they were not (or could not be) read; `_banner_problem` says why.
        self._banner: dict[str, list[tuple[str, str]]] | None = None
        self._banner_codes: list[str] = []
        self._banner_problem = ""

    # ------------------------------------------------------------------
    # per-account preparation
    # ------------------------------------------------------------------

    def _account_row(self, client: Any, item: dict[str, Any]) -> dict[str, Any]:
        """One dispatch row, built from AD where there is a DN to read.

        The caller's payload is the fallback, not the source: a Jobs report row
        records what an import planned months ago, and the handout has to name
        the username and campus address the account carries today.
        """
        row: dict[str, Any] = {
            "action": "SEND_SSO_DOCUMENT",
            "distinguished_name": str(item.get("distinguished_name") or "").strip(),
            "cloud_id": str(item.get("cloud_id") or "").strip(),
            "display_name": str(item.get("display_name") or ""),
            "given_name": str(item.get("given_name") or ""),
            "surname": str(item.get("surname") or ""),
            "sam_account_name": str(item.get("sam_account_name") or ""),
            "mail": str(item.get("mail") or ""),
            "user_principal_name": str(item.get("user_principal_name") or ""),
            "extension_attribute1": str(item.get("extension_attribute1") or ""),
            "extension_attribute3": str(item.get("extension_attribute3") or ""),
            "user_type": str(item.get("user_type") or ""),
            # Carried through from a source row so ADDRESS_PERSONAL has something
            # to resolve; absent everywhere else, which that mode reports as
            # NO_ADDRESS rather than quietly falling back to a campus mailbox.
            "finaid": str(item.get("finaid") or ""),
            "work1": str(item.get("work1") or ""),
            "category": str(item.get("category") or ""),
        }
        # The campus ID the calling row was written for — read before AD
        # overwrites extension_attribute3 below, so the two can be compared.
        claimed_id = str(item.get("extension_attribute3") or item.get("student_id") or "").strip()
        if client is not None and row["distinguished_name"]:
            detail = client.get_user_detail(row["distinguished_name"])
            for key in (
                "display_name",
                "given_name",
                "surname",
                "sam_account_name",
                "mail",
                "user_principal_name",
                "extension_attribute1",
                "extension_attribute3",
            ):
                if detail.get(key):
                    row[key] = detail[key]
            row["enabled"] = bool(detail.get("enabled"))
        self._vet_carried_address(row, claimed_id)
        return row

    @staticmethod
    def _vet_carried_address(row: dict[str, Any], claimed_id: str) -> None:
        """Keep a personal address from the calling row only if it is this account's.

        A Jobs report row carries the FINAID its source row had, next to a DN.
        On a CREATED row they are one person. On a collided row they are not —
        the DN is the *existing* account the new person's row ran into, and the
        FINAID is the new person's — so sending the existing account's handout
        "to the personal address on the row" mailed a stranger. The address is
        used only when the row's own campus ID is the account's campus ID in AD
        now; otherwise it is dropped and the reason kept for the report.
        """
        if not (row.get("finaid") or row.get("work1")):
            return
        account_id = AuditLogger.campus_id_key(row.get("extension_attribute3")) if row.get("distinguished_name") else ""
        if account_id and AuditLogger.campus_id_key(claimed_id) == account_id:
            return
        row["finaid"] = ""
        row["work1"] = ""
        if not row.get("distinguished_name"):
            row["_personal_refused"] = (
                "the row names no account, so there is nobody to match its personal address to"
            )
        elif not account_id:
            row["_personal_refused"] = (
                "the account has no campus ID in AD, so the row's personal address cannot be "
                "confirmed as this person's"
            )
        else:
            row["_personal_refused"] = (
                f"the row's personal address was recorded for campus ID {claimed_id or '(none)'}, "
                f"but this account is {row.get('extension_attribute3')} — not sent to a different person"
            )

    def _recovered_address(self, row: dict[str, Any]) -> dict[str, Any] | None:
        """The personal address a past job recorded for this account's campus ID.

        Looked up by the campus ID AD holds now, and only for an account read
        from AD — never by username or address, which can belong to someone
        else by now. Built once per dispatch run and cached: a run of four
        hundred accounts must read job history once, not four hundred times.
        """
        if self._recovered is None or not row.get("distinguished_name"):
            return None
        hit = self._recovered.get(AuditLogger.campus_id_key(row.get("extension_attribute3")))
        if hit:
            return {"finaid": hit["finaid"], "work1": hit["work1"], "_job_id": hit["job_id"]}
        return None

    @staticmethod
    def _default_banner_lookup(ids: set[str]) -> tuple[list[str], dict[str, list[tuple[str, str]]]]:
        from app.services.banner_email_service import BannerEmailService

        service = BannerEmailService()
        return service.personal_email_codes(), service.lookup_personal_emails(ids)

    def _load_banner(self, rows: list[dict[str, Any]], job: ImportJob) -> None:
        """Read every account's personal addresses from Banner in one query.

        Only accounts read from AD, by the campus ID AD holds now — the same
        trust rule as the history lookup. A failure is recorded once on the job
        and the run carries on with the fallback, rather than refusing: the
        recorded FINAID is still a better answer than none, and every row says
        which one it got.
        """
        self._banner = None
        self._banner_codes = []
        self._banner_problem = ""
        ids = {
            str(row.get("extension_attribute3") or "").strip().upper()
            for row in rows
            if row.get("distinguished_name") and str(row.get("extension_attribute3") or "").strip()
        }
        if not ids:
            return
        lookup = self.banner_lookup or self._default_banner_lookup
        try:
            self._banner_codes, self._banner = lookup(ids)
        except Exception as exc:  # noqa: BLE001 - fall back, and say so
            self._banner = None
            self._banner_problem = str(exc)
            self.audit.append_issue(
                job,
                {
                    "code": "BANNER_PERSONAL_EMAIL_UNREAD",
                    "message": (
                        f"Could not read personal addresses from Banner ({exc}); "
                        "used the address recorded at import where there was one."
                    ),
                },
            )

    def _banner_destination(self, row: dict[str, Any]) -> tuple[str, str, tuple[str, ...]] | None:
        """(address, code, other addresses) from Banner, or None."""
        if self._banner is None or not row.get("distinguished_name"):
            return None
        entries = self._banner.get(str(row.get("extension_attribute3") or "").strip().upper()) or []
        campus = campus_domains_from_config(self.config)
        usable = [(code, address) for code, address in entries if is_deliverable(address, campus_domains=campus)]
        if not usable:
            return None
        code, address = usable[0]
        others = tuple(other for _code, other in usable[1:])
        return address, code, others

    def _banner_miss_note(self, row: dict[str, Any]) -> str:
        """Why Banner did not answer for this row, to append to the fallback's source."""
        if not row.get("distinguished_name"):
            return ""
        if self._banner_problem:
            return "Banner could not be read"
        if self._banner is None:
            return "Banner not read — the account has no campus ID" if not row.get("extension_attribute3") else ""
        codes = "/".join(self._banner_codes) or "personal"
        return f"Banner has no active {codes} address"

    def _resolve_destination(
        self,
        row: dict[str, Any],
        *,
        address_mode: str,
        fallback_address: str,
        item: dict[str, Any],
        allow_work1: bool,
    ) -> tuple[tuple[str, ...], str]:
        """(addresses, source) for this row, or ((), reason) when there is none.

        Several addresses only ever come from a typed list — see the note in the
        custom branch. Every other mode resolves to exactly one.
        """
        if address_mode == ADDRESS_CAMPUS:
            address = row.get("mail") or row.get("user_principal_name") or ""
            if not address:
                return (), "the account has no mail or userPrincipalName"
            return (address,), "campus mailbox"

        if address_mode == ADDRESS_PERSONAL:
            banner = self._banner_destination(row)
            if banner:
                address, code, others = banner
                source = f"personal address from Banner {code}"
                if others:
                    source += f"; not sent to {', '.join(others)}"
                return (address,), source
            miss = self._banner_miss_note(row)
            suffix = f"; {miss}" if miss else ""
            addresses, source = self._resolve_recorded_personal(row, allow_work1=allow_work1)
            return addresses, source + suffix

        return self._resolve_typed(item, fallback_address)

    def _resolve_recorded_personal(self, row: dict[str, Any], *, allow_work1: bool) -> tuple[tuple[str, ...], str]:
        """The address an import recorded for this account: the row's own, then job history."""
        resolved = resolve_address(row, config=self.config, allow_work1=allow_work1)
        if not resolved:
            # Nothing on the row itself. That is every screen except Jobs:
            # the account card and the directory read Active Directory, and
            # AD has no personal-address attribute. The address exists in
            # the job that created the account, so look there before giving
            # up — otherwise "personal address" is an option only one screen
            # can honour, which is how it started.
            recovered = self._recovered_address(row)
            if recovered:
                resolved = resolve_address(recovered, config=self.config, allow_work1=allow_work1)
                if resolved:
                    origin = recovered.get("_job_id") or "an earlier job"
                    return (resolved.address,), f"personal address on file (from job {origin})"
            if row.get("_personal_refused"):
                return (), f"no personal address on file for this account — {row['_personal_refused']}"
            return (), "no personal address on file for this account"
        if resolved.alternates:
            # Say which of several was used, in the row's own details, so a
            # report of four hundred sends can be read afterwards.
            others = ", ".join(resolved.alternates)
            return (resolved.address,), f"personal address ({resolved.source}; not sent to {others})"
        return (resolved.address,), f"personal address ({resolved.source})"

    @staticmethod
    def _resolve_typed(item: dict[str, Any], fallback_address: str) -> tuple[tuple[str, ...], str]:
        typed = str(item.get("to_address") or "").strip() or fallback_address
        if not typed:
            return (), "no address was given"

        # A typed list goes to every address in it. This is the one place where
        # several destinations are the right answer: an operator who pastes two
        # addresses is asking for two copies, where a FINAID cell holding two is
        # a source export whose second value may be a parent's. Explicit intent
        # from a person is the difference, so it is honoured here and not there.
        addresses = split_addresses(typed)
        # A campus address typed by hand is legitimate — unlike the create-time
        # notice, the recipient may well be able to read it — so the only check
        # is that each is an address at all.
        for candidate in addresses:
            if not is_deliverable(candidate, campus_domains=()):
                return (), f"{candidate} is not a valid email address"
        if not addresses:
            return (), "no address was given"

        label = "typed address" if len(addresses) == 1 else f"{len(addresses)} typed addresses"
        return addresses, label

    # ------------------------------------------------------------------
    # main pass
    # ------------------------------------------------------------------

    def dispatch(
        self,
        accounts: list[dict[str, Any]],
        *,
        address_mode: str = ADDRESS_CAMPUS,
        to_address: str = "",
        new_account: bool = False,
        note: str = "",
        attach_pdf: bool = True,
        dry_run: bool = True,
    ) -> ImportJob:
        self.reload_config()
        if address_mode not in ADDRESS_MODES:
            raise ValueError(f"address_mode must be one of {', '.join(ADDRESS_MODES)}")
        if not accounts:
            raise ValueError("Select at least one account to send the SSO document to.")

        cfg = dispatch_config(self.config)
        if not dry_run and not cfg["enabled"]:
            raise ValueError(
                "Sending SSO documents is off. Turn on Settings → SSO document email "
                "(notifications.sso_document.enabled) once the Graph Mail.Send grant is in place."
            )

        fallback_address = str(to_address or "").strip()
        max_per_run = int(cfg["max_per_run"] or 0)
        stop_after_failures = int(cfg["stop_after_failures"] or 0)
        from_address = str(cfg["from_address"]).strip()
        reply_to = str(cfg["reply_to"] or from_address).strip()
        subject = str(cfg["subject"])
        reset_url = password_reset_url(self.config)
        allow_work1 = bool(cfg["allow_work1"])

        # Personal mode is offered from screens that read Active Directory,
        # which has no personal-address attribute. One pass over job history now
        # is what lets the account card answer the same question the Jobs screen
        # could always answer; a run of four hundred reads history once.
        self._recovered = None
        if address_mode == ADDRESS_PERSONAL:
            # Indexed by every identifier rather than by the ones the caller
            # sent: the account card sends a distinguished name, and an import
            # row does not reliably carry one — the identifier they share is the
            # sAMAccountName, which is not known until Active Directory is read
            # inside the loop below.
            self._recovered = self.audit.find_personal_addresses()
        note = str(note or "").strip()

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="sso_dispatch",
            target_ou="",
        )

        sender: NotificationSender | None = self.sender
        if not dry_run and sender is None:
            sender = graph_sender_from_settings()
            if sender is None:
                raise ValueError(CREDENTIALS_INCOMPLETE)

        documents = StudentSsoDocumentService(self.config, self.audit)
        counts = {"sent": 0, "failed": 0, "no_address": 0, "skipped": 0}
        consecutive_failures = 0
        attempted = 0
        aborted = False

        needs_ad = any(str(item.get("distinguished_name") or "").strip() for item in accounts)

        with ExitStack() as stack:
            # Cloud-only selections never touch LDAP, so binding is conditional
            # rather than unconditional — a dispatch to typed addresses should
            # not fail because AD happens to be unreachable.
            client = stack.enter_context(self._ad_client()) if needs_ad else None
            # Every account is read from AD before any is sent to, so Banner can
            # be asked about the whole selection in one query rather than once
            # per student.
            prepared: list[tuple[dict[str, Any], dict[str, Any] | None, Exception | None]] = []
            for item in accounts:
                try:
                    prepared.append((item, self._account_row(client, item), None))
                except Exception as exc:  # reported on the row below
                    prepared.append((item, None, exc))
            self._banner = None
            self._banner_problem = ""
            if address_mode == ADDRESS_PERSONAL:
                self._load_banner([row for _item, row, _error in prepared if row is not None], job)

            for item, prepared_row, prepared_error in prepared:
                if aborted:
                    self.audit.append_event(
                        job,
                        {
                            "action": "SEND_SSO_DOCUMENT",
                            "distinguished_name": str(item.get("distinguished_name") or ""),
                            "display_name": str(item.get("display_name") or ""),
                            "status": STATUS_NOT_ATTEMPTED,
                            "details": "Stopped after repeated send failures",
                            "messages": ["Stopped after repeated send failures"],
                        },
                    )
                    counts["skipped"] += 1
                    continue

                if prepared_error is not None or prepared_row is None:
                    exc = prepared_error or RuntimeError("could not read the account")
                    self.audit.append_event(
                        job,
                        {
                            "action": "SEND_SSO_DOCUMENT",
                            "distinguished_name": str(item.get("distinguished_name") or ""),
                            "display_name": str(item.get("display_name") or ""),
                            "status": STATUS_FAILED,
                            "details": str(exc),
                            "messages": [str(exc)],
                        },
                    )
                    counts["failed"] += 1
                    continue
                row = prepared_row

                operation = "create" if new_account else "reissue"
                document = document_from_row(
                    row, operation=operation, password_reset_url=reset_url
                )
                if document is None:
                    row["status"] = STATUS_NOT_ELIGIBLE
                    row["details"] = (
                        "The SSO handout needs "
                        + _missing_fields_phrase(row)
                        + " on the account"
                    )
                    row["messages"] = [row["details"]]
                    counts["skipped"] += 1
                    self.audit.append_event(job, row)
                    continue

                addresses, source = self._resolve_destination(
                    row,
                    address_mode=address_mode,
                    fallback_address=fallback_address,
                    item=item,
                    allow_work1=allow_work1,
                )
                # One row per account however many copies go out: the row is the
                # account's record of what happened to it, and splitting it per
                # recipient would make a report of four hundred sends unreadable.
                address = ", ".join(addresses)
                row["notification_address"] = address
                row["notification_source"] = source if addresses else ""
                if not addresses:
                    row["status"] = STATUS_NO_ADDRESS
                    row["details"] = f"Not sent — {source}"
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
                    row["details"] = f"Would email the SSO document to {address} ({source})"
                    row["messages"] = [row["details"]]
                    self.audit.append_event(job, row)
                    continue

                attachments: tuple[Attachment, ...] = ()
                if attach_pdf:
                    try:
                        # The artifact is recorded as `student_sso_pdf` whoever it
                        # is for. The kind is the on-disk contract the download
                        # route and every job already written key on, and renaming
                        # it would orphan the handouts in existing job bundles to
                        # say something the document itself never said — it reads
                        # "University ID", not "Student ID".
                        artifact = documents.render_and_store(job, document)
                        row["student_sso_artifact_id"] = artifact["artifact_id"]
                        attachments = (
                            Attachment(
                                filename=_safe_attachment_name(
                                    document.sam_account_name, document.student_id
                                ),
                                content_bytes=self.audit.artifact_path(
                                    job.job_id, artifact["artifact_id"]
                                ).read_bytes(),
                            ),
                        )
                    except Exception as exc:
                        row["status"] = STATUS_FAILED
                        row["details"] = f"Could not generate the SSO PDF: {exc}"
                        row["messages"] = [row["details"]]
                        counts["failed"] += 1
                        consecutive_failures += 1
                        self.audit.append_event(job, row)
                        continue

                # A separate copy each, rather than one message with several
                # recipients: nobody in the list learns who else received it,
                # which matters when the list is a student and a parent.
                result = SendResult(sent=True, detail="")
                delivered: list[str] = []
                for recipient in addresses:
                    message = compose_sso_document(
                        display_name=document.display_name,
                        sam_account_name=document.sam_account_name,
                        campus_email=document.campus_email,
                        to_address=recipient,
                        from_address=from_address,
                        reply_to=reply_to,
                        subject=subject,
                        help_desk=from_address,
                        password_reset_url=reset_url,
                        new_account=new_account,
                        note=note,
                        attachments=attachments,
                    )
                    try:
                        result = sender.send(message)  # type: ignore[union-attr]
                    except Exception as exc:  # transport blew up rather than declining
                        result = SendResult(sent=False, detail=str(exc))
                    if not result.sent:
                        # Report the address that failed, not just that one did
                        # — and which ones already have it, so a re-send can
                        # leave them out instead of mailing them twice.
                        if len(addresses) > 1:
                            already = f" (already sent to {', '.join(delivered)})" if delivered else ""
                            result = SendResult(
                                sent=False,
                                detail=f"{recipient}: {result.detail}{already}",
                                uncertain=result.uncertain,
                            )
                        break
                    delivered.append(recipient)

                if result.sent:
                    row["status"] = STATUS_SENT
                    row["details"] = (
                        f"SSO document emailed to {address} ({source})"
                        + ("" if attach_pdf else " — message body only, no PDF attached")
                    )
                    row["messages"] = [row["details"]]
                    counts["sent"] += 1
                    consecutive_failures = 0
                else:
                    row["status"] = STATUS_FAILED
                    row["details"] = f"Could not email {address}: {result.detail}"
                    row["messages"] = [row["details"]]
                    row["notification_error"] = result.detail
                    counts["failed"] += 1
                    consecutive_failures += 1
                    self.audit.append_issue(
                        job,
                        {
                            "code": "SSO_DISPATCH_FAILED",
                            "student_id": document.student_id,
                            "message": row["details"],
                        },
                    )

                self.audit.append_event(job, row)

                if stop_after_failures and consecutive_failures >= stop_after_failures:
                    aborted = True
                    self.audit.append_issue(
                        job,
                        {
                            "code": "SSO_DISPATCH_ABORTED",
                            "message": (
                                f"Stopped after {consecutive_failures} consecutive send failures; "
                                "remaining accounts were not attempted"
                            ),
                        },
                    )

        if not dry_run:
            try:
                documents.write_zip(job)
            except Exception as exc:
                self.audit.append_issue(
                    job,
                    {
                        "code": "STUDENT_DOCUMENT_ZIP_FAILED",
                        "message": f"Could not create student SSO ZIP: {exc}",
                    },
                )

        job.notification_summary = counts
        job.document_summary = {
            "created": len([a for a in job.artifacts if a.get("kind") == "student_sso_pdf"]),
            "failed": counts["failed"],
        }
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job


__all__ = [
    "ADDRESS_CAMPUS",
    "ADDRESS_CUSTOM",
    "ADDRESS_MODES",
    "ADDRESS_PERSONAL",
    "SsoDispatchService",
    "dispatch_config",
    "dispatch_status",
]
