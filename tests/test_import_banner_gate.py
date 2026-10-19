"""When a live import posts to Banner.

The flag is tri-state, which is the whole point: staged live import sends its
steps separately, so "the caller said nothing" and "the caller said no" have to
be different answers or a configured default would turn a deliberate
create-only request into a write against the system of record.
"""

from app.api.routes import should_post_banner_on_import


def test_a_dry_run_never_posts_however_it_is_asked() -> None:
    for post_banner in (True, False, None):
        assert not should_post_banner_on_import(
            dry_run=True, post_banner=post_banner, auto_post_after_import=True
        )


def test_an_explicit_yes_posts_without_the_default() -> None:
    assert should_post_banner_on_import(
        dry_run=False, post_banner=True, auto_post_after_import=False
    )


def test_an_explicit_no_beats_the_default() -> None:
    assert not should_post_banner_on_import(
        dry_run=False, post_banner=False, auto_post_after_import=True
    )


def test_saying_nothing_falls_back_to_the_default() -> None:
    assert should_post_banner_on_import(
        dry_run=False, post_banner=None, auto_post_after_import=True
    )
    assert not should_post_banner_on_import(
        dry_run=False, post_banner=None, auto_post_after_import=False
    )
