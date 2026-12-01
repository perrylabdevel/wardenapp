from __future__ import annotations

import hashlib
import ipaddress
import re
import ssl
import threading
import time
import uuid
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from ldap3 import ALL, AUTO_BIND_TLS_BEFORE_BIND, MODIFY_REPLACE, Connection, Server, Tls
from ldap3.core.exceptions import (
    LDAPAttributeError,
    LDAPEntryAlreadyExistsResult,
    LDAPException,
    LDAPInvalidCredentialsResult,
    LDAPNoSuchObjectResult,
    LDAPOperationResult,
)
from ldap3.protocol.rfc4512 import AttributeTypeInfo

from app.ad.user_record import (
    ACCOUNT_DISABLED_FLAG,
    ADUserRecord,
    build_unique_cn_candidates,
    is_account_enabled,
    is_under_ou,
    ou_from_dn,
    parse_cn_from_dn,
    parse_last_logon,
    parse_when_created,
    format_pwd_last_set,
)


def build_create_user_attributes(
    *,
    cn: str,
    sam_account_name: str,
    user_principal_name: str,
    given_name: str,
    surname: str,
    display_name: str,
    mail: str,
    extension_attribute1: str,
    extension_attribute2: str = "",
    extension_attribute3: str,
    extension_attribute9: str,
    user_account_control: int,
) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "objectClass": ["top", "person", "organizationalPerson", "user"],
        "cn": cn,
        "sAMAccountName": sam_account_name,
        "userPrincipalName": user_principal_name,
        "givenName": given_name,
        "sn": surname,
        "displayName": display_name,
        "name": display_name,
        "mail": mail,
        "userAccountControl": user_account_control,
    }
    if extension_attribute1:
        attributes["extensionAttribute1"] = extension_attribute1
    if extension_attribute2:
        attributes["extensionAttribute2"] = extension_attribute2
    if extension_attribute3:
        attributes["extensionAttribute3"] = extension_attribute3
    if extension_attribute9:
        attributes["extensionAttribute9"] = extension_attribute9
    return attributes


@dataclass
class ADServerConfig:
    host: str
    ip: str | None = None


@dataclass
class ADConfig:
    domain: str
    base_dn: str
    servers: list[ADServerConfig]
    use_ssl: bool = True
    port: int = 636
    fallback_port: int = 389
    connect_timeout: int = 10
    #: Simple bind over plain LDAP sends the bind password unencrypted. Off
    #: unless an install explicitly needs it; StartTLS on 389 is tried instead.
    allow_plaintext_bind: bool = False
    #: Verify each domain controller's certificate: the chain against the
    #: trusted CAs and the name against the DC's configured hostname. Without
    #: it, LDAPS and StartTLS encrypt but do not authenticate the server, so
    #: anyone who can intercept traffic to a DC can present any certificate
    #: and read the bind account's password. Off until the CA is in place.
    tls_verify: bool = False
    #: The enterprise root CA (PEM or DER .cer). Empty uses the machine's trust
    #: store — on a domain-joined Windows server that usually already holds
    #: the enterprise root, pushed by Group Policy.
    tls_ca_file: str = ""


@dataclass
class ADUserSummary:
    dn: str
    sam_account_name: str
    user_principal_name: str
    mail: str
    extension_attribute3: str
    given_name: str = ""
    surname: str = ""
    display_name: str = ""
    extension_attribute1: str = ""
    extension_attribute2: str = ""
    extension_attribute4: str = ""
    extension_attribute9: str = ""
    enabled: bool = True
    when_changed: str = ""


USER_LOOKUP_ATTRS = [
    "distinguishedName",
    "sAMAccountName",
    "userPrincipalName",
    "mail",
    "extensionAttribute3",
    "extensionAttribute9",
    "extensionAttribute1",
    # _entry_to_summary has always read extensionAttribute2, but it was missing
    # from this list, so the value was silently always "".
    "extensionAttribute2",
    # Licensing marker. Deliberately not one of the four above: those already
    # mean something (user type, staff mark, campus ID, UCID), and a licence
    # decision must not rewrite an identity fact. See GROUP_RULE_* in
    # app/transform/license_roster.py.
    "extensionAttribute4",
    "givenName",
    "sn",
    "displayName",
    # Not shown to operators directly; these decide which account wins when a
    # lookup returns more than one match. See rank_ad_candidates.
    "userAccountControl",
    "whenChanged",
]


def rank_ad_candidates(
    candidates: list[ADUserSummary],
    *,
    deprioritize_ous: list[str] | None = None,
) -> list[ADUserSummary]:
    """Order lookup matches best-first.

    A subtree search on extensionAttribute3 or mail can return several accounts
    — the same campus ID left behind on a disabled object, a stale duplicate in
    an excluded OU. Taking entries[0] made the winner depend on whichever DC
    answered, so two preview runs could disagree. This makes the choice explicit
    and stable.

    Accounts under `deprioritize_ous` sort last but are never dropped: if the
    only match is in an excluded OU, the caller still needs to see it, or it
    plans a CREATE that collides on sAMAccountName or mail at write time.
    """
    ous = [ou.strip() for ou in (deprioritize_ous or []) if ou.strip()]

    def tier(candidate: ADUserSummary) -> tuple[int, int]:
        excluded = any(is_under_ou(candidate.dn, ou) for ou in ous)
        return (1 if excluded else 0, 0 if candidate.enabled else 1)

    # Stable sorts compose, so these run least- to most-significant.
    ranked = sorted(candidates, key=lambda c: c.dn.lower())
    ranked.sort(key=lambda c: c.when_changed, reverse=True)
    ranked.sort(key=tier)
    return ranked


USER_DETAIL_ATTRS = [
    *USER_LOOKUP_ATTRS,
    "proxyAddresses",
    "whenCreated",
    "whenChanged",
    "userAccountControl",
    "objectGUID",
    # AD Connect's source anchor once an object has synced; the cloud check
    # compares it against Entra's onPremisesImmutableId.
    "mS-DS-ConsistencyGuid",
    "c",
    "msNPAllowDialin",
    "lastLogonTimestamp",
    "pwdLastSet",
]


#: What Active Directory's error codes mean, in the words of someone who has to
#: fix them. AD reports a refusal as `unwillingToPerform` and buries the reason
#: in an eight-digit hex code inside the message — `0000052D` and the rest — so
#: without this an operator sees "LDAPUnwillingToPerformResult - 53" and has to
#: go and look the number up.
AD_ERROR_HINTS: dict[str, str] = {
    "525": "the account does not exist",
    "52D": (
        "the password was refused by the domain password policy. Warden builds an "
        "account's first password as {ID}@{FirstInitial}{LastInitial}, so check the "
        "ID first, in this order: (1) does it contain the person's own name? "
        "complexity refuses any password holding the sAMAccountName or a 3+ "
        "character piece of the display name, so an ID like VENDOR:hailey.estrada "
        "can never work; (2) is it short enough to put the password under the "
        "minimum length; (3) does a fine-grained password policy on the target OU "
        "raise that minimum above the domain default"
    ),
    "52E": "the bind credentials are wrong — check AD_BIND_USER and AD_BIND_PASSWORD in .env",
    "530": "the bind account may not sign in at this time of day",
    "531": "the bind account may not sign in from this host",
    "532": "the bind account's password has expired",
    "533": "the bind account is disabled",
    "701": "the bind account has expired",
    "773": "the bind account must change its password before it can be used",
    "775": "the account is locked out",
}

#: AD writes the code two ways, and both turn up in practice.
#:
#: A refused *modify* leads with it:
#:   `0000052D: SvcErr: DSID-031A126C, problem 5003 (WILL_NOT_PERFORM), data 0`
#: A refused *bind* hides it at the end instead:
#:   `80090308: LdapErr: DSID-0C09042A, comment: AcceptSecurityContext error, data 52e, v1db1`
#:
#: Order matters. The modify form ends in a literal `data 0`, so reading `data`
#: first would throw away the real code and answer with nothing.
_AD_ERROR_CODES = (
    re.compile(r"\b0000([0-9A-F]{4})\b", re.IGNORECASE),
    re.compile(r"\bdata\s+([0-9A-F]{1,4})\b", re.IGNORECASE),
)


def explain_ldap_failure(step: str, message: str) -> str:
    """Turn an LDAP refusal into a sentence that names the fix.

    Keeps the original text on the end rather than replacing it: the hint is a
    reading of the error, and the error itself is what gets pasted into a search
    or a ticket when the reading turns out to be wrong.
    """
    # `str()` rather than trusting the caller: this reads whatever ldap3 or a
    # connection result happened to hold, and a non-string there should degrade
    # to a slightly ugly message rather than a TypeError on the error path.
    text = str(message or "").strip() or "unknown error"

    hint = ""
    for pattern in _AD_ERROR_CODES:
        match = pattern.search(text)
        if not match:
            continue
        hint = AD_ERROR_HINTS.get(match.group(1).lstrip("0").upper() or "0", "")
        if hint:
            break

    if not hint and "insufficientAccessRights" in text:
        hint = (
            "the bind account lacks the rights this change needs on that object — "
            "for a password that is 'Reset Password' on the target OU"
        )

    return f"{step}: {hint} ({text})" if hint else f"{step}: {text}"


#: A bind the directory refused *because of the account*, as opposed to a DC
#: that could not be reached. Every one of these is counted against the account
#: by AD's lockout policy, so none of them may be retried on another host.
_CREDENTIAL_FAILURE = re.compile(
    r"invalidCredentials|\bdata\s+(52e|530|531|532|533|701|773|775)\b", re.IGNORECASE
)

#: How long a refused password is left alone before Warden tries it again.
#: Longer than a typical lockout observation window, so an open browser tab
#: re-polling every few seconds cannot rack up bad attempts on its own.
BIND_REFUSED_COOLDOWN_SECONDS = 900

_refused_binds: dict[str, tuple[float, str]] = {}
_refused_lock = threading.Lock()


def _bind_key(user: str, password: str) -> str:
    # Keyed on the password too, so correcting .env is tried at once rather than
    # waiting out the cooldown. Only a digest is held, never the password.
    digest = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return f"{user.strip().casefold()}|{digest}"


def is_credential_failure(exc: BaseException) -> bool:
    return isinstance(exc, LDAPInvalidCredentialsResult) or bool(_CREDENTIAL_FAILURE.search(str(exc)))


def clear_refused_binds() -> None:
    with _refused_lock:
        _refused_binds.clear()


class ADCredentialsRejected(ConnectionError):
    """AD refused the bind account itself — wrong password, locked, expired, disabled."""


class ADClient:
    def __init__(
        self,
        config: ADConfig,
        bind_user: str,
        bind_password: str,
        deprioritize_ous: list[str] | None = None,
    ) -> None:
        self.config = config
        self.bind_user = bind_user
        self.bind_password = bind_password
        # OUs the Directory grid hides (ad_audit.exclude_ous). Lookups still see
        # them, they just lose to a live account with the same campus ID.
        self.deprioritize_ous = list(deprioritize_ous or [])
        self._connection: Connection | None = None
        self._connected_host: str | None = None
        self._supports_usage_location: bool | None = None

    def connect(self) -> str:
        """Bind to the first domain controller that answers.

        Unreachable hosts are skipped and the next one tried. A refused
        *password* is not: every DC shares the account's bad-password count, so
        trying the same wrong password on each of three DCs, by name and by IP,
        over LDAPS and then 389, was twelve bad attempts per request — enough to
        lock the bind account on a single page load. One refusal now stops the
        attempt, and the same password is not tried again for
        BIND_REFUSED_COOLDOWN_SECONDS.
        """
        key = _bind_key(self.bind_user or "", self.bind_password or "")
        with _refused_lock:
            refused = _refused_binds.get(key)
        if refused and time.time() < refused[0]:
            until = time.strftime("%H:%M", time.localtime(refused[0]))
            raise ADCredentialsRejected(
                f"Not binding as {self.bind_user}: Active Directory refused this account's password "
                f"recently ({refused[1]}). Warden will not retry it until {until} so it cannot lock "
                "the account. Fix AD_BIND_USER / AD_BIND_PASSWORD in .env (or unlock the account) "
                "and restart Warden to try again sooner."
            )
        last_error: Exception | None = None
        for server_cfg in self.config.servers:
            hosts = [h for h in (server_cfg.host, server_cfg.ip) if h]
            for host in hosts:
                for use_ssl, port, start_tls in self._connection_modes():
                    try:
                        # The certificate must name the configured hostname,
                        # including when the IP fallback is what connected —
                        # that is what lets the fallback survive DNS trouble
                        # without accepting just any certificate at that IP.
                        connection = self._open_connection(
                            host, port, use_ssl, start_tls=start_tls, expected_name=server_cfg.host
                        )
                        self._connection = connection
                        self._connected_host = host
                        with _refused_lock:
                            _refused_binds.pop(key, None)
                        return host
                    except LDAPException as exc:
                        if is_credential_failure(exc):
                            reason = explain_ldap_failure("bind", str(exc))
                            with _refused_lock:
                                _refused_binds[key] = (
                                    time.time() + BIND_REFUSED_COOLDOWN_SECONDS,
                                    reason,
                                )
                            raise ADCredentialsRejected(
                                f"Active Directory refused the bind account {self.bind_user} on {host}: "
                                f"{reason}. Warden stopped after this one attempt and will not retry "
                                "this password for "
                                f"{BIND_REFUSED_COOLDOWN_SECONDS // 60} minutes, so it cannot lock "
                                "the account."
                            ) from exc
                        last_error = exc
        if last_error:
            raise ConnectionError(
                f"Unable to connect to any domain controller: {last_error}{self._tls_hint(last_error)}"
            ) from last_error
        raise ConnectionError("No domain controllers configured")

    def _connection_modes(self) -> list[tuple[bool, int, bool]]:
        """(use_ssl, port, start_tls) in the order to try them.

        Every mode encrypts before the password is sent: LDAPS on `port`, then
        StartTLS on `fallback_port`. The old fallback was a simple bind on plain
        389, which sent the bind account's password across the network in clear
        text whenever LDAPS was unreachable. That now only happens when
        `ad.allow_plaintext_bind: true` says so.
        """
        ldaps = (True, self.config.port, False)
        start_tls = (False, self.config.fallback_port, True)
        modes = [ldaps, start_tls] if self.config.use_ssl else [start_tls, ldaps]
        if self.config.allow_plaintext_bind:
            modes.append((False, self.config.fallback_port, False))
        return modes

    def _tls(self, expected_name: str) -> Tls:
        if not self.config.tls_verify:
            return Tls(validate=ssl.CERT_NONE)
        kwargs: dict[str, Any] = {
            "validate": ssl.CERT_REQUIRED,
            "valid_names": [expected_name] if expected_name else None,
        }
        ca_file = self.config.tls_ca_file
        if ca_file:
            path = Path(ca_file)
            if not path.is_file():
                raise ConnectionError(
                    f"ad.tls.verify is on but ad.tls.ca_file {ca_file} does not exist. Export the "
                    "enterprise root CA (certutil -ca.cert root.cer on the CA) and point ca_file at it, "
                    "or clear ca_file to use this machine's trust store."
                )
            data = path.read_bytes()
            # `certutil -ca.cert` writes DER; an exported .cer may be either.
            if data.lstrip().startswith(b"-----BEGIN"):
                kwargs["ca_certs_file"] = str(path)
            else:
                kwargs["ca_certs_data"] = data
        return Tls(**kwargs)

    def _tls_hint(self, exc: Exception) -> str:
        text = str(exc).lower()
        if not self.config.tls_verify or not any(
            marker in text for marker in ("certificate", "cert_", "ssl", "handshake")
        ):
            return ""
        return (
            " — certificate verification is on (ad.tls.verify): check that the DC's certificate "
            "chains to the CA in ad.tls.ca_file (or the machine's trust store) and names the "
            "host: configured for that DC. Set ad.tls.verify: false to connect unverified meanwhile."
        )

    def _open_connection(
        self, host: str, port: int, use_ssl: bool, *, start_tls: bool = False, expected_name: str = ""
    ) -> Connection:
        tls = self._tls(expected_name or host)
        server = Server(
            host,
            port=port,
            use_ssl=use_ssl,
            get_info=ALL,
            connect_timeout=self.config.connect_timeout,
            tls=tls,
        )
        connection = Connection(
            server,
            user=self.bind_user,
            password=self.bind_password,
            # StartTLS upgrades the connection before the bind sends the password.
            auto_bind=AUTO_BIND_TLS_BEFORE_BIND if start_tls else True,
            raise_exceptions=True,
        )
        self._ensure_schema_attributes(connection)
        return connection

    @staticmethod
    def _ensure_schema_attributes(connection: Connection) -> None:
        """Register attributes missing from ldap3's loaded AD schema."""
        schema = connection.server.schema
        if "usageLocation" not in schema.attribute_types:
            schema.attribute_types["usageLocation"] = AttributeTypeInfo(
                definition=(
                    "( 1.2.840.113556.1.4.296 NAME 'usageLocation' "
                    "SYNTAX '1.3.6.1.4.1.1466.115.121.1.15' SINGLE-VALUE )"
                )
            )

    @property
    def connection(self) -> Connection:
        if self._connection is None:
            self.connect()
        assert self._connection is not None
        return self._connection

    def close(self) -> None:
        if self._connection is not None:
            self._connection.unbind()
            self._connection = None
            self._connected_host = None

    def __enter__(self) -> ADClient:
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def test_connection(self) -> dict[str, Any]:
        host = self.connect()
        info = self.connection.server.info
        naming_contexts = list(info.naming_contexts) if info and info.naming_contexts else []
        return {
            "connected_host": host,
            "base_dn": self.config.base_dn,
            "naming_contexts": naming_contexts,
            "domain": self.config.domain,
        }

    def search_all(self, search_filter: str, attributes: list[str] | None = None) -> list[dict[str, Any]]:
        attrs = attributes or USER_LOOKUP_ATTRS
        self.connection.search(
            search_base=self.config.base_dn,
            search_filter=search_filter,
            search_scope="SUBTREE",
            attributes=attrs,
        )
        # str(...) on a missing value yields the literal "None" (or "[]"), which
        # then reads as a real value everywhere downstream — an empty attribute
        # looks like a conflicting one rather than a gap. Real AD omits empty
        # attributes, so this is belt and braces, but _entry_to_detail_dict has
        # always normalized through _scalar and these two should not disagree.
        return [
            {
                attr: self._scalar(getattr(entry, attr).value)
                for attr in attrs
                if hasattr(entry, attr)
            }
            for entry in self.connection.entries
        ]

    def _dn_exists(self, dn: str) -> bool:
        try:
            self.connection.search(
                search_base=dn,
                search_filter="(objectClass=*)",
                search_scope="BASE",
                attributes=["distinguishedName"],
            )
        except LDAPNoSuchObjectResult:
            return False
        return bool(self.connection.entries)

    def search_one(self, search_filter: str, attributes: list[str] | None = None) -> dict[str, Any] | None:
        entries = self.search_all(search_filter, attributes)
        return entries[0] if entries else None

    @staticmethod
    def _entry_to_summary(entry: dict[str, Any]) -> ADUserSummary:
        return ADUserSummary(
            dn=entry.get("distinguishedName", ""),
            sam_account_name=entry.get("sAMAccountName", ""),
            user_principal_name=entry.get("userPrincipalName", ""),
            mail=entry.get("mail", ""),
            extension_attribute3=entry.get("extensionAttribute3", ""),
            given_name=entry.get("givenName", ""),
            surname=entry.get("sn", ""),
            display_name=entry.get("displayName", ""),
            extension_attribute1=entry.get("extensionAttribute1", ""),
            extension_attribute2=entry.get("extensionAttribute2", ""),
            extension_attribute4=entry.get("extensionAttribute4", ""),
            extension_attribute9=entry.get("extensionAttribute9", ""),
            enabled=is_account_enabled(entry.get("userAccountControl", "")),
            when_changed=entry.get("whenChanged", ""),
        )

    def find_free_pilot_identity(
        self,
        first_name: str,
        last_name: str,
        *,
        domain: str,
        number_start: int,
        max_length: int,
        reserved: dict[str, str] | None = None,
        owner_id: str = "",
    ) -> tuple[str, str, int]:
        """First free pilot identity, skipping addresses promised to someone else.

        `reserved` maps local part -> campus ID it was promised to in a sent
        migration notice (app/audit/pilot_reservations.py). `owner_id` is this
        row's campus ID, so a student's own promise is not counted as taken.
        """
        from app.transform.names import build_pilot_student_email, build_pilot_student_local

        reserved = reserved or {}
        owner = str(owner_id or "").strip().upper()
        for number in range(max(1, number_start), 100):
            local = build_pilot_student_local(first_name, last_name, number, max_length=max_length)
            email = build_pilot_student_email(first_name, last_name, number, domain, max_length=max_length)
            holder = reserved.get(local.casefold())
            if holder is not None and holder != owner:
                continue
            if self.find_user_by_sam(local) or self.find_address_holders(email):
                continue
            return local, email, number
        raise ValueError("Unable to find an available pilot student identity")

    def _ranked_summaries(self, search_filter: str) -> list[ADUserSummary]:
        summaries = [self._entry_to_summary(entry) for entry in self.search_all(search_filter)]
        return rank_ad_candidates(summaries, deprioritize_ous=self.deprioritize_ous)

    def find_users_by_student_id(self, student_id: str) -> list[ADUserSummary]:
        """Every account carrying this campus ID, best match first."""
        return self._ranked_summaries(
            f"(&(objectClass=user)(extensionAttribute3={self._escape(student_id)}))"
        )

    def find_user_by_student_id(self, student_id: str) -> ADUserSummary | None:
        matches = self.find_users_by_student_id(student_id)
        return matches[0] if matches else None

    def find_user_by_sam(self, sam_account_name: str) -> ADUserSummary | None:
        # sAMAccountName is unique within the domain, so there is nothing to rank.
        entry = self.search_one(f"(&(objectClass=user)(sAMAccountName={self._escape(sam_account_name)}))")
        return self._entry_to_summary(entry) if entry else None

    def find_user_by_dn(self, user_dn: str) -> ADUserSummary | None:
        entry = self.search_one(
            f"(&(objectClass=user)(distinguishedName={self._escape(user_dn)}))"
        )
        return self._entry_to_summary(entry) if entry else None

    def find_users_by_mail(self, mail: str) -> list[ADUserSummary]:
        escaped = self._escape(mail)
        return self._ranked_summaries(
            f"(&(objectClass=user)(|(userPrincipalName={escaped})(mail={escaped})))"
        )

    def find_user_by_mail(self, mail: str) -> ADUserSummary | None:
        matches = self.find_users_by_mail(mail)
        return matches[0] if matches else None

    def find_address_holders(self, address: str) -> list[str]:
        """DNs of every object that already answers to `address`.

        `find_users_by_mail` asks whose *primary* address this is, among users.
        That is the right question for "which account is this row about", and
        the wrong one for "is this address free": an address is taken if it is
        any object's mail, UPN or `smtp:` alias — and migration, rename and
        heal all deliberately keep a person's old address as an alias. Contacts
        and groups hold addresses too. Exchange Online and AD Connect refuse a
        second holder (`AttributeValueMustBeUnique`), so a create planned
        against the narrower lookup fails after the account already exists.
        """
        text = (address or "").strip()
        if not text:
            return []
        escaped = self._escape(text)
        search_filter = (
            f"(|(mail={escaped})(userPrincipalName={escaped})"
            f"(proxyAddresses=smtp:{escaped})(proxyAddresses=SMTP:{escaped}))"
        )
        self.connection.search(
            search_base=self.config.base_dn,
            search_filter=search_filter,
            search_scope="SUBTREE",
            attributes=["distinguishedName"],
            size_limit=50,
        )
        return [str(entry.entry_dn) for entry in self.connection.entries if entry.entry_dn]

    def search_users(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        text = query.strip()
        if not text:
            return []
        escaped = self._escape(text)
        clauses = [
            f"(extensionAttribute3={escaped})",
            f"(sAMAccountName={escaped})",
            f"(mail={escaped})",
            f"(userPrincipalName={escaped})",
        ]
        if "@" in text:
            clauses.append(f"(proxyAddresses=smtp:{escaped})")
            clauses.append(f"(proxyAddresses=SMTP:{escaped})")
        else:
            clauses.append(f"(displayName=*{escaped}*)")
            clauses.append(f"(cn=*{escaped}*)")
        search_filter = f"(&(&(objectCategory=person)(objectClass=user)(!(sAMAccountName=*$)))(|{''.join(clauses)}))"
        self.connection.search(
            search_base=self.config.base_dn,
            search_filter=search_filter,
            search_scope="SUBTREE",
            attributes=USER_LOOKUP_ATTRS + ["objectGUID", "userAccountControl"],
            size_limit=limit,
        )
        results: list[dict[str, Any]] = []
        for entry in self.connection.entries:
            results.append(self._entry_to_detail_dict(entry))
        return results

    def get_user_detail(self, user_dn: str) -> dict[str, Any]:
        self.connection.search(
            search_base=user_dn,
            search_filter="(objectClass=user)",
            search_scope="BASE",
            attributes=USER_DETAIL_ATTRS,
        )
        if not self.connection.entries:
            raise ValueError(f"User not found: {user_dn}")
        return self._entry_to_detail_dict(self.connection.entries[0])

    def get_proxy_addresses(self, user_dn: str) -> list[str]:
        detail = self.get_user_detail(user_dn)
        return list(detail.get("proxy_addresses") or [])

    def set_proxy_addresses(self, user_dn: str, addresses: list[str]) -> None:
        self._modify(
            user_dn,
            {"proxyAddresses": [(MODIFY_REPLACE, addresses)]},
            step="set proxyAddresses",
        )

    def rename_user_cn(self, user_dn: str, new_cn: str) -> str:
        if "," not in user_dn:
            raise ValueError("Invalid distinguished name")
        parent = user_dn.split(",", 1)[1]
        new_rdn = f"CN={self._escape_rdn(new_cn)}"
        if not self.connection.modify_dn(user_dn, new_rdn):
            raise RuntimeError(self._format_ldap_error("rename user"))
        return f"{new_rdn},{parent}"

    def update_user_attributes(self, user_dn: str, changes: dict[str, Any]) -> None:
        """Apply MODIFY_REPLACE for allowed LDAP attribute keys."""
        if not changes:
            return
        ldap_changes: dict[str, list[tuple[int, list[Any]]]] = {}
        for key, value in changes.items():
            if value is None:
                continue
            if key == "msNPAllowDialin":
                ldap_changes[key] = [(MODIFY_REPLACE, [bool(value)])]
            elif isinstance(value, (list, tuple)):
                # Multi-valued replace (proxyAddresses). Lets a caller change
                # an account's identity in one modify, which AD applies whole
                # or not at all.
                ldap_changes[key] = [(MODIFY_REPLACE, list(value))]
            elif value == "":
                continue
            else:
                ldap_changes[key] = [(MODIFY_REPLACE, [value])]
        self._modify(user_dn, ldap_changes, step="update user attributes")

    @staticmethod
    def format_object_guid(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, bytes) and len(value) == 16:
            return str(uuid.UUID(bytes_le=value))
        if isinstance(value, bytes):
            # An octet string the server did not hand back as 16 bytes is not a
            # GUID we can anchor on — better empty than a plausible-looking lie.
            return ""
        if isinstance(value, str):
            text = value.strip("{}").lower()
            try:
                return str(uuid.UUID(text))
            except ValueError:
                return ""
        return str(value)

    def _entry_to_detail_dict(self, entry: Any) -> dict[str, Any]:
        raw_attrs = {}
        for name in USER_DETAIL_ATTRS:
            if hasattr(entry, name):
                raw_attrs[name] = getattr(entry, name).value

        uac = raw_attrs.get("userAccountControl")
        if isinstance(uac, list):
            uac = uac[0] if uac else 0
        try:
            uac_int = int(uac) if uac is not None else 0
        except (TypeError, ValueError):
            uac_int = 0

        proxy_raw = raw_attrs.get("proxyAddresses") or []
        if isinstance(proxy_raw, str):
            proxy_list = [proxy_raw]
        elif isinstance(proxy_raw, list):
            proxy_list = [str(item) for item in proxy_raw]
        else:
            proxy_list = []

        dn = str(entry.entry_dn)
        return {
            "distinguished_name": dn,
            "object_guid": self.format_object_guid(raw_attrs.get("objectGUID")),
            "ms_ds_consistency_guid": self.format_object_guid(
                raw_attrs.get("mS-DS-ConsistencyGuid")
            ),
            "ou": ou_from_dn(dn),
            "sam_account_name": self._scalar(raw_attrs.get("sAMAccountName")),
            "user_principal_name": self._scalar(raw_attrs.get("userPrincipalName")),
            "mail": self._scalar(raw_attrs.get("mail")),
            "given_name": self._scalar(raw_attrs.get("givenName")),
            "surname": self._scalar(raw_attrs.get("sn")),
            "display_name": self._scalar(raw_attrs.get("displayName")),
            "extension_attribute1": self._scalar(raw_attrs.get("extensionAttribute1")),
            "extension_attribute2": self._scalar(raw_attrs.get("extensionAttribute2")),
            "extension_attribute3": self._scalar(raw_attrs.get("extensionAttribute3")),
            # Read as well as written: a licence move plan compares the current
            # value against the one the group rule wants, and without this the
            # plan would report "currently empty" for every account.
            "extension_attribute4": self._scalar(raw_attrs.get("extensionAttribute4")),
            "extension_attribute9": self._scalar(raw_attrs.get("extensionAttribute9")),
            "country": self._scalar(raw_attrs.get("c")),
            "ms_np_allow_dialin": bool(raw_attrs.get("msNPAllowDialin")),
            "enabled": is_account_enabled(uac_int),
            "when_created": self._scalar(raw_attrs.get("whenCreated")),
            "when_changed": self._scalar(raw_attrs.get("whenChanged")),
            "password_last_set": format_pwd_last_set(raw_attrs.get("pwdLastSet")),
            "last_logon": str(parse_last_logon(raw_attrs.get("lastLogonTimestamp")) or ""),
            "proxy_addresses": proxy_list,
        }

    @staticmethod
    def _scalar(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, list):
            return str(value[0]) if value else ""
        return str(value)

    def student_id_exists(self, student_id: str) -> bool:
        return self.find_user_by_student_id(student_id) is not None

    def sam_account_name_exists(self, sam_account_name: str) -> bool:
        return self.find_user_by_sam(sam_account_name) is not None

    def mail_exists(self, mail: str) -> bool:
        return self.find_user_by_mail(mail) is not None

    def list_organizational_units(self) -> list[dict[str, str]]:
        self.connection.search(
            search_base=self.config.base_dn,
            search_filter="(objectClass=organizationalUnit)",
            search_scope="SUBTREE",
            attributes=["distinguishedName", "name", "description"],
        )
        results: list[dict[str, str]] = []
        for entry in self.connection.entries:
            results.append(
                {
                    "name": str(entry.name.value) if hasattr(entry, "name") else "",
                    "dn": str(entry.entry_dn),
                    "description": str(entry.description.value) if hasattr(entry, "description") else "",
                }
            )
        results.sort(key=lambda item: item["dn"])
        return results

    def discover(self) -> dict[str, Any]:
        connection_info = self.test_connection()
        ous = self.list_organizational_units()
        suggestions = self._suggest_ous(ous)
        return {
            **connection_info,
            "organizational_units": ous,
            "suggested_ous": suggestions,
        }

    def _suggest_ous(self, ous: list[dict[str, str]]) -> dict[str, str | None]:
        student = self._find_ou(ous, ("student", "students"))
        staff = self._find_ou(ous, ("staff", "employee", "employees"))
        return {"student": student, "staff": staff}

    @staticmethod
    def _find_ou(ous: list[dict[str, str]], keywords: tuple[str, ...]) -> str | None:
        for item in ous:
            haystack = f"{item['name']} {item['dn']} {item['description']}".lower()
            if any(keyword in haystack for keyword in keywords):
                return item["dn"]
        return None

    USER_SCAN_ATTRS = [
        "distinguishedName",
        "sAMAccountName",
        "userPrincipalName",
        "mail",
        "extensionAttribute1",
        "extensionAttribute2",
        "extensionAttribute3",
        "extensionAttribute4",
        "extensionAttribute9",
        "givenName",
        "sn",
        "displayName",
        "lastLogonTimestamp",
        "userAccountControl",
        "whenCreated",
    ]

    @staticmethod
    def _entry_attr(entry: Any, name: str) -> str:
        if not hasattr(entry, name):
            return ""
        value = getattr(entry, name).value
        if value is None:
            return ""
        if isinstance(value, list):
            return str(value[0]) if value else ""
        return str(value)

    @staticmethod
    def _record_from_attrs(dn: str, raw: dict[str, Any]) -> ADUserRecord:
        def value(name: str) -> Any:
            item = raw.get(name)
            if isinstance(item, list):
                return item[0] if item else None
            return item

        def attr(name: str) -> str:
            item = value(name)
            return "" if item is None else str(item)

        return ADUserRecord(
            dn=dn,
            ou=ou_from_dn(dn),
            sam_account_name=attr("sAMAccountName"),
            user_principal_name=attr("userPrincipalName"),
            mail=attr("mail"),
            extension_attribute3=attr("extensionAttribute3"),
            extension_attribute9=attr("extensionAttribute9"),
            given_name=attr("givenName"),
            surname=attr("sn"),
            display_name=attr("displayName"),
            enabled=is_account_enabled(value("userAccountControl")),
            last_logon=parse_last_logon(value("lastLogonTimestamp")),
            when_created=parse_when_created(value("whenCreated")),
            extension_attribute1=attr("extensionAttribute1"),
        )

    def scan_users(
        self,
        search_base: str,
        *,
        exclude_machine_accounts: bool = True,
        paged_size: int = 1000,
    ) -> list[ADUserRecord]:
        if exclude_machine_accounts:
            search_filter = "(&(objectCategory=person)(objectClass=user)(!(sAMAccountName=*$)))"
        else:
            search_filter = "(&(objectCategory=person)(objectClass=user))"

        records: list[ADUserRecord] = []
        entry_generator = self.connection.extend.standard.paged_search(
            search_base=search_base,
            search_filter=search_filter,
            search_scope="SUBTREE",
            attributes=self.USER_SCAN_ATTRS,
            paged_size=paged_size,
            generator=True,
        )
        for entry in entry_generator:
            if entry.get("type") != "searchResEntry":
                continue
            records.append(
                self._record_from_attrs(str(entry.get("dn", "")), entry.get("attributes", {}))
            )
        return records

    def search_user_records(
        self,
        search_filter: str,
        *,
        search_base: str | None = None,
        limit: int = 50,
    ) -> list[ADUserRecord]:
        """Targeted scan-shaped search (name lookup fallback) — bounded result set."""
        records: list[ADUserRecord] = []
        entry_generator = self.connection.extend.standard.paged_search(
            search_base=search_base or self.config.base_dn,
            search_filter=search_filter,
            search_scope="SUBTREE",
            attributes=self.USER_SCAN_ATTRS,
            paged_size=min(max(limit, 1), 100),
            generator=True,
        )
        for entry in entry_generator:
            if entry.get("type") != "searchResEntry":
                continue
            records.append(
                self._record_from_attrs(str(entry.get("dn", "")), entry.get("attributes", {}))
            )
            if len(records) >= limit:
                break
        return records

    def create_user(
        self,
        *,
        target_ou: str,
        sam_account_name: str,
        user_principal_name: str,
        given_name: str,
        surname: str,
        display_name: str,
        mail: str,
        password: str,
        extension_attribute1: str,
        extension_attribute2: str = "",
        extension_attribute3: str,
        extension_attribute9: str,
        usage_location: str,
        account_enabled: bool,
        force_password_change: bool,
        ms_np_allow_dialin: bool = True,
    ) -> str:
        cn = display_name
        user_dn = f"CN={self._escape_rdn(cn)},{target_ou}"

        # AD requires the account to be disabled before setting unicodePwd.
        user_account_control = 514

        if self._dn_exists(user_dn):
            # Two people with the same name in one OU is ordinary at this size,
            # and the CN is the only part of the name AD requires to be unique
            # within the OU. displayName stays "First Last"; only the RDN
            # carries the username, which is unique already.
            cn = f"{display_name} ({sam_account_name})"
            user_dn = f"CN={self._escape_rdn(cn)},{target_ou}"
            if self._dn_exists(user_dn):
                raise RuntimeError(
                    f"create user: both '{display_name}' and '{cn}' are already taken in {target_ou}"
                )

        attributes = build_create_user_attributes(
            cn=cn,
            sam_account_name=sam_account_name,
            user_principal_name=user_principal_name,
            given_name=given_name,
            surname=surname,
            display_name=display_name,
            mail=mail,
            extension_attribute1=extension_attribute1,
            extension_attribute2=extension_attribute2,
            extension_attribute3=extension_attribute3,
            extension_attribute9=extension_attribute9,
            user_account_control=user_account_control,
        )

        if not self.connection.add(user_dn, attributes=attributes):
            raise RuntimeError(self._format_ldap_error("create user"))

        try:
            self._set_password(user_dn, password)
            self._modify(user_dn, {"userAccountControl": [(MODIFY_REPLACE, [512 if account_enabled else 514])]}, step="enable account")
            if usage_location:
                self._set_usage_location(user_dn, usage_location)
            if ms_np_allow_dialin:
                self._modify(user_dn, {"msNPAllowDialin": [(MODIFY_REPLACE, [True])]}, step="set msNPAllowDialin")
            if force_password_change:
                self._modify(user_dn, {"pwdLastSet": [(MODIFY_REPLACE, [0])]}, step="force password change")
        except Exception as exc:
            try:
                self.connection.delete(user_dn)
            except Exception as cleanup_exc:
                # The original failure is the one the operator needs; a failed
                # rollback must add to it, not replace it, and must name the
                # object left behind so it can be removed by hand.
                raise RuntimeError(
                    f"{exc} — and the half-created account {user_dn} could not be "
                    f"removed ({cleanup_exc}); delete it before re-importing this row"
                ) from exc
            raise

        return user_dn

    def update_user(
        self,
        user_dn: str,
        *,
        given_name: str | None = None,
        surname: str | None = None,
        display_name: str | None = None,
        mail: str | None = None,
        user_principal_name: str | None = None,
        extension_attribute1: str | None = None,
        extension_attribute3: str | None = None,
        extension_attribute9: str | None = None,
        usage_location: str | None = None,
        link_only: bool = False,
        fill_only: bool = False,
        plan_only: bool = False,
    ) -> list[str]:
        """Write mapped attributes to an existing account.

        ``plan_only`` computes the same attribute set and returns it without
        modifying anything, so a dry run can report the real plan rather than
        just naming the action.

        ``fill_only`` writes only the attributes that are currently empty in AD,
        so a value someone set by hand is never overwritten. The current state is
        re-read here rather than taken from the caller's plan: a preview may be
        minutes old, and the point of the mode is that it cannot clobber.

        Returns the LDAP attribute names actually written.
        """
        changes: dict[str, list[tuple[int, list[Any]]]] = {}
        current: dict[str, Any] = self.get_user_detail(user_dn) if fill_only else {}
        # get_user_detail returns the API field names, so map back for the check.
        current_by_ldap = {
            "givenName": current.get("given_name", ""),
            "sn": current.get("surname", ""),
            "displayName": current.get("display_name", ""),
            "mail": current.get("mail", ""),
            "userPrincipalName": current.get("user_principal_name", ""),
            "extensionAttribute1": current.get("extension_attribute1", ""),
            "extensionAttribute3": current.get("extension_attribute3", ""),
            "extensionAttribute9": current.get("extension_attribute9", ""),
            "usageLocation": current.get("country", ""),
            "c": current.get("country", ""),
        }

        def set_attr(key: str, value: str | None) -> None:
            if fill_only and str(current_by_ldap.get(key) or "").strip():
                return
            if value is not None and value != "":
                changes[key] = [(MODIFY_REPLACE, [value])]

        if link_only:
            set_attr("extensionAttribute1", extension_attribute1)
            set_attr("extensionAttribute3", extension_attribute3)
            set_attr("extensionAttribute9", extension_attribute9)
        else:
            set_attr("givenName", given_name)
            set_attr("sn", surname)
            set_attr("displayName", display_name)
            # Do not set "name" — it mirrors CN/RDN and AD rejects in-place modifies (CANT_ON_RDN).
            set_attr("mail", mail)
            set_attr("userPrincipalName", user_principal_name)
            set_attr("extensionAttribute1", extension_attribute1)
            set_attr("extensionAttribute3", extension_attribute3)
            set_attr("extensionAttribute9", extension_attribute9)

        if usage_location:
            key = "usageLocation" if self.supports_usage_location() else "c"
            if not (fill_only and str(current_by_ldap.get(key) or "").strip()):
                changes[key] = [(MODIFY_REPLACE, [usage_location])]

        if not changes:
            return []
        if plan_only:
            return sorted(changes)
        self._modify(user_dn, changes, step="update user")
        return sorted(changes)

    def move_user_to_ou(
        self,
        user_dn: str,
        target_ou: str,
        *,
        rename_on_collision: bool = False,
        display_name: str = "",
        sam_account_name: str = "",
        extension_attribute3: str = "",
    ) -> str:
        target_ou = target_ou.strip()
        if not target_ou:
            raise ValueError("target_ou is required for move")
        if user_dn.lower().endswith(f",{target_ou.lower()}"):
            return user_dn

        relative_dn = user_dn.split(",", 1)[0]
        if self._try_move_user(user_dn, relative_dn, target_ou):
            return f"{relative_dn},{target_ou}"

        if not rename_on_collision:
            raise RuntimeError(self._format_ldap_error("move user"))

        current_cn = parse_cn_from_dn(user_dn)
        for cn_value in build_unique_cn_candidates(
            display_name=display_name,
            sam_account_name=sam_account_name,
            extension_attribute3=extension_attribute3,
            current_cn=current_cn,
        ):
            new_relative_dn = f"CN={self._escape_rdn(cn_value)}"
            if self._try_move_user(user_dn, new_relative_dn, target_ou):
                return f"{new_relative_dn},{target_ou}"

        raise RuntimeError("move user: unable to find a unique name in target OU")

    def _try_move_user(self, user_dn: str, relative_dn: str, target_ou: str) -> bool:
        try:
            if self.connection.modify_dn(user_dn, relative_dn, new_superior=target_ou):
                return True
            if self._is_entry_exists_error():
                return False
            raise RuntimeError(self._format_ldap_error("move user"))
        except LDAPEntryAlreadyExistsResult:
            return False
        except LDAPOperationResult as exc:
            if self._is_entry_exists_error(exc):
                return False
            raise RuntimeError(f"move user: {exc}") from exc

    def _is_entry_exists_error(self, exc: LDAPOperationResult | None = None) -> bool:
        if isinstance(exc, LDAPEntryAlreadyExistsResult):
            return True
        result = getattr(exc, "result", None) if exc is not None else self.connection.result
        result = result or {}
        if result.get("result") == 68:
            return True
        description = (result.get("description") or "").strip().casefold()
        return description in {"entryalreadyexists", "already exists"}

    def disable_user_account(self, user_dn: str) -> None:
        self._modify(
            user_dn,
            {"userAccountControl": [(MODIFY_REPLACE, [514])]},
            step="disable account",
        )

    def enable_user_account(self, user_dn: str) -> bool:
        """Clear the ACCOUNTDISABLE bit, leaving the rest of the flags alone.

        Deliberately not a blind write of 512, which is how this client disables
        and creates. Anything else set on the account — password never expires,
        smartcard required, "user cannot change password" — lives in the same
        integer, and an account that has been sitting in the DISABLED OU is
        exactly the kind that had flags set on it by hand years ago. Reading
        first costs one search and cannot silently undo someone's decision.

        Returns True if a write happened, False if the account was already
        enabled — a no-op is worth reporting, not worth an error.
        """
        dn = (user_dn or "").strip()
        if not dn:
            raise ValueError("distinguished_name is required")

        entry = self.search_one(
            f"(&(objectClass=user)(distinguishedName={self._escape(dn)}))",
            attributes=["userAccountControl"],
        )
        if not entry:
            raise ValueError(f"{dn} is not a user object (or no longer exists)")

        try:
            uac = int(entry.get("userAccountControl") or 0)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"enable account: unreadable userAccountControl on {dn}") from exc

        if not uac & ACCOUNT_DISABLED_FLAG:
            return False

        self._modify(
            dn,
            {"userAccountControl": [(MODIFY_REPLACE, [uac & ~ACCOUNT_DISABLED_FLAG])]},
            step="enable account",
        )
        return True

    def reset_user_password(
        self,
        user_dn: str,
        password: str,
        *,
        force_change: bool = False,
    ) -> None:
        """Set a new password on an existing account.

        The write itself is the same ``unicodePwd`` replace that a create does,
        and it carries the same requirement: LDAPS, enforced in ``_set_password``
        rather than here so a plaintext hop cannot happen by either path.

        ``pwdLastSet`` is always written, and the value is the whole of the
        "must they change it?" decision:

        * ``0`` sets the must-change-at-next-sign-in flag;
        * ``-1`` means "the password was set just now", which *clears* a
          must-change flag left over from an earlier reset. Leaving the
          attribute alone would keep that flag, so an operator who deliberately
          did not tick the box would hand out a password AD then refuses to
          accept unchanged — the opposite of what they chose.

        Reads the object first, like ``enable_user_account``, so a mistyped DN
        or a group is a clear refusal rather than an LDAP error from the modify.
        """
        dn = (user_dn or "").strip()
        if not dn:
            raise ValueError("distinguished_name is required")
        if not password:
            raise ValueError("password is required")

        entry = self.search_one(
            f"(&(objectClass=user)(distinguishedName={self._escape(dn)}))",
            attributes=["userAccountControl"],
        )
        if not entry:
            raise ValueError(f"{dn} is not a user object (or no longer exists)")

        self._set_password(dn, password)
        self._modify(
            dn,
            {"pwdLastSet": [(MODIFY_REPLACE, [0 if force_change else -1])]},
            step="force password change" if force_change else "mark password as set",
        )

    def delete_user_account(self, user_dn: str) -> None:
        """Delete a user object outright.

        Unlike every other write in this client this cannot be undone from
        Warden: an AD delete is recoverable only if the forest has the Recycle
        Bin enabled, and it removes the synced Entra account on the next cycle.
        Callers are expected to have checked their own gates first — the checks
        here are the last line, not the only one.
        """
        dn = (user_dn or "").strip()
        if not dn:
            raise ValueError("distinguished_name is required")
        if not dn.casefold().endswith(self.config.base_dn.strip().casefold()):
            raise ValueError(f"{dn} is outside {self.config.base_dn}")

        # Confirm the target is a user before removing it. A mistyped or stale DN
        # that lands on an OU would otherwise take its whole subtree with it.
        entry = self.search_one(f"(&(objectClass=user)(distinguishedName={self._escape(dn)}))")
        if not entry:
            raise ValueError(f"{dn} is not a user object (or no longer exists)")

        try:
            if not self.connection.delete(dn):
                raise RuntimeError(self._format_ldap_error("delete account"))
        except LDAPOperationResult as exc:
            raise RuntimeError(f"delete account: {exc}") from exc

    def supports_usage_location(self) -> bool:
        if self._supports_usage_location is not None:
            return self._supports_usage_location
        schema_base = f"CN=Schema,CN=Configuration,{self.config.base_dn}"
        self.connection.search(
            search_base=schema_base,
            search_filter="(lDAPDisplayName=usageLocation)",
            search_scope="SUBTREE",
            attributes=["lDAPDisplayName"],
        )
        self._supports_usage_location = bool(self.connection.entries)
        return self._supports_usage_location

    def _set_usage_location(self, user_dn: str, usage_location: str) -> str:
        if self.supports_usage_location():
            self._modify(
                user_dn,
                {"usageLocation": [(MODIFY_REPLACE, [usage_location])]},
                step="set usageLocation",
            )
            return "usageLocation"
        self._modify(user_dn, {"c": [(MODIFY_REPLACE, [usage_location])]}, step="set country (c)")
        return "c"

    def _modify(self, user_dn: str, changes: dict, *, step: str) -> None:
        try:
            if not self.connection.modify(user_dn, changes):
                raise RuntimeError(self._format_ldap_error(step))
        except LDAPAttributeError as exc:
            raise RuntimeError(f"{step}: {exc}") from exc
        except LDAPOperationResult as exc:
            # The branch above is unreachable for a server-side refusal — the
            # connection is built with raise_exceptions=True, so ldap3 throws
            # rather than returning False — which is why the explanation has to
            # be built here as well. It used to live only up there, and every
            # real failure arrived as the raw ldap3 repr instead.
            raise RuntimeError(explain_ldap_failure(step, str(exc))) from exc

    def _format_ldap_error(self, step: str) -> str:
        result = self.connection.result
        description = result.get("description", "unknown error")
        message = (result.get("message") or "").strip()
        return explain_ldap_failure(step, message or description)

    def _set_password(self, user_dn: str, password: str) -> None:
        # LDAPS or StartTLS: AD accepts unicodePwd over either, never over plain LDAP.
        encrypted = self.connection.server.ssl is True or getattr(self.connection, "tls_started", False) is True
        if not encrypted:
            raise RuntimeError("set password: an encrypted connection (LDAPS or StartTLS) is required")
        encoded = f'"{password}"'.encode("utf-16-le")
        self._modify(user_dn, {"unicodePwd": [(MODIFY_REPLACE, [encoded])]}, step="set password")

    @staticmethod
    def _escape(value: str) -> str:
        return (
            value.replace("\\", "\\5c")
            .replace("*", "\\2a")
            .replace("(", "\\28")
            .replace(")", "\\29")
            .replace("\x00", "\\00")
        )

    @staticmethod
    def _escape_rdn(value: str) -> str:
        return value.replace("\\", "\\\\").replace(",", "\\,").replace("+", "\\+").replace('"', '\\"')


def build_ad_config(raw: dict[str, Any]) -> ADConfig:
    ad = raw["ad"]
    servers = [ADServerConfig(host=item["host"], ip=item.get("ip")) for item in ad.get("servers", [])]
    return ADConfig(
        domain=ad["domain"],
        base_dn=ad["base_dn"],
        servers=servers,
        use_ssl=ad.get("use_ssl", True),
        port=ad.get("port", 636),
        fallback_port=ad.get("fallback_port", 389),
        connect_timeout=ad.get("connect_timeout", 10),
        allow_plaintext_bind=bool(ad.get("allow_plaintext_bind", False)),
        tls_verify=bool((ad.get("tls") or {}).get("verify", False)),
        tls_ca_file=str((ad.get("tls") or {}).get("ca_file") or "").strip(),
    )


def tls_posture(config: ADConfig) -> dict[str, Any]:
    """Whether DC certificates are verified, and anything that will stop it working.

    For the startup log and the dependency health check: an install running
    unverified should be told so in the places an operator looks, not only in
    the code.
    """
    problems: list[str] = []
    if config.tls_verify:
        if config.tls_ca_file and not Path(config.tls_ca_file).is_file():
            problems.append(f"ad.tls.ca_file {config.tls_ca_file} does not exist")
        for server in config.servers:
            if _looks_like_ip(server.host):
                problems.append(
                    f"{server.host} is an IP address; a certificate names the DC's hostname, "
                    "so set host: to the DC's DNS name (keep the IP in ip:)"
                )
        detail = (
            "DC certificates are verified (chain and hostname) against "
            + (config.tls_ca_file or "the machine's trust store")
        )
    else:
        detail = (
            "DC certificates are NOT verified (ad.tls.verify: false): LDAPS encrypts but does not "
            "prove it is talking to a domain controller, so the bind password could be read by "
            "anyone able to intercept LDAP traffic. Turn it on once the enterprise root CA is trusted."
        )
    return {"verified": config.tls_verify, "detail": detail, "problems": problems}


def _looks_like_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip())
    except ValueError:
        return False
    return True


def excluded_ous_from_config(raw: dict[str, Any]) -> list[str]:
    """OUs that lose a lookup tie, so import and the Directory grid agree.

    Defaults to the list the Directory grid hides (``ad_audit.exclude_ous``).
    Set ``import.exclude_ous`` to give import its own list — an empty list there
    means "rank nothing down", which is different from leaving the key out.
    """
    import_cfg = raw.get("import") or {}
    if import_cfg.get("exclude_ous") is not None:
        return [str(ou) for ou in import_cfg["exclude_ous"]]
    audit = raw.get("ad_audit") or {}
    return [str(ou) for ou in (audit.get("exclude_ous") or [])]


