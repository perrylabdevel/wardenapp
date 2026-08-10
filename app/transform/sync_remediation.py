"""Guided sync remediation — playbooks, questions, and ordered repair plans.

Derives from production incidents (August 2026): connector export errors,
pending exports, deletion access violations after premature Entra recycle-bin
restore, and intentional DISABLED-OU license retention.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

StepKind = Literal[
    "manual",
    "warden_heal",
    "warden_cloud_soft_delete",
    "warden_adsync",
    "warden_proxy_heal",
    "warden_link_sync",
]

QuestionType = Literal["choice", "confirm", "text"]


@dataclass(frozen=True)
class RemediationQuestion:
    id: str
    prompt: str
    question_type: QuestionType
    choices: tuple[dict[str, str], ...] = ()
    help_text: str = ""
    required: bool = True
    show_when: dict[str, str] | None = None


@dataclass(frozen=True)
class RemediationStep:
    id: str
    kind: StepKind
    title: str
    detail: str
    automatic: bool
    heal_action: str | None = None
    heal_connector: str | None = None
    adsync_policy: str | None = None
    requires_confirmation: bool = False
    order: int = 0


@dataclass
class RemediationPlan:
    scenario: str
    summary: str
    steps: list[RemediationStep] = field(default_factory=list)
    one_click: bool = False
    one_click_action: str | None = None


# --- error detection ---------------------------------------------------------

DELETION_ACCESS_VIOLATION_MARKERS = (
    "deletion access violation",
    "recovered from the recycle bin",
    "recovered from recycle bin",
    "object has been recovered",
)

PENDING_EXPORT_MARKERS = (
    "unconfirmed export",
    "pending export",
    "pendingexport",
)

RUN_EXPORT_ERROR_MARKERS = (
    "completed-export-errors",
    "export-errors",
    "export error",
)


def detect_scenario(row: dict[str, Any], *, detail_text: str = "") -> str:
    """Return a scenario id from a sync-health row and optional extra text."""
    blob = " ".join(
        str(row.get(key, "") or "")
        for key in (
            "category",
            "status",
            "details",
            "reason",
            "message",
            "error_type",
            "connector",
            "run_profile",
        )
    ).lower()
    blob = f"{blob} {detail_text.lower()}".strip()

    if any(m in blob for m in DELETION_ACCESS_VIOLATION_MARKERS):
        return "deletion_access_violation"
    if row.get("category") == "PENDING_EXPORTS" or any(m in blob for m in PENDING_EXPORT_MARKERS):
        return "pending_exports"
    if row.get("category") == "RUN_ERRORS" or any(m in blob for m in RUN_EXPORT_ERROR_MARKERS):
        return "run_export_errors"
    if row.get("category") == "ACCOUNT_ERRORS":
        return "account_provisioning_error"
    return "unknown"


def _disabled_ou_suffixes(config: dict[str, Any]) -> list[str]:
    suffixes: list[str] = []
    audit = config.get("ad_audit") or {}
    disabled = (audit.get("disabled_ou") or "").strip()
    if disabled:
        suffixes.append(disabled.lower())
    for ou in audit.get("disabled_ous") or []:
        text = str(ou or "").strip()
        if text:
            suffixes.append(text.lower())
    return suffixes


def _is_in_disabled_ou(dn: str, config: dict[str, Any]) -> bool:
    lowered = (dn or "").lower()
    if not lowered:
        return False
    return any(lowered.endswith(suffix) for suffix in _disabled_ou_suffixes(config))


def _object_ready(answers: dict[str, Any], context: dict[str, Any]) -> bool:
    """True once the operator has identified an object for guided repair."""
    if answers.get("has_object_id") == "no":
        return False
    if answers.get("object_confirmed"):
        return True
    if str(answers.get("object_lookup") or "").strip():
        return True
    return False


def _object_level_scenario(context: dict[str, Any], row: dict[str, Any]) -> str:
    """Pick the object playbook after a connector RUN_ERRORS row names a target."""
    detail = " ".join(
        str(value or "")
        for value in (
            context.get("error_detail"),
            row.get("details"),
            row.get("reason"),
            row.get("message"),
        )
    )
    lowered = detail.lower()
    if any(marker in lowered for marker in DELETION_ACCESS_VIOLATION_MARKERS):
        return "deletion_access_violation"
    cloud = context.get("cloud")
    if isinstance(cloud, dict):
        if cloud.get("on_premises_sync_enabled") is False and context.get("cloud_id"):
            return "deletion_access_violation"
    return "deletion_access_violation"


def effective_scenario(
    scenario: str,
    context: dict[str, Any],
    answers: dict[str, Any],
    *,
    row: dict[str, Any],
) -> str:
    """Scenario used for questions and plans — may advance past connector-wide triage."""
    if scenario != "run_export_errors":
        return scenario
    if not _object_ready(answers, context):
        return scenario
    return _object_level_scenario(context, row)


def build_questions(scenario: str, context: dict[str, Any]) -> list[RemediationQuestion]:
    """Return operator questions for *scenario* given enriched *context*."""
    if scenario == "pending_exports":
        return [
            RemediationQuestion(
                id="confirm_exports",
                prompt="Confirm the pending exports on this connector?",
                question_type="confirm",
                help_text=(
                    "This acknowledges AD Connect's staged deletions/updates so the "
                    "next cycle can proceed. Safe when you have reviewed what is pending."
                ),
            ),
        ]

    if scenario == "run_export_errors":
        questions = [
            RemediationQuestion(
                id="has_object_id",
                prompt="Do you have an Entra object ID or on-prem DN for a failing object?",
                question_type="choice",
                choices=(
                    {"value": "yes", "label": "Yes — I can identify at least one object"},
                    {"value": "no", "label": "No — connector-wide error only"},
                ),
                help_text=(
                    "Export errors are often per-object (e.g. deletion access violation). "
                    "Identifying one object unlocks a guided repair."
                ),
            ),
        ]
        if context.get("cloud_id") or context.get("distinguished_name"):
            questions.append(
                RemediationQuestion(
                    id="object_confirmed",
                    prompt="Use the identified object for guided repair?",
                    question_type="confirm",
                    help_text=_object_summary(context),
                ),
            )
        else:
            questions.append(
                RemediationQuestion(
                    id="object_lookup",
                    prompt="Paste an Entra object ID (GUID) or on-prem distinguished name",
                    question_type="text",
                    show_when={"has_object_id": "yes"},
                ),
            )
        return questions

    if scenario == "deletion_access_violation":
        return [
            RemediationQuestion(
                id="should_exist",
                prompt="Should this account continue to exist?",
                question_type="choice",
                choices=(
                    {"value": "yes", "label": "Yes — keep the person (on-prem and/or cloud)"},
                    {"value": "no", "label": "No — the deletion was intentional"},
                    {"value": "unsure", "label": "Unsure — show me what Warden found"},
                ),
                help_text=_object_summary(context),
            ),
            RemediationQuestion(
                id="onprem_intent",
                prompt="Should the on-prem account stay disabled (e.g. DISABLED OU for license retention)?",
                question_type="choice",
                choices=(
                    {"value": "stay_disabled", "label": "Yes — stay disabled on-prem; fix cloud sync only"},
                    {"value": "re_enable", "label": "No — re-enable on-prem and restore normal sync"},
                ),
                show_when={"should_exist": "yes"},
                help_text=(
                    "Some accounts are intentionally disabled in OU=DISABLED to hold an M365 "
                    "license. Re-enabling on-prem without a plan can relink Entra unexpectedly."
                ),
            ),
            RemediationQuestion(
                id="mailbox_ok",
                prompt=(
                    "Soft-deleting the Entra object clears the violation; the mailbox "
                    "stays in the recycle bin ~30 days. Proceed?"
                ),
                question_type="confirm",
                show_when={"should_exist": "yes"},
                help_text=(
                    "Do not restore from the Entra recycle bin before AD Connect confirms "
                    "the deletion. Warden will soft-delete the live cloud object, not purge it."
                ),
            ),
        ]

    if scenario == "account_provisioning_error":
        return [
            RemediationQuestion(
                id="proxy_heal",
                prompt="Try proxy-address heal on this account?",
                question_type="confirm",
                help_text="Fixes smtp/SMTP drift that blocks export when that is the root cause.",
            ),
        ]

    return [
        RemediationQuestion(
            id="describe",
            prompt="Describe what you want to achieve for this finding",
            question_type="text",
            required=False,
        ),
    ]


def _object_summary(context: dict[str, Any]) -> str:
    parts: list[str] = []
    if context.get("display_name"):
        parts.append(str(context["display_name"]))
    if context.get("user_principal_name"):
        parts.append(str(context["user_principal_name"]))
    if context.get("distinguished_name"):
        parts.append(f"DN: {context['distinguished_name']}")
    if context.get("cloud_id"):
        parts.append(f"Entra ID: {context['cloud_id']}")
    on_prem = context.get("on_premises")
    if isinstance(on_prem, dict):
        if on_prem.get("enabled") is False:
            parts.append("on-prem: disabled")
        if on_prem.get("in_disabled_ou"):
            parts.append("in DISABLED OU")
    cloud = context.get("cloud")
    if isinstance(cloud, dict):
        if cloud.get("account_enabled") is False:
            parts.append("Entra: disabled")
        if cloud.get("on_premises_sync_enabled") is False:
            parts.append("Entra: not sync-linked")
    return " · ".join(parts) if parts else "No object context yet — paste an ID or DN."


def _visible_questions(
    questions: list[RemediationQuestion],
    answers: dict[str, Any],
) -> list[RemediationQuestion]:
    visible: list[RemediationQuestion] = []
    for question in questions:
        if question.show_when:
            if not all(answers.get(k) == v for k, v in question.show_when.items()):
                continue
        visible.append(question)
    return visible


def questions_complete(
    questions: list[RemediationQuestion],
    answers: dict[str, Any],
) -> bool:
    for question in _visible_questions(questions, answers):
        if not question.required:
            continue
        value = answers.get(question.id)
        if value is None or (isinstance(value, str) and not value.strip()):
            return False
    return True


def build_plan(
    scenario: str,
    context: dict[str, Any],
    answers: dict[str, Any],
    *,
    row: dict[str, Any],
) -> RemediationPlan:
    """Build an ordered repair plan from scenario, context, and operator answers."""
    connector = (row.get("connector") or context.get("connector") or "").strip()

    if scenario == "pending_exports":
        if answers.get("confirm_exports") in (True, "true", "yes"):
            return RemediationPlan(
                scenario=scenario,
                summary="Confirm pending exports on the connector, then run a delta sync.",
                one_click=True,
                one_click_action="confirm_pending_exports",
                steps=[
                    RemediationStep(
                        id="confirm_exports",
                        kind="warden_heal",
                        title="Confirm pending exports",
                        detail=f"Acknowledge staged changes on {connector or 'the connector'}.",
                        automatic=True,
                        heal_action="confirm_pending_exports",
                        heal_connector=connector or None,
                        order=1,
                    ),
                    RemediationStep(
                        id="delta_sync",
                        kind="warden_adsync",
                        title="Run delta sync",
                        detail="Start a delta cycle so confirmed changes apply in Entra.",
                        automatic=True,
                        adsync_policy="delta",
                        order=2,
                    ),
                ],
            )
        return RemediationPlan(
            scenario=scenario,
            summary="Confirm when you are ready to acknowledge pending exports.",
            steps=[],
        )

    if scenario == "run_export_errors":
        if answers.get("has_object_id") == "no":
            return RemediationPlan(
                scenario=scenario,
                summary=(
                    "Connector-wide export errors — review AD Connect run step details, "
                    "then identify a failing object ID for guided repair."
                ),
                steps=[
                    RemediationStep(
                        id="review_runs",
                        kind="manual",
                        title="Review export run step errors",
                        detail=(
                            "In AD Connect Synchronization Service Manager, open the latest "
                            "Export run on each connector and note object IDs from error rows."
                        ),
                        automatic=False,
                        order=1,
                    ),
                ],
            )
        if not _object_ready(answers, context):
            return RemediationPlan(
                scenario=scenario,
                summary="Identify a failing object to unlock the guided repair.",
                steps=[],
            )
        nested = _object_level_scenario(context, row)
        return build_plan(nested, context, answers, row=row)

    if scenario == "deletion_access_violation":
        should_exist = answers.get("should_exist")
        if should_exist == "unsure":
            return RemediationPlan(
                scenario=scenario,
                summary="Review the gathered context, then answer whether the account should exist.",
                steps=[
                    RemediationStep(
                        id="review_context",
                        kind="manual",
                        title="Review account context",
                        detail=_object_summary(context),
                        automatic=False,
                        order=1,
                    ),
                ],
            )
        if should_exist == "no":
            return RemediationPlan(
                scenario=scenario,
                summary="Deletion was intentional — soft-delete Entra again and let sync confirm.",
                one_click=True,
                one_click_action="cloud_soft_delete_then_confirm",
                steps=_deletion_intentional_steps(context, connector),
            )
        onprem_intent = answers.get("onprem_intent")
        if onprem_intent == "stay_disabled" and answers.get("mailbox_ok"):
            return RemediationPlan(
                scenario=scenario,
                summary=(
                    "Keep on-prem disabled; clear Entra deletion violation, confirm exports, "
                    "resync — mailbox preserved in soft-delete window."
                ),
                steps=_license_retention_steps(context, connector),
            )
        if onprem_intent == "re_enable":
            return RemediationPlan(
                scenario=scenario,
                summary="Re-enable on-prem, clear cloud violation, confirm exports, and resync.",
                steps=_re_enable_steps(context, connector),
            )
        return RemediationPlan(
            scenario=scenario,
            summary="Answer the remaining questions to build a repair sequence.",
            steps=[],
        )

    if scenario == "account_provisioning_error":
        if answers.get("proxy_heal"):
            dn = (context.get("distinguished_name") or row.get("distinguished_name") or "").strip()
            return RemediationPlan(
                scenario=scenario,
                summary="Heal proxy addresses, then run a delta sync.",
                steps=[
                    RemediationStep(
                        id="proxy_heal",
                        kind="warden_proxy_heal",
                        title="Heal proxy addresses",
                        detail=dn or "Selected account",
                        automatic=True,
                        order=1,
                    ),
                    RemediationStep(
                        id="delta_sync",
                        kind="warden_adsync",
                        title="Run delta sync",
                        detail="Export healed proxies to Entra.",
                        automatic=True,
                        adsync_policy="delta",
                        order=2,
                    ),
                ],
            )

    return RemediationPlan(
        scenario=scenario,
        summary="No automated playbook for this finding yet.",
        steps=[
            RemediationStep(
                id="manual",
                kind="manual",
                title="Manual investigation",
                detail=row.get("details") or row.get("reason") or "See sync health details.",
                automatic=False,
                order=1,
            ),
        ],
    )


def _deletion_intentional_steps(context: dict[str, Any], connector: str) -> list[RemediationStep]:
    cloud_id = (context.get("cloud_id") or "").strip()
    return [
        RemediationStep(
            id="soft_delete_entra",
            kind="warden_cloud_soft_delete",
            title="Soft-delete Entra object",
            detail=cloud_id or "Cloud object from context",
            automatic=True,
            requires_confirmation=True,
            order=1,
        ),
        RemediationStep(
            id="confirm_exports",
            kind="warden_heal",
            title="Confirm pending exports",
            detail="Let AD Connect complete the deletion export.",
            automatic=True,
            heal_action="confirm_pending_exports",
            heal_connector=connector or None,
            order=2,
        ),
        RemediationStep(
            id="delta_sync",
            kind="warden_adsync",
            title="Run delta sync",
            detail="Apply confirmed deletion to Entra.",
            automatic=True,
            adsync_policy="delta",
            order=3,
        ),
    ]


def _license_retention_steps(context: dict[str, Any], connector: str) -> list[RemediationStep]:
    steps: list[RemediationStep] = [
        RemediationStep(
            id="verify_mailbox",
            kind="manual",
            title="Verify mailbox (optional)",
            detail=(
                "In Exchange admin center, confirm the mailbox still exists for "
                f"{context.get('user_principal_name') or context.get('display_name') or 'this user'}."
            ),
            automatic=False,
            order=1,
        ),
        RemediationStep(
            id="soft_delete_entra",
            kind="warden_cloud_soft_delete",
            title="Soft-delete Entra object (clear violation)",
            detail=(
                "Removes the prematurely restored cloud object. Do not purge — mailbox "
                "recovery depends on the soft-delete window."
            ),
            automatic=True,
            requires_confirmation=True,
            order=2,
        ),
        RemediationStep(
            id="confirm_exports",
            kind="warden_heal",
            title="Confirm pending exports",
            detail="Acknowledge AD Connect staged changes on the connector.",
            automatic=True,
            heal_action="confirm_pending_exports",
            heal_connector=connector or None,
            order=3,
        ),
        RemediationStep(
            id="delta_sync",
            kind="warden_adsync",
            title="Run delta sync",
            detail="Re-export on-prem disabled account; Entra should relink disabled.",
            automatic=True,
            adsync_policy="delta",
            order=4,
        ),
        RemediationStep(
            id="verify_state",
            kind="manual",
            title="Verify final state",
            detail=(
                "Entra: account disabled, sync-linked, license retained. "
                "On-prem: still disabled in DISABLED OU."
            ),
            automatic=False,
            order=5,
        ),
    ]
    if context.get("cloud", {}).get("on_premises_sync_enabled") is False and context.get("distinguished_name"):
        steps.insert(
            3,
            RemediationStep(
                id="link_sync",
                kind="warden_link_sync",
                title="Link sync anchor (if still unlinked after sync)",
                detail="Only if delta sync does not restore onPremisesSyncEnabled.",
                automatic=False,
                order=35,
            ),
        )
    return steps


def _re_enable_steps(context: dict[str, Any], connector: str) -> list[RemediationStep]:
    return [
        RemediationStep(
            id="enable_onprem",
            kind="manual",
            title="Re-enable on-prem account",
            detail=(
                "Use Users → Lifecycle to enable and move out of DISABLED OU if needed. "
                f"DN: {context.get('distinguished_name') or '(lookup required)'}"
            ),
            automatic=False,
            order=1,
        ),
        *_deletion_intentional_steps(context, connector)[0:1],
        *_deletion_intentional_steps(context, connector)[1:],
    ]


def plan_to_dict(plan: RemediationPlan) -> dict[str, Any]:
    return {
        "scenario": plan.scenario,
        "summary": plan.summary,
        "one_click": plan.one_click,
        "one_click_action": plan.one_click_action,
        "steps": [
            {
                "id": step.id,
                "kind": step.kind,
                "title": step.title,
                "detail": step.detail,
                "automatic": step.automatic,
                "heal_action": step.heal_action,
                "heal_connector": step.heal_connector,
                "adsync_policy": step.adsync_policy,
                "requires_confirmation": step.requires_confirmation,
                "order": step.order,
            }
            for step in sorted(plan.steps, key=lambda s: s.order)
        ],
    }


def question_to_dict(question: RemediationQuestion) -> dict[str, Any]:
    return {
        "id": question.id,
        "prompt": question.prompt,
        "type": question.question_type,
        "choices": list(question.choices),
        "help_text": question.help_text,
        "required": question.required,
        "show_when": question.show_when,
    }
