"""Generate collision-heavy synthetic source CSVs for a test AD forest.

Clean rows prove very little. The reconcile logic earns its keep on collisions —
duplicate identifiers, derived usernames that are already taken, names that
overflow the 20-character sAMAccountName limit, and assigned emails that
disagree with the directory. This generates all of those deterministically, plus
a PowerShell script that pre-loads the test forest with the AD objects those
rows are supposed to collide with.

Every name is synthetic. Nothing here is derived from real people.

    PYTHONPATH=. python scripts/seed_test_data.py --out data/test-seed

Then, on the test forest:

    .\\Seed-TestAd.ps1 -Confirm:$false

See docs/TEST-ENVIRONMENT.md for how the files map onto each reconcile path.
"""

from __future__ import annotations

import argparse
import csv
import random
from dataclasses import dataclass, field
from pathlib import Path

# Synthetic name pools. Deliberately include the shapes that break naive
# username derivation: apostrophes, hyphens, accents, and very long surnames.
FIRST_NAMES = [
    "Alma", "Bennett", "Cassandra", "Darius", "Elena", "Ferdinand", "Gwendolyn",
    "Hector", "Imogen", "Jarrell", "Katarina", "Lysander", "Marisol", "Nikolai",
    "Ophelia", "Percival", "Quinlan", "Rosalind", "Sebastian", "Theodora",
    "Ulysses", "Verity", "Wendell", "Xiomara", "Yolanda", "Zachariah",
]

LAST_NAMES = [
    "Ashworth", "Brightwater", "Calderon", "Dunmore", "Ellsworth", "Fairbanks",
    "Grimaldi", "Hollingsworth", "Ironwood", "Jamison", "Kensington", "Lockhart",
    "Marchetti", "Nakamura", "Oyelaran", "Pemberton", "Quintanilla", "Ravenscroft",
    "Stanislavski", "Thorncastle", "Underwood", "Vandermeer", "Whitfield",
]

AWKWARD_NAMES = [
    ("Siobhan", "O'Callaghan"),
    ("Jean-Luc", "Marchetti-Blanc"),
    ("José", "García-Ramírez"),
    ("Anne Marie", "van der Velden"),
    ("Bartholomew", "Wolfeschlegelsteinhausen"),
    ("Lee", "Ng"),
]


@dataclass
class Person:
    student_id: str
    fname: str
    lname: str
    ucid: str
    assigned_email: str = ""
    term: str = "202610"
    #: Why this row exists — written to the manifest, never to the CSV.
    scenario: str = ""
    #: Pre-load this person into the test forest before importing.
    seed_in_ad: bool = False
    #: Attribute overrides applied to the pre-loaded AD object.
    ad_overrides: dict[str, str] = field(default_factory=dict)


class Generator:
    def __init__(self, seed: int, domain: str, staff_domain: str) -> None:
        self.random = random.Random(seed)
        self.domain = domain
        self.staff_domain = staff_domain
        self._used_ids: set[str] = set()

    # ---------- primitives ----------

    def student_id(self) -> str:
        """Both identifier shapes the production data uses."""
        while True:
            if self.random.random() < 0.5:
                value = f"20{self.random.randint(20, 26)}{self.random.randint(10000, 99999)}"
            else:
                value = f"V{self.random.randint(100000, 199999):06d}"
            if value not in self._used_ids:
                self._used_ids.add(value)
                return value

    def ucid(self) -> str:
        return f"{self.random.randint(1000000, 9999999)}"

    def name(self) -> tuple[str, str]:
        return self.random.choice(FIRST_NAMES), self.random.choice(LAST_NAMES)

    def person(self, scenario: str, **overrides) -> Person:
        first, last = self.name()
        person = Person(
            student_id=self.student_id(),
            fname=first,
            lname=last,
            ucid=self.ucid(),
            scenario=scenario,
        )
        for key, value in overrides.items():
            setattr(person, key, value)
        return person

    # ---------- scenario builders ----------

    def clean_students(self, count: int) -> list[Person]:
        return [self.person("CREATE — clean new student") for _ in range(count)]

    def collisions(self) -> list[Person]:
        people: list[Person] = []

        # Two distinct people whose derived sAMAccountName is identical.
        # The second must be suffixed (SAM_SUFFIXED).
        for index in range(2):
            people.append(
                self.person(
                    "SAM_SUFFIXED — derived username collides with another row",
                    fname="Marisol",
                    lname="Calderon",
                )
            )
        # A third against an account already in AD, not just in this file.
        people.append(
            Person(
                student_id=self.student_id(),
                fname="Marisol",
                lname="Calderon",
                ucid=self.ucid(),
                scenario="SAM_EXISTS_IN_AD — derived username already taken in the directory",
                seed_in_ad=False,
            )
        )

        # Names that overflow the 20-character sAMAccountName budget.
        for first, last in AWKWARD_NAMES:
            people.append(
                Person(
                    student_id=self.student_id(),
                    fname=first,
                    lname=last,
                    ucid=self.ucid(),
                    scenario="Name sanitization — punctuation, accents, or >20 char SAM",
                )
            )

        # Same source ID twice in one file.
        duplicate = self.person("Duplicate ID within a single file")
        people.append(duplicate)
        people.append(
            Person(
                student_id=duplicate.student_id,
                fname=duplicate.fname,
                lname=duplicate.lname,
                ucid=duplicate.ucid,
                scenario="Duplicate ID within a single file (second occurrence)",
            )
        )

        # Already imported: extensionAttribute3 matches -> DUPLICATE_ID, skipped.
        already = self.person("DUPLICATE_ID — already in AD with this exact source ID")
        already.seed_in_ad = True
        people.append(already)

        # Same person, different identifier in AD -> NEEDS_REVIEW / ID_EXISTS_IN_AD.
        mismatch = self.person("ID_MISMATCH — mail exists in AD under a different source ID")
        mismatch.seed_in_ad = True
        mismatch.ad_overrides = {"extensionAttribute3": self.student_id()}
        people.append(mismatch)

        # Mail exists in AD with no identifier at all -> UPDATE suggested, SKIP default.
        orphan = self.person("MAIL_EXISTS_IN_AD — directory account carries no source ID")
        orphan.seed_in_ad = True
        orphan.ad_overrides = {"extensionAttribute3": ""}
        people.append(orphan)

        # SCHOOL populated with an institutional address -> USES_SCHOOL_EMAIL.
        with_school = self.person("USES_SCHOOL_EMAIL — assigned institutional address")
        with_school.assigned_email = f"{with_school.fname.lower()}.{with_school.lname.lower()}@{self.domain}"
        people.append(with_school)

        # SCHOOL populated with an external address -> ignored, derived instead.
        external = self.person("External assigned email — must fall back to derived address")
        external.assigned_email = f"{external.fname.lower()}{self.random.randint(1, 99)}@gmail.com"
        people.append(external)

        return people

    def problem_rows(self) -> list[dict[str, str]]:
        """Rows the parser must reject, written verbatim rather than via Person."""
        first, last = self.name()
        return [
            {
                "TERM": "202610", "ID": "", "FNAME": first, "LNAME": last,
                "UCID": self.ucid(), "SCHOOL": "",
                "_scenario": "MISSING_ID — parser issue, row skipped",
            },
            {
                "TERM": "202610", "ID": self.student_id(), "FNAME": "", "LNAME": last,
                "UCID": self.ucid(), "SCHOOL": "",
                "_scenario": "MISSING_NAME — no first name",
            },
            {
                "TERM": "202610", "ID": self.student_id(), "FNAME": first, "LNAME": "",
                "UCID": self.ucid(), "SCHOOL": "",
                "_scenario": "MISSING_NAME — no surname",
            },
            {
                "TERM": "202610", "ID": self.student_id(), "FNAME": "   ", "LNAME": "   ",
                "UCID": "", "SCHOOL": "",
                "_scenario": "MISSING_NAME — whitespace only",
            },
        ]

    def staff(self, count: int) -> list[Person]:
        people = []
        for _ in range(count):
            person = self.person("CREATE — clean new staff member")
            person.assigned_email = (
                f"{person.fname.lower()}.{person.lname.lower()}@{self.staff_domain}"
            )
            people.append(person)
        return people


# ---------------------------------------------------------------------------
# writers
# ---------------------------------------------------------------------------

STUDENT_COLUMNS = ["TERM", "ID", "FNAME", "LNAME", "UCID", "SCHOOL"]
STAFF_COLUMNS = ["ID", "FIRST_NAME", "LAST_NAME", "UCID", "EMAIL_ADDRESS"]


def write_student_csv(path: Path, people: list[Person]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=STUDENT_COLUMNS)
        writer.writeheader()
        for person in people:
            writer.writerow(
                {
                    "TERM": person.term,
                    "ID": person.student_id,
                    "FNAME": person.fname,
                    "LNAME": person.lname,
                    "UCID": person.ucid,
                    "SCHOOL": person.assigned_email,
                }
            )


def write_raw_student_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=STUDENT_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in STUDENT_COLUMNS})


def write_staff_csv(path: Path, people: list[Person]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=STAFF_COLUMNS)
        writer.writeheader()
        for person in people:
            writer.writerow(
                {
                    "ID": person.student_id,
                    "FIRST_NAME": person.fname,
                    "LAST_NAME": person.lname,
                    "UCID": person.ucid,
                    "EMAIL_ADDRESS": person.assigned_email,
                }
            )


def _sam(person: Person, domain: str) -> str:
    """Mirror the app's derivation closely enough to create a real collision."""
    import re

    raw = f"{person.fname}.{person.lname}".lower()
    cleaned = re.sub(r"[^a-z0-9.]", "", raw)
    return cleaned[:20]


def write_seed_ad_script(path: Path, people: list[Person], *, domain: str, student_ou: str) -> int:
    """Emit a PowerShell script that pre-loads the colliding AD objects."""
    seeded = [person for person in people if person.seed_in_ad]
    lines = [
        "<#",
        ".SYNOPSIS",
        "    Pre-load a TEST forest with the accounts the seed CSVs collide with.",
        "",
        ".DESCRIPTION",
        "    Generated by scripts/seed_test_data.py. Creates synthetic accounts so the",
        "    reconcile paths (DUPLICATE_ID, ID_MISMATCH, MAIL_EXISTS_IN_AD,",
        "    SAM_EXISTS_IN_AD) actually fire on import instead of every row being a",
        "    clean CREATE.",
        "",
        "    REFUSES TO RUN against a domain whose name contains 'mvsu'. This script",
        "    creates and modifies user objects and belongs nowhere near production.",
        "#>",
        "[CmdletBinding(SupportsShouldProcess = $true)]",
        "param(",
        f"    [string]$TargetOu = '{student_ou}',",
        "    [string]$Password = 'TestSeed!' + (Get-Random -Minimum 100000 -Maximum 999999)",
        ")",
        "",
        "$ErrorActionPreference = 'Stop'",
        "Import-Module ActiveDirectory",
        "",
        "$domain = (Get-ADDomain).DNSRoot",
        "if ($domain -match 'mvsu') {",
        "    throw \"Refusing to run: this looks like production ($domain). Seed data belongs in an isolated test forest only.\"",
        "}",
        "Write-Host \"Seeding synthetic accounts into $domain -> $TargetOu\"",
        "",
        "$secure = ConvertTo-SecureString $Password -AsPlainText -Force",
        "",
    ]

    for person in seeded:
        sam = _sam(person, domain)
        mail = person.assigned_email or f"{person.fname.lower()}.{person.lname.lower()}@{domain}"
        ext3 = person.ad_overrides.get("extensionAttribute3", person.student_id)
        display = f"{person.fname} {person.lname}"
        # 'mail' is what -EmailAddress writes; setting both is a parameter
        # conflict, so OtherAttributes carries only what has no named parameter.
        attributes = ["extensionAttribute9='{0}'".format(person.ucid)]
        if ext3:
            attributes.insert(0, f"extensionAttribute3='{ext3}'")
        lines.extend(
            [
                f"# {person.scenario}",
                "if (-not (Get-ADUser -Filter \"sAMAccountName -eq '{0}'\" -ErrorAction SilentlyContinue)) {{".format(sam),
                f"    New-ADUser -Name '{display}' -GivenName '{person.fname}' -Surname '{person.lname}' `",
                # Double quotes: $domain must interpolate.
                f'        -SamAccountName \'{sam}\' -UserPrincipalName "{sam}@$domain" `',
                f"        -DisplayName '{display}' -EmailAddress '{mail}' `",
                "        -Path $TargetOu -AccountPassword $secure -Enabled $true `",
                "        -OtherAttributes @{{{0}}}".format("; ".join(attributes)),
                f"    Write-Host '  created {sam}'",
                "}",
                "else { Write-Host '  exists  " + sam + "' }",
                "",
            ]
        )

    lines.extend(
        [
            f"Write-Host ''",
            f"Write-Host 'Seeded {len(seeded)} account(s). Import the CSVs in this directory to exercise reconcile.'",
        ]
    )
    # BOM so Windows PowerShell 5.1 reads the UTF-8 content correctly.
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return len(seeded)


def write_manifest(path: Path, groups: dict[str, list[Person]], problems: list[dict[str, str]]) -> None:
    lines = [
        "# Test seed data",
        "",
        "Synthetic data generated by `scripts/seed_test_data.py`. No real person's",
        "information appears here. Safe to commit only to a test repository — treat",
        "anything that has touched a real directory as production data instead.",
        "",
        "Run `Seed-TestAd.ps1` against the test forest **before** importing, so the",
        "collision paths fire.",
        "",
    ]
    for name, people in groups.items():
        lines.append(f"## {name}")
        lines.append("")
        lines.append("| source ID | Name | Scenario |")
        lines.append("|----------|------|----------|")
        for person in people:
            lines.append(
                f"| `{person.student_id}` | {person.fname} {person.lname} | {person.scenario} |"
            )
        lines.append("")
    if problems:
        lines.append("## issues.csv — rows the parser must reject")
        lines.append("")
        lines.append("| Scenario |")
        lines.append("|----------|")
        for row in problems:
            lines.append(f"| {row['_scenario']} |")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="data/test-seed", help="Output directory")
    parser.add_argument("--count", type=int, default=40, help="Clean student rows")
    parser.add_argument("--staff-count", type=int, default=8, help="Clean staff rows")
    parser.add_argument("--seed", type=int, default=20260726, help="RNG seed (reproducible)")
    parser.add_argument("--domain", default="wardenlab.local", help="Test student email domain")
    parser.add_argument("--staff-domain", default="", help="Test staff email domain")
    parser.add_argument(
        "--student-ou",
        default="OU=process,OU=Students,DC=wardenlab,DC=local",
        help="Target OU for the pre-loaded AD accounts",
    )
    args = parser.parse_args(argv)

    if "mvsu" in args.domain.lower() or "mvsu" in args.student_ou.lower():
        raise SystemExit(
            "Refusing to generate: --domain/--student-ou name the production domain. "
            "Seed data is for an isolated test forest."
        )

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    generator = Generator(args.seed, args.domain, args.staff_domain or args.domain)
    clean = generator.clean_students(args.count)
    collisions = generator.collisions()
    problems = generator.problem_rows()
    staff = generator.staff(args.staff_count)
    # A re-import of rows already imported must skip, never duplicate.
    reimport = clean[: max(1, len(clean) // 4)]

    write_student_csv(out / "students-clean.csv", clean)
    write_student_csv(out / "students-collisions.csv", collisions)
    write_student_csv(out / "students-reimport.csv", reimport)
    write_raw_student_csv(out / "students-issues.csv", problems)
    write_staff_csv(out / "staff-clean.csv", staff)

    seeded = write_seed_ad_script(
        out / "Seed-TestAd.ps1",
        clean + collisions,
        domain=args.domain,
        student_ou=args.student_ou,
    )
    write_manifest(
        out / "README.md",
        {
            "students-clean.csv": clean,
            "students-collisions.csv": collisions,
            "students-reimport.csv": reimport,
            "staff-clean.csv": staff,
        },
        problems,
    )

    print(f"Wrote to {out.resolve()}")
    print(f"  students-clean.csv       {len(clean)} rows")
    print(f"  students-collisions.csv  {len(collisions)} rows")
    print(f"  students-reimport.csv    {len(reimport)} rows (subset of clean)")
    print(f"  students-issues.csv      {len(problems)} rows the parser must reject")
    print(f"  staff-clean.csv          {len(staff)} rows")
    print(f"  Seed-TestAd.ps1          {seeded} accounts to pre-load")
    print(f"  README.md                scenario manifest")
    print()
    print("Upload students-clean.csv and staff-clean.csv together to trigger MIXED_BATCH.")


if __name__ == "__main__":
    main()
