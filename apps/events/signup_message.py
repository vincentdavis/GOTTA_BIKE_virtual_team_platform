"""The Discord message posted when a rider signs up: which fields it can carry, and its text.

Posted to the event's ``signup_notification_channel_id``. The fields on offer are the signup
download's (``signup_export.export_groups``), so the message, the CSV and the signup table read
the same figures from the same place, less the ones that make no sense here: email is personal
and never offered, and squads, the event role and the time of signing up say nothing about a
rider who has just signed up.

``Event.signup_message_fields`` holds the chosen keys, or None until somebody chooses, which
means :data:`DEFAULT_KEYS`. Three kinds of key exist besides the download's own:
:data:`PROFILE_LINK`, ``q<pk>`` for one signup question, and :data:`ALL_QUESTIONS`, which also
covers questions added later.

A rider who changes an answer the message shows gets a second post headed "Updated", with the
changed lines marked (:func:`changed_keys`). What riders typed is escaped and trimmed, and the
sender switches mentions off, so an answer can neither ping anyone nor break the message.

The page that chooses the fields is in ``signup_message_views``.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, replace
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING

from django.utils.html import strip_tags

from apps.accounts.markdown_safe import render_site_markdown
from apps.events import rider_stats, signup_export
from apps.events.availability_post import _plain as escape_markdown
from apps.events.models import SignupQuestion
from apps.events.signup_export import ExportColumn, ExportGroup, ExportRow
from apps.rider_data.models import CURVE_DURATIONS, RiderProfile
from apps.rider_data.services import to_row

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from apps.events.models import Event, EventSignup

PROFILE_LINK = "profile_link"
ALL_QUESTIONS = "all_questions"

RIDER_GROUP = "rider"
QUESTIONS_GROUP = "questions"

#: What the message carries until somebody chooses: what it carried before it could be chosen.
#: Name is not a choice; it is always there and always links to the rider's profile.
DEFAULT_KEYS = frozenset({
    "timezone",
    "squad_gender",
    "zp_category",
    "zp_category_w",
    "velo1",
    "velo1_cat",
    "velo1_cat_w",
})

#: The download's columns the message doesn't offer (see the module docstring).
_NOT_OFFERED = frozenset({signup_export.NAME, signup_export.EMAIL, "event_role", "squads", "signed_up"})

#: Watts beside W/kg over the same effort: dividing one by the other is the rider's weight.
_WEIGHT_PAIRS = (
    ("ftp", "wkg"),
    ("zftp", "zftp_wkg"),
    ("zmap", "zmap_wkg"),
    *((f"zr_w_{seconds}", f"zr_wkg_{seconds}") for seconds, _ in CURVE_DURATIONS),
)

#: Discord refuses a message over 2,000 characters; the rest is room for the closing line.
MAX_LENGTH = 1900
MAX_VALUE_LENGTH = 200
MAX_LABEL_LENGTH = 100


def _zwift_account(row: ExportRow) -> str:
    """Say whether the rider's Zwift account is verified, and how.

    The download's Zauth column leaves an unverified rider blank, and a blank field is left out
    of the message; here "not verified" is the answer worth reading.

    Args:
        row: The rider.

    Returns:
        "Verified (Zauth)", "Verified (<other method>)" or "Not verified".

    """
    user = row.user
    if user.is_zauth_verified:
        return "Verified (Zauth)"
    if user.zwid_verified:
        return f"Verified ({user.get_zwid_verification_method_display() or 'other'})"
    return "Not verified"


def question_key(question: SignupQuestion) -> str:
    """Return the key of one signup question's answer, as the download names it.

    Args:
        question: The question.

    Returns:
        ``q<pk>``.

    """
    return f"q{question.pk}"


def question_label(question: SignupQuestion) -> str:
    """Return a question as plain text; organisers may write it in Markdown.

    Args:
        question: The question.

    Returns:
        Its text on one line, without markup.

    """
    return _one_line(html.unescape(strip_tags(render_site_markdown(question.label))), MAX_LABEL_LENGTH)


def field_groups(event: Event, questions: Iterable[SignupQuestion]) -> tuple[ExportGroup, ...]:
    """Return every field this event's message can carry, grouped, in message order.

    Args:
        event: The event; one that offers no timezones has no Timezone field, and one that
            doesn't ask for a squad gender has no Squad Gender field.
        questions: Its active signup questions.

    Returns:
        The rider's own details first, then the signup questions, then the figures.

    """
    questions = list(questions)
    left_out = _NOT_OFFERED if event.timezone_options else _NOT_OFFERED | {"timezone"}
    labels = {question_key(question): question_label(question) for question in questions}
    groups = {}
    for group in signup_export.export_groups(event, questions):
        columns = [column for column in group.columns if column.key not in left_out]
        if group.key == RIDER_GROUP:
            columns.insert(0, ExportColumn(PROFILE_LINK, "View profile link", lambda _row: ""))
        elif group.key == QUESTIONS_GROUP:
            columns = [replace(column, header=labels[column.key]) for column in columns]
        columns = [
            replace(column, header="Zwift account", label="", read=_zwift_account) if column.key == "zauth" else column
            for column in columns
        ]
        groups[group.key] = replace(group, columns=tuple(columns))
    first = [groups.pop(key) for key in (RIDER_GROUP, QUESTIONS_GROUP) if key in groups]
    return (*first, *groups.values())


def valid_keys(event: Event, questions: Iterable[SignupQuestion], keys: Iterable[str]) -> list[str]:
    """Keep the keys this event offers, in message order.

    With :data:`ALL_QUESTIONS` among them the single questions are dropped, as it covers them.

    Args:
        event: The event.
        questions: Its active signup questions.
        keys: Keys from a form or from the event.

    Returns:
        The keys to store or use.

    """
    wanted = set(keys)
    kept = []
    for group in field_groups(event, questions):
        if group.key == QUESTIONS_GROUP and ALL_QUESTIONS in wanted:
            kept.append(ALL_QUESTIONS)
            continue
        kept += [column.key for column in group.columns if column.key in wanted]
    return kept


def chosen_keys(event: Event, questions: Iterable[SignupQuestion]) -> list[str]:
    """Return the event's chosen fields, or the usual ones when nobody has chosen.

    Args:
        event: The event.
        questions: Its active signup questions.

    Returns:
        The keys, in message order.

    """
    stored = event.signup_message_fields
    return valid_keys(event, questions, DEFAULT_KEYS if stored is None else stored)


def copy_fields(
    source: Event, source_questions: Iterable[SignupQuestion], target: Event, target_questions: Iterable[SignupQuestion]
) -> tuple[list[str], int]:
    """Work out one event's chosen fields as another event's keys.

    A signup question belongs to one event, so a chosen one is matched by its wording.

    Args:
        source: The event to copy from.
        source_questions: Its active signup questions.
        target: The event to copy to.
        target_questions: Its active signup questions.

    Returns:
        ``(keys for the target, how many chosen fields it doesn't have)``.

    """
    target_questions = list(target_questions)
    by_wording = {question_label(question).casefold(): question_key(question) for question in target_questions}
    wording = {question_key(question): question_label(question).casefold() for question in source_questions}
    chosen = chosen_keys(source, source_questions)
    wanted = [by_wording.get(wording[key], "") if key in wording else key for key in chosen]
    keys = valid_keys(target, target_questions, wanted)
    return keys, len(chosen) - len(keys)


def reveals_weight(keys: Collection[str]) -> bool:
    """Whether the chosen figures let a reader work out a rider's weight.

    Args:
        keys: The chosen keys.

    Returns:
        True when watts and W/kg for the same effort are both chosen.

    """
    return any(watts in keys and per_kg in keys for watts, per_kg in _WEIGHT_PAIRS)


# --- what changed --------------------------------------------------------------------------------


def answers_of(signup: EventSignup) -> dict[str, object]:
    """Note what a rider answered, by field key, to compare after they edit it.

    Args:
        signup: The signup.

    Returns:
        Their timezones, squad genders, notes and question answers; blanks are left out.

    """
    answers = {
        "timezone": sorted(signup.signup_timezone or []),
        "squad_gender": sorted(signup.signup_squad_gender or []),
        "notes": signup.notes,
        **{f"q{pk}": answer for pk, answer in (signup.custom_answers or {}).items()},
    }
    return {key: answer for key, answer in answers.items() if answer}


def changed_keys(event: Event, questions: Iterable[SignupQuestion], before: dict, after: dict) -> list[str]:
    """List the answers a rider changed that the event's message shows.

    Args:
        event: The event.
        questions: Its active signup questions.
        before: :func:`answers_of` the signup before the edit.
        after: The same, after it.

    Returns:
        The changed keys; empty when nobody reading the channel would see a difference.

    """
    questions = list(questions)
    shown = set(chosen_keys(event, questions))
    if ALL_QUESTIONS in shown:
        shown |= {question_key(question) for question in questions}
    return sorted(key for key in shown if before.get(key) != after.get(key))


# --- the message ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    """One line of the message, unescaped: a label and what follows it."""

    label: str
    value: str
    changed: bool = False

    @property
    def heading(self) -> str:
        """The label with a colon, unless it already ends in punctuation of its own."""
        return self.label if self.label.endswith(("?", ":", "!")) else f"{self.label}:"


@dataclass(frozen=True)
class SignupMessage:
    """A signup message, ready to send (:meth:`discord`) or to show on the page.

    Attributes:
        event_title: The event's title.
        rider: The rider's name.
        profile_url: Their profile in the app, or "".
        profile_link: Whether to add a separate "View profile" link.
        lines: The chosen fields that have something to say.
        updated: The rider changed their answers, rather than signing up.
        left_out: How many lines didn't fit in one Discord message.

    """

    event_title: str
    rider: str
    profile_url: str
    profile_link: bool
    lines: tuple[Line, ...]
    updated: bool = False
    left_out: int = 0

    @property
    def heading(self) -> str:
        """The first line, without its emoji."""
        return f"{'Updated' if self.updated else 'New'} signup — {self.event_title}"

    @property
    def emoji(self) -> str:
        """What the first line starts with."""
        return "✏️" if self.updated else "📝"

    @property
    def closing(self) -> str:
        """The last line of a message that was cut short, or ""."""
        if not self.left_out:
            return ""
        return f"…and {self.left_out} more line{'' if self.left_out == 1 else 's'} that didn't fit."

    def discord(self) -> str:
        """Write the message in Discord's Markdown.

        Returns:
            The text to post.

        """
        rider = escape_markdown(self.rider)
        if self.profile_url:
            rider = f"[{rider}]({self.profile_url})"
            if self.profile_link:
                rider += f" · [View profile]({self.profile_url})"
        rows = [f"{self.emoji} **{escape_markdown(self.heading)}**", f"Rider: {rider}"]
        rows += [
            f"**{escape_markdown(line.heading)}** {escape_markdown(line.value)}{' *(changed)*' if line.changed else ''}"
            for line in self.lines
        ]
        if self.closing:
            rows.append(self.closing)
        return "\n".join(rows)


def _one_line(text: str, limit: int) -> str:
    """Put text on one line and trim it.

    Args:
        text: The text.
        limit: The most characters to keep, the ellipsis included.

    Returns:
        The trimmed text.

    """
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _value(value: object) -> str:
    """Write one field's value: figures without trailing zeros, text on one trimmed line.

    Args:
        value: What the column read.

    Returns:
        The text; "" when there is nothing to show.

    """
    if value is None:
        return ""
    if isinstance(value, float | Decimal):
        return f"{float(value):g}"
    return _one_line(str(value), MAX_VALUE_LENGTH)


def _answer(row: ExportRow, question: SignupQuestion) -> str:
    """Write a rider's answer to one question.

    An unticked yes/no box is stored as no answer at all, and reads "No".

    Args:
        row: The rider.
        question: The question.

    Returns:
        The answer, or "" when a question of another type wasn't answered.

    """
    answer = _value(row.answers.get(question.pk, ""))
    if not answer and question.question_type == SignupQuestion.Type.BOOLEAN:
        return "No"
    return answer


def build_message(
    event: Event,
    questions: Iterable[SignupQuestion],
    entry: dict,
    *,
    keys: Iterable[str] | None = None,
    profile_url: str = "",
    changed: Collection[str] | None = None,
) -> SignupMessage:
    """Build the message about one rider's signup.

    The rider's own details and each question get a line; a group of figures shares one. A
    field with nothing in it is left out, unless clearing it is what the rider changed.

    Args:
        event: The event.
        questions: Its active signup questions.
        entry: The rider, enriched by ``views._enrich_signups``.
        keys: The fields to show; None for the event's own choice.
        profile_url: Absolute URL of the rider's profile in the app.
        changed: The keys the rider just changed; None when they are signing up.

    Returns:
        The message, cut short if it would be more than Discord takes.

    """
    questions = list(questions)
    chosen = set(chosen_keys(event, questions) if keys is None else valid_keys(event, questions, keys))
    changes = set(changed or ())
    row = ExportRow(entry)
    lines: list[Line] = []

    def add(key: str, label: str, value: str) -> None:
        if value or key in changes:
            lines.append(Line(label, value or "none", changed=key in changes))

    for group in field_groups(event, questions):
        if group.key == QUESTIONS_GROUP:
            for question in questions:
                if ALL_QUESTIONS in chosen or question_key(question) in chosen:
                    add(question_key(question), question_label(question), _answer(row, question))
            continue
        columns = [column for column in group.columns if column.key in chosen and column.key != PROFILE_LINK]
        if group.key == RIDER_GROUP:
            for column in columns:
                value = _value(column.read(row))
                add(column.key, column.header, value.capitalize() if column.key == "gender" else value)
            continue
        figures = [f"{column.choice_label} {value}" for column in columns if (value := _value(column.read(row)))]
        if figures:
            lines.append(Line(group.title, " · ".join(figures)))

    user = entry["user"]
    message = SignupMessage(
        event_title=event.title,
        rider=user.get_full_name() or user.discord_nickname or user.discord_username or user.username,
        profile_url=profile_url,
        profile_link=PROFILE_LINK in chosen,
        lines=tuple(lines),
        updated=changed is not None,
    )
    while message.lines and len(message.discord()) > MAX_LENGTH:
        message = replace(message, lines=message.lines[:-1], left_out=message.left_out + 1)
    return message


# --- the example on the page --------------------------------------------------------------------

# A made-up rider with a figure in every field, so whatever is ticked shows up in the preview.
_EXAMPLE_PROFILE = {
    "zwid": 1234567,
    "identity": {"name": "Alex Example", "gender": "female", "age": "Vet"},
    "category": {"open": "B", "women": "A", "racing": "Emerald", "racing_women": "Diamond"},
    "ratings": {
        "velo": 1582,
        "rating_max30": 1610,
        "rating_max90": 1655,
        "category_max30": "Emerald",
        "category_max90": "Ruby",
        "category_women_max30": "Diamond",
        "category_women_max90": "Diamond",
        "compound_score": 1120,
    },
    "phenotype": {
        "value": "Climber",
        "scores": {"sprinter": 41.2, "puncheur": 63.5, "pursuiter": 58.1, "climber": 82.4, "tt": 70.3},
    },
    "power": {
        "cp": 238,
        "awc": 16400,
        "curve_w": {"5": 720, "15": 610, "30": 505, "60": 410, "120": 335, "300": 290, "1200": 252},
        "curve_wkg": {"5": 12.0, "15": 10.17, "30": 8.42, "60": 6.83, "120": 5.58, "300": 4.83, "1200": 4.2},
    },
    "velo2": {
        "race": 642,
        "race_max30": 655,
        "race_max90": 671,
        "category": "Emerald",
        "category_max30": "Emerald",
        "category_max90": "Ruby",
        "category_women": "Diamond",
        "category_women_max30": "Diamond",
        "category_women_max90": "Diamond",
        "factors": {
            "sprint": 540, "punch": 601, "climb": 712, "timeTrial": 655, "endurance": 630, "pursuit": 618,
        },
    },
    "seed": {
        "race": 628,
        "timeTrial": 640,
        "factors": {
            "sprint": 530, "punch": 590, "climb": 700, "timeTrial": 645, "endurance": 620, "pursuit": 610,
        },
    },
    "handicaps": {"flat": 12.5, "rolling": 3.1, "hilly": -8.4, "mountainous": -21.7},
    "race_counts": {"finishes": 84, "wins": 6, "podiums": 19, "dnfs": 3},
    "has_account": {"zwiftracing": True},
}  # fmt: skip


def _example_answer(question: SignupQuestion) -> str:
    """Answer a question for the example rider.

    Args:
        question: The question.

    Returns:
        An answer of its type.

    """
    if question.question_type == SignupQuestion.Type.BOOLEAN:
        return "Yes"
    if question.question_type == SignupQuestion.Type.TEXT:
        return "Example answer"
    count = 2 if question.question_type == SignupQuestion.Type.MULTI else 1
    return ", ".join(str(option) for option in (question.options or ["Example answer"])[:count])


def example_entry(event: Event, questions: Iterable[SignupQuestion]) -> dict:
    """Build the made-up rider the preview and the test message are about.

    Args:
        event: The event, whose own timezones and squad genders the rider picks from.
        questions: Its active signup questions.

    Returns:
        An entry shaped like ``views._enrich_signups``'s, never saved.

    """
    profile = RiderProfile(**(to_row(_EXAMPLE_PROFILE) or {}))
    return {
        "user": SimpleNamespace(
            get_full_name=lambda: "Alex Example",
            discord_username="alexrides",
            is_zauth_verified=True,
        ),
        "signup": SimpleNamespace(
            signup_timezone=list(event.timezone_options or [])[:1],
            signup_squad_gender=list(event.squad_gender_options or [])[:1],
            notes="Can race most weeks, but not in March.",
        ),
        "zwid": profile.zwid,
        "gender": profile.gender,
        "is_race_ready": True,
        "is_extra_verified": False,
        "zp_category": "B",
        "zp_category_w": "A",
        "zp_ftp": 245,
        "wkg": Decimal("4.08"),
        "z_ftp": Decimal(249),
        "z_ftp_wkg": 4.15,
        "z_map": Decimal(301),
        "z_map_wkg": 5.02,
        **rider_stats.zr_fields(profile, gender=profile.gender),
        "rider_profile": profile,
        "custom_answers": [{"question": question, "display": _example_answer(question)} for question in questions],
    }
