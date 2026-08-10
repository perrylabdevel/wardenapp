"""Orchestrate guided sync remediation — enrich context, plan, execute steps."""

from __future__ import annotations

import re
from typing import Any

from app.ad.client import ADClient
from app.services.base import ConfigBackedService
from app.transform.sync_remediation import (
    build_plan,
    build_questions,
    detect_scenario,
    effective_scenario,
    plan_to_dict,
    question_to_dict,
    questions_complete,
)

_GUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


class SyncRemediationService(ConfigBackedService):
    def analyze(
        self,
        row: dict[str, Any],
        *,
        object_lookup: str = "",
    ) -> dict[str, Any]:
        """Detect scenario, enrich with AD/Entra context, return initial questions."""
        self.reload_config()
        lookup = (object_lookup or row.get("cloud_id") or row.get("distinguished_name") or "").strip()
        context = self._enrich_context(row, lookup)
        detail_text = " ".join(
            str(row.get(key) or "")
            for key in ("details", "reason", "error_detail", "message")
        )
        scenario = detect_scenario(row, detail_text=detail_text)
        if scenario == "account_provisioning_error":
            blob = detail_text.lower()
            if any(
                marker in blob
                for marker in (
                    "deletion access violation",
                    "recovered from the recycle bin",
                    "recovered from recycle bin",
                )
            ):
                scenario = "deletion_access_violation"
        questions = build_questions(scenario, context)
        return {
            "scenario": scenario,
            "effective_scenario": scenario,
            "context": context,
            "questions": [question_to_dict(q) for q in questions],
            "answers": {},
            "plan": None,
            "ready": False,
        }

    def plan(
        self,
        row: dict[str, Any],
        *,
        answers: dict[str, Any] | None = None,
        object_lookup: str = "",
    ) -> dict[str, Any]:
        """Return questions and a repair plan once answers are sufficient."""
        self.reload_config()
        answers = dict(answers or {})
        lookup = (
            answers.get("object_lookup")
            or object_lookup
            or row.get("cloud_id")
            or row.get("distinguished_name")
            or ""
        ).strip()
        context = self._enrich_context(row, str(lookup))
        detail_text = " ".join(
            str(row.get(key) or "")
            for key in ("details", "reason", "error_detail", "message")
        )
        scenario = detect_scenario(row, detail_text=detail_text)
        if scenario == "account_provisioning_error":
            blob = detail_text.lower()
            if any(
                marker in blob
                for marker in (
                    "deletion access violation",
                    "recovered from the recycle bin",
                    "recovered from recycle bin",
                )
            ):
                scenario = "deletion_access_violation"
        active = effective_scenario(scenario, context, answers, row=row)
        questions = build_questions(active, context)
        ready = questions_complete(questions, answers)
        plan_dict = None
        if ready:
            plan_dict = plan_to_dict(build_plan(active, context, answers, row=row))
        return {
            "scenario": scenario,
            "effective_scenario": active,
            "context": context,
            "questions": [question_to_dict(q) for q in questions],
            "answers": answers,
            "plan": plan_dict,
            "ready": ready,
        }

    def execute_step(
        self,
        row: dict[str, Any],
        *,
        step_id: str,
        answers: dict[str, Any] | None = None,
        dry_run: bool = False,
        object_lookup: str = "",
    ) -> dict[str, Any]:
        """Run one automatic step from the current plan."""
        self.reload_config()
        planned = self.plan(row, answers=answers, object_lookup=object_lookup)
        if not planned.get("ready") or not planned.get("plan"):
            raise ValueError("Answer the guided questions before running a repair step.")
        steps = planned["plan"].get("steps") or []
        step = next((item for item in steps if item.get("id") == step_id), None)
        if step is None:
            raise ValueError(f"Step '{step_id}' is not in the current plan.")
        if not step.get("automatic"):
            raise ValueError(f"Step '{step_id}' is manual — follow the instructions in the UI.")
        kind = step.get("kind")
        context = planned.get("context") or {}

        if kind == "warden_heal":
            from app.services.sync_health_service import SyncHealthService

            action = str(step.get("heal_action") or "").strip()
            heal_row = dict(row)
            connector = step.get("heal_connector") or row.get("connector")
            if connector:
                heal_row["connector"] = connector
            job = SyncHealthService().heal(action, [heal_row], dry_run=dry_run)
            return {"status": "ok", "job_id": job.job_id, "step_id": step_id, "kind": kind}

        if kind == "warden_cloud_soft_delete":
            from app.services.cloud_remediation_service import CloudRemediationService

            cloud_id = (context.get("cloud_id") or row.get("cloud_id") or "").strip()
            if not cloud_id:
                raise ValueError("No Entra object ID in context — paste a cloud ID or DN first.")
            action_row = {
                "action": "DELETE",
                "cloud_id": cloud_id,
                "display_name": context.get("display_name") or row.get("display_name") or "",
                "mail": context.get("mail") or row.get("mail") or "",
                "user_principal_name": context.get("user_principal_name")
                or row.get("user_principal_name")
                or "",
                "distinguished_name": context.get("distinguished_name")
                or row.get("distinguished_name")
                or "",
            }
            job = CloudRemediationService().execute([action_row], dry_run=dry_run)
            return {"status": "ok", "job_id": job.job_id, "step_id": step_id, "kind": kind}

        if kind == "warden_adsync":
            from app.ad.sync import SyncPolicyType
            from app.services.import_service import ImportService

            policy = str(step.get("adsync_policy") or "delta").strip().lower()
            try:
                policy_type = SyncPolicyType(policy)
            except ValueError as exc:
                raise ValueError(f"Unknown sync policy '{policy}'.") from exc
            result = ImportService().run_adsync(policy_type=policy_type)
            return {"status": "ok", "step_id": step_id, "kind": kind, "adsync": result}

        if kind == "warden_proxy_heal":
            from app.services.user_editor_service import UserEditorService

            dn = (
                context.get("distinguished_name") or row.get("distinguished_name") or ""
            ).strip()
            if not dn:
                raise ValueError("Proxy heal needs an on-prem distinguished name.")
            job = UserEditorService().bulk_heal_proxies([dn], dry_run=dry_run)
            return {"status": "ok", "job_id": job.job_id, "step_id": step_id, "kind": kind}

        if kind == "warden_link_sync":
            raise ValueError(
                "Sync anchor linking is not automated here — use Users → Cloud → Link to AD "
                "when delta sync does not restore the link."
            )

        raise ValueError(f"Step kind '{kind}' cannot be executed.")

    def execute_one_click(
        self,
        row: dict[str, Any],
        *,
        answers: dict[str, Any] | None = None,
        dry_run: bool = False,
        object_lookup: str = "",
    ) -> dict[str, Any]:
        """Run every automatic step in plan order."""
        planned = self.plan(row, answers=answers, object_lookup=object_lookup)
        if not planned.get("ready") or not planned.get("plan"):
            raise ValueError("Plan is not ready — complete the guided questions first.")
        results: list[dict[str, Any]] = []
        for step in planned["plan"].get("steps") or []:
            if not step.get("automatic"):
                results.append(
                    {
                        "step_id": step.get("id"),
                        "status": "skipped",
                        "reason": "manual",
                    },
                )
                continue
            result = self.execute_step(
                row,
                step_id=str(step.get("id")),
                answers=answers,
                dry_run=dry_run,
                object_lookup=object_lookup,
            )
            results.append(result)
        return {"status": "ok", "results": results}

    # ------------------------------------------------------------------ enrich

    def _enrich_context(self, row: dict[str, Any], lookup: str) -> dict[str, Any]:
        context: dict[str, Any] = {
            "connector": row.get("connector"),
            "display_name": row.get("display_name"),
            "user_principal_name": row.get("user_principal_name") or row.get("mail"),
            "mail": row.get("mail"),
            "cloud_id": row.get("cloud_id"),
            "distinguished_name": row.get("distinguished_name"),
            "error_detail": row.get("details") or row.get("reason"),
        }
        if lookup:
            self._apply_lookup(context, lookup)
        if context.get("distinguished_name"):
            self._apply_on_prem(context, str(context["distinguished_name"]))
        elif context.get("user_principal_name") or context.get("mail"):
            self._try_resolve_dn(context)
        if context.get("cloud_id"):
            self._apply_cloud(context, str(context["cloud_id"]))
        elif context.get("distinguished_name"):
            self._try_resolve_cloud_id(context)
        return context

    def _apply_lookup(self, context: dict[str, Any], lookup: str) -> None:
        text = lookup.strip()
        if _GUID_RE.match(text):
            context["cloud_id"] = text.lower()
            return
        if text.upper().startswith("CN=") or ",DC=" in text.upper():
            context["distinguished_name"] = text
            return
        if "@" in text:
            context["user_principal_name"] = text
            return
        context["object_hint"] = text

    def _apply_on_prem(self, context: dict[str, Any], dn: str) -> None:
        try:
            with self._ad_client() as client:
                detail = client.get_user_detail(dn)
        except Exception as exc:
            context["on_premises"] = {"lookup_error": str(exc)}
            return
        enabled = detail.get("enabled")
        if enabled is None and detail.get("user_account_control") is not None:
            enabled = not bool(int(detail["user_account_control"]) & 2)
        in_disabled = self._is_disabled_ou(dn)
        context.update(
            {
                "display_name": context.get("display_name") or detail.get("display_name"),
                "user_principal_name": context.get("user_principal_name")
                or detail.get("user_principal_name"),
                "mail": context.get("mail") or detail.get("mail"),
                "sam_account_name": detail.get("sam_account_name"),
                "distinguished_name": dn,
                "on_premises": {
                    "enabled": enabled,
                    "in_disabled_ou": in_disabled,
                    "user_account_control": detail.get("user_account_control"),
                },
            },
        )

    def _try_resolve_dn(self, context: dict[str, Any]) -> None:
        query = (context.get("user_principal_name") or context.get("mail") or "").strip()
        if not query:
            return
        try:
            with self._ad_client() as client:
                matches = client.search_users(query, limit=3)
        except Exception:
            return
        if len(matches) == 1:
            dn = str(matches[0].get("distinguished_name") or "").strip()
            if dn:
                self._apply_on_prem(context, dn)

    def _apply_cloud(self, context: dict[str, Any], cloud_id: str) -> None:
        graph = self._graph_client(required=False)
        if graph is None:
            context["cloud"] = {"lookup_error": "Graph is not configured."}
            return
        try:
            user = graph.get_user_by_id(cloud_id)
        except Exception as exc:
            context["cloud"] = {"lookup_error": str(exc)}
            return
        if not user:
            context["cloud"] = {"lookup_error": "Entra object not found."}
            return
        context.update(
            {
                "cloud_id": cloud_id,
                "display_name": context.get("display_name") or user.get("displayName"),
                "user_principal_name": context.get("user_principal_name")
                or user.get("userPrincipalName"),
                "mail": context.get("mail") or user.get("mail"),
                "distinguished_name": context.get("distinguished_name")
                or user.get("onPremisesDistinguishedName"),
                "cloud": {
                    "account_enabled": user.get("accountEnabled"),
                    "on_premises_sync_enabled": user.get("onPremisesSyncEnabled"),
                    "soft_deleted": False,
                },
            },
        )

    def _try_resolve_cloud_id(self, context: dict[str, Any]) -> None:
        graph = self._graph_client(required=False)
        upn = (context.get("user_principal_name") or context.get("mail") or "").strip()
        if graph is None or not upn:
            return
        try:
            user = graph.get_user_by_identity(upn=upn)
        except Exception:
            return
        if user and user.get("id"):
            self._apply_cloud(context, str(user["id"]))

    def _is_disabled_ou(self, dn: str) -> bool:
        audit = self.config.get("ad_audit") or {}
        suffixes: list[str] = []
        disabled = (audit.get("disabled_ou") or "").strip()
        if disabled:
            suffixes.append(disabled.lower())
        for ou in audit.get("disabled_ous") or []:
            text = str(ou or "").strip()
            if text:
                suffixes.append(text.lower())
        lowered = dn.lower()
        return any(lowered.endswith(suffix) for suffix in suffixes)
