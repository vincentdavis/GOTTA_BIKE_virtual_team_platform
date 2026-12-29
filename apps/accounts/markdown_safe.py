"""Markdown rendering for everything people type into the site.

Python-Markdown passes raw HTML and any link address straight through, so its output is never
put in a page as it comes. There are two renderers, by who wrote the text:

* :func:`render_untrusted_markdown` -- text an ordinary rider can type: ticket details and
  resolutions, membership-application messages, availability-grid descriptions.
* :func:`render_site_markdown` -- text written by the people who run the site: site pages, event
  descriptions and signup instructions, signup questions, announcements. It allows more (images,
  code highlighting, heading anchors), but it is **Markdown only**. HTML shows as the characters
  that were typed, and so does nothing.

"Written by staff" is not a reason to skip this: what one person writes is read by people with more
access than the writer has.

Both end in an allowlist sanitiser, which is the actual guard: it runs last, on the finished HTML,
every time the text is shown. That covers text saved before a rule existed and text saved by any
route. :func:`validate_site_markdown` and friends refuse the same things when the text is saved, so
the author is told rather than left wondering why a link is dead -- a courtesy, not the protection.

The rider allowlist is deliberately narrow: basic formatting, lists, tables, code,
blockquotes and links. Notably absent:

* ``img`` -- markdown image syntax is dropped. A remote image in rider-authored text
  would report the reader's IP and user agent to an arbitrary third-party host every
  time an admin opened the page.
* ``style`` attributes and every ``on*`` handler -- neither is on the allowlist, and
  ``allowed_css_properties`` is empty, so inline CSS is dropped even if ``style``
  were ever allowed.
* ``script`` / ``style`` subtrees, which are dropped whole rather than unwrapped, so
  their text payload is not re-emitted as visible content.

Links keep only ``http``, ``https`` and ``mailto`` URLs (plus site-relative ones and
same-page fragments, which carry no scheme); anything else -- ``javascript:``,
``data:``, ``vbscript:`` -- loses its ``href`` and the anchor is left inert. Surviving
links in rider text are hardened with ``rel="noopener noreferrer nofollow"``.
"""

import functools
from html import unescape
from typing import TYPE_CHECKING
from urllib.parse import SplitResult, urlsplit

import markdown
from django.conf import settings
from django.core.exceptions import ValidationError
from django.http.request import validate_host
from justhtml import JustHTML, SanitizationPolicy, UrlPolicy, UrlRule
from markdown.extensions import Extension
from markdown.inlinepatterns import HTML_RE, InlineProcessor
from markdown.treeprocessors import Treeprocessor

from gotta_bike_platform.url_utils import LINK_SCHEMES, site_url

if TYPE_CHECKING:
    import re
    from xml.etree.ElementTree import Element

#: Extensions both renderers use, so rider text and site text read the same way.
MARKDOWN_EXTENSIONS = ("nl2br", "sane_lists", "tables")

_ALLOWED_TAGS = frozenset(
    {
        # Block + inline formatting
        "p", "br", "hr", "blockquote", "pre", "code",
        "strong", "b", "em", "i", "u", "s", "del", "ins", "mark", "small", "sub", "sup",
        # Headings
        "h1", "h2", "h3", "h4", "h5", "h6",
        # Lists
        "ul", "ol", "li",
        # Tables
        "table", "caption", "thead", "tbody", "tfoot", "tr", "th", "td",
        # Links
        "a",
    },
)

#: Containers whose text payload must not survive as visible content.
_DROP_CONTENT_TAGS = frozenset(
    {"script", "style", "svg", "math", "iframe", "object", "embed", "template", "noscript", "textarea", "title"},
)

UNTRUSTED_HTML_POLICY = SanitizationPolicy(
    allowed_tags=_ALLOWED_TAGS,
    # Every tag not listed here gets no attributes at all -- which is what keeps
    # `on*` handlers, `style`, `target` and `class` out without enumerating them.
    allowed_attributes={
        "a": frozenset({"href", "title"}),
        "th": frozenset({"colspan", "rowspan"}),
        "td": frozenset({"colspan", "rowspan"}),
    },
    url_policy=UrlPolicy(
        # Deny by default: a URL attribute with no rule below is dropped.
        default_handling="strip",
        allow_rules={
            # `handling="allow"` is what lets a *valid* URL through; without it the
            # policy default ("strip") would drop even an allowed https href.
            ("a", "href"): UrlRule(allowed_schemes=LINK_SCHEMES, handling="allow"),
        },
    ),
    force_link_rel=frozenset({"noopener", "noreferrer", "nofollow"}),
    drop_content_tags=_DROP_CONTENT_TAGS,
    allowed_css_properties=frozenset(),
    drop_comments=True,
    drop_doctype=True,
    # Keep the text inside a disallowed tag, drop the tag itself.
    disallowed_tag_handling="unwrap",
    # Remove/drop unsafe constructs and keep going, rather than raising mid-render.
    unsafe_handling="strip",
)


def render_untrusted_markdown(value: str) -> str:
    """Render user-authored markdown and sanitise the resulting HTML.

    Args:
        value: Markdown text written by an ordinary user.

    Returns:
        Sanitised HTML. Not marked safe -- callers that put it in a template must
        do that themselves (see the ``render_markdown_untrusted`` filter).

    """
    if not value:
        return ""
    html = markdown.markdown(value, extensions=list(MARKDOWN_EXTENSIONS))
    return JustHTML(html, fragment=True, sanitize=True, policy=UNTRUSTED_HTML_POLICY).to_html(pretty=False)


#: Extra syntax for site pages. ``extra`` is spelled out rather than used whole because two of its
#: parts undo "Markdown only": ``attr_list`` puts any attribute on any element (``{: onclick=... }``)
#: and ``md_in_html`` brings HTML blocks back.
PAGE_EXTENSIONS = (
    "abbr",
    "codehilite",
    "def_list",
    "fenced_code",
    "footnotes",
    "nl2br",
    "tables",
    "toc",
)

_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")

SITE_HTML_POLICY = SanitizationPolicy(
    allowed_tags=_ALLOWED_TAGS | {"img", "abbr", "dl", "dt", "dd", "div", "span"},
    # The ids and classes come from the extensions above (heading anchors, footnotes, code
    # highlighting): with HTML and attribute lists off, an author cannot write either.
    allowed_attributes={
        "a": frozenset({"href", "title", "target", "class"}),
        "img": frozenset({"src", "alt", "title"}),
        "abbr": frozenset({"title"}),
        # Column alignment, which the tables extension writes as text-align.
        "th": frozenset({"style"}),
        "td": frozenset({"style"}),
        "div": frozenset({"class"}),
        "span": frozenset({"class"}),
        "pre": frozenset({"class"}),
        "code": frozenset({"class"}),
        "sup": frozenset({"id"}),
        "li": frozenset({"id"}),
        **{tag: frozenset({"id"}) for tag in _HEADINGS},
    },
    url_policy=UrlPolicy(
        default_handling="strip",
        allow_rules={
            ("a", "href"): UrlRule(allowed_schemes=LINK_SCHEMES, handling="allow"),
            ("img", "src"): UrlRule(allowed_schemes=frozenset({"http", "https"}), handling="allow"),
        },
    ),
    # No nofollow, unlike rider text: these are the team's own links.
    force_link_rel=frozenset({"noopener"}),
    drop_content_tags=_DROP_CONTENT_TAGS,
    allowed_css_properties=frozenset({"text-align"}),
    drop_comments=True,
    drop_doctype=True,
    disallowed_tag_handling="unwrap",
    unsafe_handling="strip",
)

#: Real tag names, so a save is refused for "<center>" but not for "/link <username>". Only the
#: message depends on it: anything in angle brackets shows as text whether or not it is listed.
_HTML_TAGS = frozenset(
    """
    a abbr acronym address applet area article aside audio b base basefont bdi bdo bgsound big blink
    blockquote body br button canvas caption center cite code col colgroup data datalist dd del details
    dfn dialog dir div dl dt em embed fieldset figcaption figure font footer form frame frameset h1 h2
    h3 h4 h5 h6 head header hr html i iframe image img input ins kbd label legend li link main map mark
    marquee math menu meta meter nav noframes noscript object ol optgroup option output p param picture
    plaintext pre progress q s samp script search section select slot small source span strike strong
    style sub summary sup svg table tbody td template textarea tfoot th thead time title tr track tt u
    ul var video wbr xmp
    """.split()  # noqa: SIM905  # a hundred and forty names read better as a paragraph than as a list
)


class _HtmlSeen(InlineProcessor):
    """Note the HTML tags in the text and leave them in it, to be shown as typed.

    Stands where Python-Markdown's own HTML pattern was, after code spans and ``<https://...>``
    links have been taken out, so neither of those is mistaken for a tag.
    """

    def handleMatch(self, m: re.Match[str], data: str) -> tuple[None, None, None]:  # Markdown's name
        """Record the tag's name; matching nothing keeps the characters as text.

        Returns:
            Markdown's "no match here".

        """
        name = m.group(2).strip("/").split()[0].rstrip("/").lower()
        if name.startswith("!--") or name in _HTML_TAGS:
            self.md.html_seen.setdefault("<!-- -->" if name.startswith("!--") else f"<{name}>")
        return None, None, None


class _OutsideLinks(Treeprocessor):
    """Open links to other sites in a new tab, which Markdown has no way to ask for."""

    def run(self, root: Element) -> None:
        """Mark every link whose host is not one of ours."""
        for link in root.iter("a"):
            parts = _split_url(unescape(link.get("href", "")))
            if parts is None or parts.scheme.lower() not in ("http", "https") or not parts.hostname:
                continue
            if not validate_host(parts.hostname, settings.ALLOWED_HOSTS):
                link.set("target", "_blank")


def _split_url(url: str) -> SplitResult | None:
    """Split an address, or return None for one too malformed to split.

    Returns:
        The ``SplitResult``, or None.

    """
    try:
        return urlsplit(url)
    except ValueError:  # e.g. an unclosed "[" in the host
        return None


class _MarkdownOnly(Extension):
    """Turn HTML off: what is typed as a tag is shown as text."""

    def extendMarkdown(self, md: markdown.Markdown) -> None:  # Markdown's name
        """Drop both of Markdown's HTML passes, block and inline."""
        md.html_seen = {}
        md.preprocessors.deregister("html_block")
        md.inlinePatterns.deregister("html")
        md.inlinePatterns.register(_HtmlSeen(HTML_RE, md), "html", 90)
        md.treeprocessors.register(_OutsideLinks(md), "outside_links", 5)


def _convert_site_markdown(value: str, *, page: bool) -> tuple[str, list[str]]:
    """Convert to HTML that still needs sanitising, and list the HTML tags the text held.

    Returns:
        The HTML and the tags, in the order they appear.

    """
    md = markdown.Markdown(extensions=[*(PAGE_EXTENSIONS if page else MARKDOWN_EXTENSIONS), _MarkdownOnly()])
    return md.convert(value), list(md.html_seen)


@functools.lru_cache(maxsize=1024)
def _render_site_markdown(value: str, page: bool) -> str:
    """Render one string; the output depends on nothing else, so the same text is rendered once.

    The signup table repeats a question's label in every rider's Answers cell, and the
    announcement is on every page.

    Returns:
        Sanitised HTML.

    """
    html, _ = _convert_site_markdown(value, page=page)
    return JustHTML(html, fragment=True, sanitize=True, policy=SITE_HTML_POLICY).to_html(pretty=False)


def render_site_markdown(value: object, *, page: bool = False) -> str:
    """Render Markdown written by the people who run the site. HTML in it shows as text.

    Args:
        value: The Markdown.
        page: Whether this is the body of a site page, which also gets code blocks, footnotes and
            heading anchors.

    Returns:
        Sanitised HTML. Not marked safe -- see the ``render_markdown`` filter.

    """
    return _render_site_markdown(str(value), page) if value else ""


def site_markdown_problems(value: object, *, page: bool = False) -> list[str]:
    """List what :func:`render_site_markdown` would refuse to show as the author meant it.

    Reads the converted text rather than the source, so an example in a code span is not mistaken
    for HTML and an address is judged as a browser would see it.

    Args:
        value: The Markdown.
        page: As for :func:`render_site_markdown`.

    Returns:
        One sentence per kind of problem, for the author to read; empty when there is none.

    """
    if not value:
        return []
    html, tags = _convert_site_markdown(str(value), page=page)
    problems = []
    if tags:
        problems.append(
            f"HTML isn't allowed here, only Markdown. Take out {_listed(tags)}, or use `backticks` to show a "
            "tag as text. A link is written [text](https://example.com)."
        )
    document = JustHTML(html, fragment=True, sanitize=False)
    addresses = [link.attrs.get("href") for link in document.query("a[href]")]
    images = [image.attrs.get("src") for image in document.query("img[src]")]
    refused = [url for url in addresses if url and not site_url(url)]
    refused += [url for url in images if url and (not site_url(url) or url.strip().lower().startswith("mailto:"))]
    if refused:
        problems.append(f"{_listed(dict.fromkeys(refused))} can't be used as a link or image address. {LINK_HELP}")
    return problems


#: The Constance settings the site shows through ``render_markdown``. Other long settings are
#: Discord messages, which have their own syntax and never reach a page.
SITE_MARKDOWN_SETTINGS = frozenset({
    "REGISTRATION_FORM_INSTRUCTIONS",
    "SITE_ANNOUNCEMENT",
    "VERIFICATION_FORM_MESSAGE",
    "ZAUTH_BANNER_MESSAGE",
})

#: Said wherever an address is refused, so the pages and their card buttons explain it alike.
LINK_HELP = "Use a web address (https://...), an email (mailto:...) or a page on this site (/page/...)."


def _listed(items) -> str:
    """Name up to three things, then say how many more there are.

    Returns:
        E.g. "<center>, <br> and 2 more".

    """
    names = [item if len(item) <= 60 else f"{item[:60]}..." for item in items]
    if len(names) > 3:
        names[3:] = [f"{len(names) - 3} more"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def validate_site_markdown(value: object) -> None:
    """Refuse HTML and unusable addresses in site text. A model-field validator.

    Raises:
        ValidationError: Saying what to take out.

    """
    if problems := site_markdown_problems(value):
        raise ValidationError(problems)


def validate_page_markdown(value: object) -> None:
    """Refuse HTML and unusable addresses in the body of a site page. A model-field validator.

    Raises:
        ValidationError: Saying what to take out.

    """
    if problems := site_markdown_problems(value, page=True):
        raise ValidationError(problems)
