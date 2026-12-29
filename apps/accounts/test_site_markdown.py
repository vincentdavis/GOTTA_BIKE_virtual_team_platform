"""Text written by the people who run the site is Markdown only, wherever it is shown or saved.

Two layers, tested apart. Showing is the guard: whatever is in the database, however it got
there, renders inert. Saving is the explanation: HTML or an unusable address is refused with a
message, so the author can fix it. A test that only posted a form would pass with the first
layer missing, so the display tests write straight to the database.
"""

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from constance import config
from constance.test import override_config
from django.conf import settings
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.markdown_safe import (
    SITE_MARKDOWN_SETTINGS,
    render_site_markdown,
    site_markdown_problems,
    validate_page_markdown,
)
from apps.accounts.test_markdown_sanitizing import (
    DANGEROUS_SCHEMES,
    FORBIDDEN_TAGS,
    XSS_PAYLOADS,
    _elements,
    _scheme,
)
from apps.cms.forms import PageForm
from apps.cms.models import Page
from apps.events.models import Event, SignupQuestion
from gotta_bike_platform.url_utils import site_url

SITE_PAYLOADS = [
    *XSS_PAYLOADS,
    "![x](javascript:alert(1))",
    '![x](https://ok.test/a.png "t" onerror="alert(1)")',
    "[click](&#106;avascript:alert(1))",
    "[click][ref]\n\n[ref]: javascript:alert(1)",
    "<javascript:alert(1)>",
    # Attribute lists: any attribute on any element, with no HTML in sight.
    '![x](https://ok.test/none.png){: onerror="alert(1)" }',
    '# Title {: onclick="alert(1)" }',
    'para\n{: onmouseover="alert(1)" style="position:fixed" }',
    '```{ .python onclick="alert(1)" }\nx\n```',
    '<div markdown="1" onclick="alert(1)">x</div>',
    '*[abbr]: "><script>alert(1)</script>\n\nabbr',
    "x[^1]\n\n[^1]: <img src=x onerror=alert(1)>",
]

HOSTILE = '<img src=x onerror="alert(1)">'
HOSTILE_LINK = "[click](javascript:alert(1))"


def _assert_inert(html: str) -> None:
    """Fail if a browser would build anything from the HTML that can run."""
    for tag, attrs in _elements(html):
        assert tag not in FORBIDDEN_TAGS, f"<{tag}> survived in {html!r}"
        for name, value in attrs:
            assert not name.startswith("on"), f"handler {name!r} on <{tag}> in {html!r}"
            assert not _scheme(value).startswith(DANGEROUS_SCHEMES), f"{name}={value!r} on <{tag}> in {html!r}"
            if name == "style":
                assert re.fullmatch(r"text-align: (left|center|right)", value or ""), f"style={value!r} on <{tag}>"


@pytest.mark.parametrize("page", [False, True], ids=["text", "page"])
@pytest.mark.parametrize("payload", SITE_PAYLOADS)
def test_nothing_typed_can_run(payload: str, page: bool) -> None:
    _assert_inert(render_site_markdown(payload, page=page))


@pytest.mark.parametrize("page", [False, True], ids=["text", "page"])
def test_html_shows_as_the_characters_typed(page: bool) -> None:
    html = render_site_markdown("<center>Join **us**</center>", page=page)

    assert html == "<p>&lt;center&gt;Join <strong>us</strong>&lt;/center&gt;</p>"


def test_links_out_open_in_a_new_tab_and_links_within_the_site_do_not(settings) -> None:
    settings.ALLOWED_HOSTS = ["app.ours.test"]
    text = (
        "[a](https://www.wtrl.racing/ttt?x=1) [b](/page/help/) [c](#rules) [d](mailto:team@ours.test) "
        "[e](https://app.ours.test/events/) <https://zwift.test>"
    )
    links = {dict(attrs)["href"]: dict(attrs) for tag, attrs in _elements(render_site_markdown(text)) if tag == "a"}

    assert {href for href, attrs in links.items() if attrs.get("target") == "_blank"} == {
        "https://www.wtrl.racing/ttt?x=1",
        "https://zwift.test",
    }
    assert {"/page/help/", "#rules", "mailto:team@ours.test", "https://app.ours.test/events/"} < set(links)
    # Without this the page opened could steer the one it came from, in older browsers.
    assert all("noopener" in attrs["rel"] for attrs in links.values())


def test_ordinary_formatting_still_works() -> None:
    html = render_site_markdown("# Title\n\n**bold**, _em_, `<code>`\nnext\n\n- one\n\n![pic](https://ok.test/a.png)")

    for expected in ("<h1>Title</h1>", "<strong>bold</strong>", "<em>em</em>", "<code>&lt;code&gt;</code>", "<br>"):
        assert expected in html
    assert "<li>one</li>" in html
    assert '<img alt="pic" src="https://ok.test/a.png">' in html
    assert '<td style="text-align: right">' in render_site_markdown("| a |\n| --: |\n| 1 |")


def test_a_page_body_keeps_its_extras() -> None:
    html = render_site_markdown('# The rules\n\nnote[^1]\n\n```python\nx = "<b>"\n```\n\n[^1]: small print', page=True)

    assert '<h1 id="the-rules">' in html  # so [jump](#the-rules) lands
    assert 'href="#fn:1"' in html
    assert '<li id="fn:1">' in html
    assert '<div class="codehilite">' in html
    assert "&lt;b&gt;" in html


@pytest.mark.parametrize("blank", ["", None])
def test_blank_text_renders_nothing(blank) -> None:
    assert render_site_markdown(blank) == ""
    assert site_markdown_problems(blank) == []


@pytest.mark.parametrize(
    "text",
    [
        "Use `/link <username>` or <username>",
        "5 < 6 and 7 > 6",
        "An example: `<center>`",
        "<https://zwift.test> and <team@ours.test>",
        "{start to type a name}",
        "[out](https://www.wtrl.racing) [in](/page/help/) [mail](mailto:team@ours.test)",
        "![pic](https://ok.test/a.png)",
    ],
)
def test_ordinary_text_can_be_saved(text: str) -> None:
    assert site_markdown_problems(text) == []


def test_the_message_names_what_to_take_out() -> None:
    [html] = site_markdown_problems('<center>x</center><br><a href="https://ok.test">y</a>')
    assert "<center>, <br> and <a>" in html

    [link] = site_markdown_problems(HOSTILE_LINK)
    assert link.startswith("javascript:alert(1) can't be used")

    [image] = site_markdown_problems("![x](mailto:team@ours.test)")
    assert image.startswith("mailto:team@ours.test can't be used")


def test_html_in_a_pages_code_block_can_be_saved() -> None:
    validate_page_markdown("```html\n<center>x</center>\n```")

    with pytest.raises(ValidationError):
        validate_page_markdown("<center>x</center>")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://www.wtrl.racing", "https://www.wtrl.racing"),
        (" HTTPS://ok.test ", "HTTPS://ok.test"),
        ("mailto:team@ours.test", "mailto:team@ours.test"),
        ("/page/help/", "/page/help/"),
        ("#rules", "#rules"),
        ("?tab=squads", "?tab=squads"),
        ("/page/a:b/", "/page/a:b/"),
        ("", ""),
        (None, ""),
        ("javascript:alert(1)", ""),
        (" JavaScript:alert(1)", ""),
        ("java\tscript:alert(1)", ""),
        ("java\nscript:alert(1)", ""),
        ("\x01javascript:alert(1)", ""),
        ("data:text/html,x", ""),
        ("vbscript:x", ""),
        ("discord://channels/1", ""),
    ],
)
def test_site_url(value, expected) -> None:
    assert site_url(value) == expected


# --- shown, whatever is stored -------------------------------------------------------------


def _assert_payloads_inert(body: str) -> None:
    """Fail if the payloads are live in the page, or never reached it."""
    assert "&lt;img src=x onerror=" in body, "the payload is not on the page, so this proves nothing"
    for tag, attrs in _elements(body):
        values = dict(attrs)
        assert not (tag == "img" and values.get("src") == "x"), "the image is live"
        assert not _scheme(values.get("href")).startswith("javascript:"), "the link is live"


@pytest.fixture
def hostile_page(db) -> Page:
    """Store a published page with a payload in every part, as if saved before the checks.

    Returns:
        The page.

    """
    text = f"{HOSTILE}\n\n{HOSTILE_LINK}"
    card = {"title": "Card", "description": text, "link_url": "javascript:alert(1)", "link_text": "Go now"}
    return Page.objects.create(
        slug="hostile",
        title="Hostile",
        status=Page.Status.PUBLISHED,
        content=text,
        hero_enabled=True,
        hero_subtitle=text,
        cards_above=[card],
        cards_below=[card],
        accordions=[{"title": "More", "content": text}],
    )


def test_a_site_page_shows_stored_html_as_text(client, hostile_page) -> None:
    body = client.get(reverse("cms:page_detail", args=[hostile_page.slug])).content.decode()

    _assert_payloads_inert(body)
    assert body.count("&lt;img src=x onerror=") == 5  # hero, two cards, body, accordion
    assert "Go now" not in body  # a button with nowhere safe to go is not drawn


def test_the_home_page_shows_stored_html_as_text(client, hostile_page) -> None:
    with override_config(HOME_PAGE_SLUG=hostile_page.slug):
        _assert_payloads_inert(client.get("/").content.decode())


def test_a_card_button_links_out(client, db) -> None:
    card = {"title": "Join", "link_url": "https://join.test/how", "link_text": "Join now", "link_new_tab": True}
    Page.objects.create(slug="p", title="P", status=Page.Status.PUBLISHED, cards_below=[card])

    body = client.get(reverse("cms:page_detail", args=["p"])).content.decode()

    assert '<a href="https://join.test/how" class="btn btn-primary btn-sm" target="_blank" rel="noopener">' in body


@pytest.fixture
def hostile_event(db) -> Event:
    """Store an event with payloads in its text and its signup question.

    Returns:
        The event.

    """
    text = f"{HOSTILE}\n\n{HOSTILE_LINK}"
    today = timezone.now().date()
    event = Event.objects.create(
        title="Series",
        start_date=today,
        end_date=today + timedelta(days=7),
        visible=True,
        signups_open=True,
        description=text,
        signup_instructions=text,
    )
    SignupQuestion.objects.create(
        event=event, label=f"{HOSTILE} {HOSTILE_LINK}", help_text=HOSTILE, question_type="text"
    )
    return event


@pytest.mark.parametrize("name", ["event_list", "event_detail", "signup_questions"])
def test_event_pages_show_stored_html_as_text(client, event_admin, complete_profile, hostile_event, name) -> None:
    complete_profile(event_admin)
    client.force_login(event_admin)
    url = reverse(f"events:{name}", args=[] if name == "event_list" else [hostile_event.pk])

    _assert_payloads_inert(client.get(url).content.decode())


@pytest.mark.parametrize("key", ["SITE_ANNOUNCEMENT", "ZAUTH_BANNER_MESSAGE"])
def test_banners_show_stored_html_as_text(client, team_member, key) -> None:
    client.force_login(team_member)
    with override_config(ZAUTH_BANNER_ENABLED=True, **{key: f"{HOSTILE} {HOSTILE_LINK}"}):
        _assert_payloads_inert(client.get(reverse("accounts:profile")).content.decode())


# --- refused when saved --------------------------------------------------------------------


def _page_errors(**changes) -> dict:
    """Validate the page form with everything filled in and the given changes.

    Returns:
        The form's errors.

    """
    data = {"title": "P", "slug": "p", "status": "draft", "nav_order": 0, "nav_location": "main_nav", **changes}
    return PageForm(data).errors


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["content", "hero_subtitle"])
@pytest.mark.parametrize("text", [HOSTILE, HOSTILE_LINK, "<center>x</center>"])
def test_a_page_with_html_is_not_saved(field, text) -> None:
    assert list(_page_errors(**{field: text})) == [field]


@pytest.mark.django_db
def test_a_page_error_names_the_card_or_item() -> None:
    good = {"title": "ok", "description": "**fine**", "link_url": "/page/help/", "link_text": "x"}
    errors = _page_errors(
        cards_above=json.dumps([good, {**good, "description": "<b>x</b>"}]),
        cards_below=json.dumps([{**good, "link_url": "javascript:alert(1)"}]),
        accordions=json.dumps([{"title": "x", "content": HOSTILE_LINK}]),
    )

    assert errors["cards_above"][0].startswith("Card 2: HTML isn't allowed here")
    assert errors["cards_below"][0].startswith("Card 1: javascript:alert(1) can't be used as the button's address")
    assert errors["accordions"][0].startswith("Item 1: javascript:alert(1) can't be used")
    assert _page_errors(cards_above=json.dumps([good]), content="[out](https://www.wtrl.racing)") == {}


@pytest.mark.django_db
def test_a_question_with_html_is_not_saved(client, event_admin, hostile_event) -> None:
    client.force_login(event_admin)
    url = reverse("events:signup_questions", args=[hostile_event.pk])

    response = client.post(url, {"label": "Agree to <b>this</b>?", "question_type": "text", "order": 1})

    assert "HTML isn&#x27;t allowed here" in response.content.decode()
    assert hostile_event.signup_questions.count() == 1


def test_event_text_is_checked_by_every_form() -> None:
    """The check is on the model field, so the Django admin has it as well as the event form."""
    for field in ("description", "signup_instructions"):
        with pytest.raises(ValidationError):
            Event._meta.get_field(field).run_validators(HOSTILE)


@pytest.mark.django_db
def test_a_setting_with_html_is_refused_and_the_text_handed_back(client, app_admin) -> None:
    client.force_login(app_admin)
    before = config.SITE_ANNOUNCEMENT
    section = next(
        name.lower().replace(" ", "_")
        for name, keys in settings.CONSTANCE_CONFIG_FIELDSETS.items()
        if "SITE_ANNOUNCEMENT" in keys
    )

    body = client.post(
        reverse("config_section_update", args=[section]),
        {"SITE_ANNOUNCEMENT": "<marquee>Race day</marquee>", "TEAM_NAME": "Renamed"},
    ).content.decode()

    assert before == config.SITE_ANNOUNCEMENT
    assert "SITE_ANNOUNCEMENT: HTML isn&#x27;t allowed here" in body
    assert "&lt;marquee&gt;Race day&lt;/marquee&gt;" in body  # still in the box, to be corrected


def test_every_setting_shown_as_markdown_is_checked_when_saved() -> None:
    """A new ``config.X|render_markdown`` has to be added to the list the settings page checks."""
    root = Path(settings.BASE_DIR)
    shown = {
        match.upper()
        for folder in ("templates", "theme/templates")
        for path in (root / folder).rglob("*.html")
        for match in re.findall(r"\{\{ *(?:config\.)?(\w+)\|render_markdown *\}\}", path.read_text())
    }
    # Passed to its template under another name.
    aliases = {"APPLICATION_FORM_INSTRUCTIONS": "REGISTRATION_FORM_INSTRUCTIONS"}

    assert {aliases.get(name, name) for name in shown} == SITE_MARKDOWN_SETTINGS
    assert set(settings.CONSTANCE_CONFIG) >= SITE_MARKDOWN_SETTINGS


# --- previews ------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["event_admin", "app_admin", "superuser"])
def test_the_preview_matches_what_is_saved(client, request, role) -> None:
    client.force_login(request.getfixturevalue(role))
    text = f"**bold** {HOSTILE} [out](https://www.wtrl.racing)"

    response = client.post(reverse("markdown_preview"), {"text": text})

    assert response.content.decode() == render_site_markdown(text)
    _assert_inert(response.content.decode())


def test_the_preview_is_for_people_who_can_edit(client, team_member) -> None:
    client.force_login(team_member)

    assert client.post(reverse("markdown_preview"), {"text": "x"}).status_code == 403


def test_no_page_renders_markdown_in_the_browser_or_unsanitised() -> None:
    """Each of these would put text on a page without the sanitiser."""
    root = Path(settings.BASE_DIR)
    for folder in ("templates", "theme/templates"):
        for path in (root / folder).rglob("*.html"):
            if path.name != "config_settings.html":  # not rendered by any view
                assert "marked.parse(" not in path.read_text(), path
    for folder in ("apps", "gotta_bike_platform"):
        for path in (root / folder).rglob("*.py"):
            if path.name not in ("markdown_safe.py", Path(__file__).name):
                assert "markdown.markdown(" not in path.read_text(), path
