"""The event signup form: what a rider sent, what is missing, and what to show them.

One form serves signing up and editing a signup, in the dialogs on the event page. It is sent in
the background (htmx), so a refusal lands in the open dialog with every answer still filled in
and every gap marked, rather than as a page reload that closes the dialog and empties it.

``read_answers`` checks a POST, ``form_context`` is what ``events/_signup_form.html`` renders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from django.urls import reverse

from apps.events.models import EventSignup, SignupQuestion
from apps.events.signup_message import question_label
from apps.events.signup_questions import active_questions, build_question_fields, field_name, parse_custom_answers

if TYPE_CHECKING:
    from django.http import QueryDict

    from apps.events.models import Event

# What to do about a question with no answer, shown beside it.
_WHAT_TO_DO = {
    SignupQuestion.Type.TEXT: "Enter an answer",
    SignupQuestion.Type.SINGLE: "Choose one",
    SignupQuestion.Type.MULTI: "Choose at least one",
    SignupQuestion.Type.BOOLEAN: "Tick the box to continue",
}


@dataclass(frozen=True)
class SignupProblem:
    """One thing wrong with a sent signup form.

    Attributes:
        name: The POST name of the field it is about.
        label: The question, as plain text.
        what_to_do: What to do about it, shown beside the question.
        sentence: The same on its own, for a message away from the form.

    """

    name: str
    label: str
    what_to_do: str
    sentence: str


@dataclass
class SignupAnswers:
    """A sent signup form, read and checked.

    Attributes:
        signup_timezone: The timezones picked, of those the event offers.
        signup_squad_gender: The squad genders picked, of those the event offers.
        notes: The rider's notes.
        custom_answers: Answers to the event's own questions, as the signup stores them.
        problems: What has to be put right before it can be saved, in the form's order.

    """

    signup_timezone: list[str] = field(default_factory=list)
    signup_squad_gender: list[str] = field(default_factory=list)
    notes: str = ""
    custom_answers: dict = field(default_factory=dict)
    problems: list[SignupProblem] = field(default_factory=list)

    def values(self) -> dict:
        """Return the answers by ``EventSignup`` field, for saving.

        Returns:
            Field name to value.

        """
        return {
            "signup_timezone": self.signup_timezone,
            "signup_squad_gender": self.signup_squad_gender,
            "notes": self.notes,
            "custom_answers": self.custom_answers,
        }


def _asks_timezone(event: Event) -> bool:
    return bool(event.timezone_options)


def _asks_squad_gender(event: Event) -> bool:
    return bool(event.squad_gender_required and event.squad_gender_options)


def _read_choices(
    post: QueryDict, name: str, label: str, options: list[str], *, required: bool, missing: str, invalid: str
) -> tuple[list[str], list[SignupProblem]]:
    """Read one of the form's own checkbox groups.

    Args:
        post: The POST data.
        name: The group's POST name.
        label: The group's heading.
        options: What the event offers.
        required: Whether one has to be picked.
        missing: The sentence for nothing picked.
        invalid: The sentence for a pick the event no longer offers.

    Returns:
        The valid picks, and what is wrong (at most one problem).

    """
    sent = post.getlist(name)
    chosen = [value for value in sent if value in options]
    if len(chosen) < len(sent):
        # The organisers changed the options while the form was open: drop the pick, say so.
        return chosen, [SignupProblem(name, label, "These choices have changed. Choose again", invalid)]
    if required and not chosen:
        return chosen, [SignupProblem(name, label, _WHAT_TO_DO[SignupQuestion.Type.MULTI], missing)]
    return chosen, []


def read_answers(event: Event, post: QueryDict, *, existing: dict | None = None) -> SignupAnswers:
    """Read a sent signup form, checking every question rather than stopping at the first gap.

    Args:
        event: The event.
        post: The POST data.
        existing: The signup's stored ``custom_answers`` when it is being edited.

    Returns:
        The answers, with anything to put right in ``problems``.

    """
    answers = SignupAnswers(notes=post.get("notes", "").strip())
    if _asks_timezone(event):
        answers.signup_timezone, problems = _read_choices(
            post,
            "signup_timezone",
            "Timezone",
            event.timezone_options,
            required=event.timezone_required,
            missing="Please select at least one timezone.",
            invalid="Invalid timezone selection.",
        )
        answers.problems += problems
    if _asks_squad_gender(event):
        answers.signup_squad_gender, problems = _read_choices(
            post,
            "signup_squad_gender",
            "Squad Gender Preference",
            event.squad_gender_options,
            required=True,
            missing="Please select at least one squad gender preference.",
            invalid="Invalid squad gender preference selection.",
        )
        answers.problems += problems
    answers.custom_answers, missing = parse_custom_answers(event, post, existing=existing)
    for question in missing:
        label = question_label(question)
        verb = "confirm" if question.question_type == SignupQuestion.Type.BOOLEAN else "answer"
        answers.problems.append(
            SignupProblem(
                field_name(question),
                label,
                _WHAT_TO_DO[SignupQuestion.Type(question.question_type)],
                f'Please {verb} "{label}".',
            )
        )
    return answers


def form_context(
    event: Event,
    signup: EventSignup | None,
    *,
    questions: list[SignupQuestion] | None = None,
    sent: SignupAnswers | None = None,
    error: str = "",
    error_link: tuple[str, str] | None = None,
) -> dict:
    """Describe the signup form for ``events/_signup_form.html``.

    Args:
        event: The event.
        signup: The rider's signup, if they have one. A registered one is being edited; a
            withdrawn one only fills in the event's own questions.
        questions: The event's questions, when the caller already has them.
        sent: What the rider just sent, when it was refused: shown instead of what is stored.
        error: Why it was refused, when that is not about an answer (signups closed).
        error_link: Where to go about ``error``, as a URL and its text.

    Returns:
        The form's ``signup_form`` context.

    """
    editing = signup is not None and signup.status == EventSignup.Status.REGISTERED
    stored = signup.custom_answers if signup else None
    if sent is None:
        sent = SignupAnswers(custom_answers=stored or {})
        if editing:
            sent.signup_timezone = signup.signup_timezone or []
            sent.signup_squad_gender = signup.signup_squad_gender or []
            sent.notes = signup.notes
    to_fix = {problem.name: problem for problem in sent.problems}

    choices = []
    if _asks_timezone(event):
        choices.append({
            "name": "signup_timezone",
            "label": "Timezone",
            "required": event.timezone_required,
            "options": event.timezone_options,
            "chosen": sent.signup_timezone,
        })
    if _asks_squad_gender(event):
        choices.append({
            "name": "signup_squad_gender",
            "label": "Squad Gender Preference",
            "required": True,
            "options": event.squad_gender_options,
            "chosen": sent.signup_squad_gender,
        })
    if questions is None:
        questions = active_questions(event)
    fields = build_question_fields(questions, sent.custom_answers, prior=stored if editing else None)
    for item in (*choices, *fields):
        item["problem"] = to_fix.get(item["name"])

    return {
        "editing": editing,
        "action": reverse("events:event_signup_edit" if editing else "events:event_signup", args=[event.pk]),
        "choices": choices,
        "questions": fields,
        "notes": sent.notes,
        "problems": sent.problems,
        "error": error,
        "error_link": {"url": error_link[0], "label": error_link[1]} if error_link else None,
    }
