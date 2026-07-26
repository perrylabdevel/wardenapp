"""The generated SSO document must keep the approved OIT design.

These assert the things that actually go wrong in a PDF: content colliding with
the footer, fonts silently falling back to Helvetica, and the credential fields
losing their monospace treatment.
"""

from __future__ import annotations

import io

import pytest

from app.documents.student_sso import StudentSsoDocument, StudentSsoDocumentService
from app.documents.theme import FONT_DIR, Layout, Palette, Type, fonts_available, register_fonts

pypdf = pytest.importorskip("pypdf")


def _document(**overrides) -> StudentSsoDocument:
    base = dict(
        student_id="V00140346",
        given_name="John",
        surname="Smith",
        display_name="John Smith",
        sam_account_name="John.Smith",
        campus_email="John.Smith@mvsu.edu",
        operation="create",
        generated_at="2026-07-26 22:30 UTC",
    )
    base.update(overrides)
    return StudentSsoDocument(**base)


def _render(document: StudentSsoDocument):
    return pypdf.PdfReader(io.BytesIO(StudentSsoDocumentService._render_pdf(document)))


def _runs(page) -> list[tuple[float, float, str, str]]:
    """(y, x, font, text) for every visible run on the page."""
    collected: list[tuple[float, float, str, str]] = []

    def visit(text, cm, tm, font_dict, font_size):
        if not text.strip():
            return
        name = font_dict.get("/BaseFont", "?") if isinstance(font_dict, dict) else str(font_dict)
        collected.append(
            (round(tm[5] + cm[5], 1), round(tm[4] + cm[4], 1), str(name).split("+")[-1], text.strip())
        )

    page.extract_text(visitor_text=visit)
    return collected


# ---------------------------------------------------------------------------
# fonts
# ---------------------------------------------------------------------------


def test_vendored_fonts_are_present() -> None:
    """A missing font file degrades the design silently — catch it here."""
    assert FONT_DIR.is_dir()
    assert fonts_available(), f"missing font files in {FONT_DIR}"


def test_every_logical_font_registers() -> None:
    resolved = register_fonts()
    assert set(resolved) == {
        "Sans",
        "Sans-Medium",
        "Sans-SemiBold",
        "Sans-Bold",
        "Serif",
        "Mono",
        "Mono-Medium",
        "Mono-SemiBold",
    }
    # None should have fallen back to a base-14 face.
    for logical, name in resolved.items():
        assert name.startswith("MVSU-"), f"{logical} fell back to {name}"


def test_register_fonts_is_idempotent() -> None:
    assert register_fonts() == register_fonts()


def test_document_draws_only_the_brand_families() -> None:
    """ReportLab always declares Helvetica in the page resources; what matters
    is that nothing is actually *drawn* with it."""
    reader = _render(_document())
    drawn = {font for page in reader.pages for _, _, font, _ in _runs(page)}
    blob = " ".join(drawn)
    assert "PublicSans" in blob
    assert "SourceSerif" in blob
    assert "IBMPlexMono" in blob
    assert not any("Helvetica" in font or "Times" in font or "Courier" in font for font in drawn), (
        f"a base-14 fallback was drawn: {sorted(drawn)}"
    )


# ---------------------------------------------------------------------------
# layout
# ---------------------------------------------------------------------------


def test_logo_asset_is_present() -> None:
    from app.documents.theme import LOGO_PATH, logo_available

    assert logo_available(), f"missing institutional lockup at {LOGO_PATH}"


def test_lockup_is_embedded_with_its_transparency() -> None:
    """The asset is white-on-transparent; losing the alpha would box it in white."""
    reader = _render(_document())
    for index, page in enumerate(reader.pages):
        images = [
            ref.get_object()
            for ref in (page.get("/Resources", {}).get("/XObject", {}) or {}).values()
        ]
        images = [image for image in images if image.get("/Subtype") == "/Image"]
        assert images, f"page {index + 1} has no logo image"
        assert any("/SMask" in image for image in images), (
            f"page {index + 1} logo lost its alpha channel"
        )


def test_masthead_matches_the_reference_lockup_geometry() -> None:
    """Logo width drives the divider, which drives the eyebrow position."""
    from app.documents.theme import Layout, LOGO_WIDTH

    page = _render(_document()).pages[0]
    eyebrow_x = min(x for y, x, _, _ in _runs(page) if y == pytest.approx(693.2, abs=0.5))
    # margin + logo + gap + divider + gap, exactly as the reference lays it out.
    assert eyebrow_x == pytest.approx(Layout.MARGIN + LOGO_WIDTH + 16.0 + 16.6, abs=0.5)
    assert eyebrow_x == pytest.approx(282.6, abs=0.5)


def test_wordmark_stands_in_when_the_lockup_is_missing(monkeypatch) -> None:
    """A missing asset degrades to type rather than failing the document."""
    from app.documents import theme

    monkeypatch.setattr(theme, "logo_available", lambda: False)
    reader = _render(_document())
    texts = {text for _, _, _, text in _runs(reader.pages[0])}
    assert "MVSU" in texts
    assert reader.pages[0].extract_text()  # still a usable document


def test_document_is_two_letter_pages() -> None:
    reader = _render(_document())
    assert len(reader.pages) == 2
    for page in reader.pages:
        assert float(page.mediabox.width) == pytest.approx(Layout.PAGE_WIDTH)
        assert float(page.mediabox.height) == pytest.approx(Layout.PAGE_HEIGHT)


def test_masthead_matches_the_approved_positions() -> None:
    """Eyebrow, title, and first section sit where the design puts them."""
    page = _render(_document()).pages[0]
    by_text = {text: (y, x) for y, x, _, text in _runs(page)}

    assert by_text["MVSU SSO Account"][0] == pytest.approx(627.2, abs=0.5)
    assert by_text["Login Instructions"][0] == pytest.approx(595.2, abs=0.5)
    assert by_text["01"] == pytest.approx((451.2, Layout.MARGIN), abs=0.5)
    assert by_text["Accessing Your MVSU Email"][1] == pytest.approx(92.9, abs=0.5)


@pytest.mark.parametrize("operation", ["create", "update"])
def test_content_never_collides_with_the_footer(operation: str) -> None:
    """The bug that actually happens: copy running under the footer rule."""
    reader = _render(_document(operation=operation))
    for index, page in enumerate(reader.pages):
        body = [y for y, _, _, _ in _runs(page) if y > 60]
        assert min(body) > 72.0, f"page {index + 1} content overruns the footer rule"


@pytest.mark.parametrize(
    "sam,email",
    [
        ("Bartholomew.Wolfeschle", "Bartholomew.Wolfeschle@students.mvsu.edu"),
        ("Lee.Ng", "Lee.Ng@mvsu.edu"),
        ("José.Ramírez", "José.Ramírez@mvsu.edu"),
    ],
)
def test_long_short_and_accented_identities_stay_on_the_page(sam: str, email: str) -> None:
    reader = _render(_document(sam_account_name=sam, campus_email=email))
    page = reader.pages[0]
    body = [y for y, _, _, _ in _runs(page) if y > 60]
    assert min(body) > 72.0
    assert email in page.extract_text().replace("\n", "")


def _trace(document: StudentSsoDocument):
    """Record every panel and text run the renderer draws.

    Reading positions back out of the finished PDF cannot tell which panel a run
    belongs to, so the containment check instruments the canvas instead.
    """
    from reportlab.pdfgen import canvas as rl_canvas

    panels: list[tuple[int, float, float, float, float]] = []
    texts: list[tuple[int, float, float, str, str, float]] = []
    original_round, original_draw = rl_canvas.Canvas.roundRect, rl_canvas.Canvas.drawString

    def record_round(self, x, y, w, h, r, **kwargs):
        panels.append((self._pageNumber, x, y, w, h))
        return original_round(self, x, y, w, h, r, **kwargs)

    def record_draw(self, x, y, text, **kwargs):
        texts.append((self._pageNumber, x, y, text, self._fontname, self._fontsize))
        return original_draw(self, x, y, text, **kwargs)

    rl_canvas.Canvas.roundRect = record_round
    rl_canvas.Canvas.drawString = record_draw
    try:
        StudentSsoDocumentService._render_pdf(document)
    finally:
        rl_canvas.Canvas.roundRect = original_round
        rl_canvas.Canvas.drawString = original_draw
    return panels, texts


@pytest.mark.parametrize(
    "sam,email,operation",
    [
        ("John.Smith", "John.Smith@mvsu.edu", "create"),
        ("John.Smith", "John.Smith@mvsu.edu", "update"),
        # A long username wraps the caption to a third line; the panel has to grow.
        ("Bartholomew.Wolfeschle", "Bartholomew.Wolfeschle@students.mvsu.edu", "create"),
        ("Lee.Ng", "Lee.Ng@mvsu.edu", "create"),
    ],
)
def test_panel_copy_never_overflows_its_box(sam: str, email: str, operation: str) -> None:
    """The reported bug: example-box values printed below the panel edge."""
    panels, texts = _trace(_document(sam_account_name=sam, campus_email=email, operation=operation))
    assert panels, "no panels were drawn"

    checked = 0
    for page, px, py, pw, ph in panels:
        top = py + ph
        inside = [
            t for t in texts if t[0] == page and px - 1 <= t[1] <= px + pw + 1 and py <= t[2] <= top
        ]
        if not inside:
            continue
        checked += 1
        # Approximate the descender so a clipped tail counts as an overflow.
        lowest = min(baseline - size * 0.24 for _, _, baseline, _, _, size in inside)
        assert lowest >= py, (
            f"copy overflows the panel at y={py:.1f}-{top:.1f} by {py - lowest:.1f}pt"
        )
    assert checked >= 2, "expected the credential and example panels to hold copy"


def test_credential_panel_grows_for_a_long_username() -> None:
    """Panel height is derived from its copy, not hardcoded."""
    short, _ = _trace(_document(sam_account_name="Lee.Ng", campus_email="Lee.Ng@mvsu.edu"))
    long, _ = _trace(
        _document(
            sam_account_name="Bartholomew.Wolfeschle",
            campus_email="Bartholomew.Wolfeschle@students.mvsu.edu",
        )
    )
    tallest_short = max(h for _, _, _, _, h in short)
    tallest_long = max(h for _, _, _, _, h in long)
    assert tallest_long > tallest_short


def test_credentials_are_set_in_monospace() -> None:
    """A student has to type these exactly; they must not be proportional."""
    page = _render(_document()).pages[0]
    for _, _, font, text in _runs(page):
        if text in {"John.Smith@mvsu.edu", "John.Smith", "V00140346"}:
            assert "Mono" in font, f"{text!r} rendered in {font}"


def test_section_headings_are_serif() -> None:
    page = _render(_document()).pages[0]
    headings = {
        text: font
        for _, _, font, text in _runs(page)
        if text in {"MVSU SSO Account", "Accessing Your MVSU Email"}
    }
    assert headings
    for text, font in headings.items():
        assert "Serif" in font, f"{text!r} rendered in {font}"


def test_section_numbers_are_monospace() -> None:
    page = _render(_document()).pages[0]
    numbers = [font for _, _, font, text in _runs(page) if text in {"01", "02"}]
    assert numbers and all("Mono" in font for font in numbers)


# ---------------------------------------------------------------------------
# content
# ---------------------------------------------------------------------------


def test_create_shows_the_password_formula_and_never_a_password() -> None:
    text = " ".join(page.extract_text() for page in _render(_document()).pages)
    assert "University ID" in text and "First Initial" in text
    # The real password is never printed on the document.
    assert "V00140346@JS" not in text


def test_update_does_not_show_a_password_formula() -> None:
    text = " ".join(page.extract_text() for page in _render(_document(operation="update")).pages)
    assert "existing password has not changed" in text
    assert "First Initial" not in text


def test_student_identity_appears_on_the_document() -> None:
    reader = _render(_document())
    text = " ".join(page.extract_text() for page in reader.pages).replace("\n", "")
    assert "John.Smith@mvsu.edu" in text
    assert "V00140346" in text


def test_palette_and_scale_are_the_approved_values() -> None:
    """Sampled from the approved design; changing them is a design decision."""
    assert Palette.BRAND == "#006F3C"
    assert Palette.ACCENT == "#1F8A52"
    assert Palette.HEADING == "#132F1F"
    assert Palette.BODY == "#3A3C36"
    assert Type.TITLE == 28.8
    assert Type.EYEBROW == 9.6
    assert Layout.MARGIN == 69.2
