"""Forms for CMS app."""

import json
from typing import ClassVar

from django import forms
from django.core.exceptions import ValidationError

from apps.cms.models import Page
from apps.team.models import DiscordRole


class PageContentForm(forms.ModelForm):
    """A page's title and content: all that someone with one of its editor roles can change."""

    class Meta:
        """Form metadata."""

        model = Page
        fields: ClassVar[list[str]] = [
            "title",
            "content",
            "hero_enabled",
            "hero_image",
            "hero_title",
            "hero_subtitle",
            "cards_above",
            "cards_below",
            "accordions",
        ]
        widgets: ClassVar[dict] = {
            "title": forms.TextInput(attrs={"class": "input input-bordered w-full", "placeholder": "Page Title"}),
            "slug": forms.TextInput(attrs={"class": "input input-bordered w-full", "placeholder": "page-slug"}),
            "status": forms.Select(attrs={"class": "select select-bordered w-full"}),
            "content": forms.Textarea(
                attrs={
                    "class": "textarea textarea-bordered w-full font-mono",
                    "rows": 15,
                    "placeholder": "Write your content in Markdown format...",
                }
            ),
            "hero_enabled": forms.CheckboxInput(attrs={"class": "checkbox"}),
            "hero_image": forms.ClearableFileInput(attrs={"class": "file-input file-input-bordered w-full"}),
            "hero_title": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Hero Title (optional)"}
            ),
            "hero_subtitle": forms.Textarea(
                attrs={
                    "class": "textarea textarea-bordered w-full",
                    "rows": 3,
                    "placeholder": "Hero subtitle (supports Markdown)",
                }
            ),
            "cards_above": forms.HiddenInput(attrs={"id": "id_cards_above"}),
            "cards_below": forms.HiddenInput(attrs={"id": "id_cards_below"}),
            "accordions": forms.HiddenInput(attrs={"id": "id_accordions"}),
            "show_in_nav": forms.CheckboxInput(attrs={"class": "checkbox"}),
            "nav_title": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Nav Title (optional)"}
            ),
            "nav_order": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "nav_location": forms.Select(attrs={"class": "select select-bordered w-full"}),
            "require_login": forms.CheckboxInput(attrs={"class": "checkbox"}),
            "require_team_member": forms.CheckboxInput(attrs={"class": "checkbox"}),
        }

    def clean_cards_above(self) -> list:
        """Validate and parse cards_above JSON.

        Returns:
            Parsed JSON list.

        """
        return self._clean_json_field("cards_above")

    def clean_cards_below(self) -> list:
        """Validate and parse cards_below JSON.

        Returns:
            Parsed JSON list.

        """
        return self._clean_json_field("cards_below")

    def clean_accordions(self) -> list:
        """Validate and parse accordions JSON.

        Returns:
            Parsed JSON list.

        """
        return self._clean_json_field("accordions")

    def _clean_json_field(self, field_name: str) -> list:
        """Clean a JSON field, parsing string input to list.

        Args:
            field_name: Name of the field to clean.

        Returns:
            Parsed JSON list or empty list.

        Raises:
            ValidationError: If JSON is invalid.

        """
        data = self.cleaned_data.get(field_name)
        if not data:
            return []
        if isinstance(data, list):
            return data
        if isinstance(data, str):
            data = data.strip()
            if not data:
                return []
            try:
                parsed = json.loads(data)
                if not isinstance(parsed, list):
                    raise ValidationError("Must be a JSON array.")
                return parsed
            except json.JSONDecodeError as e:
                raise ValidationError(f"Invalid JSON: {e}") from e
        return []


class PageForm(PageContentForm):
    """The whole page, for page admins: its content, and how it is published and who can edit it."""

    editor_role_ids = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "checkbox checkbox-sm"}),
        label="Editors",
    )

    class Meta(PageContentForm.Meta):
        """Form metadata."""

        fields: ClassVar[list[str]] = [
            *PageContentForm.Meta.fields,
            "slug",
            "status",
            "show_in_nav",
            "nav_title",
            "nav_order",
            "nav_location",
            "require_login",
            "require_team_member",
            "editor_role_ids",
        ]

    def __init__(self, *args, **kwargs) -> None:
        """Offer the server's Discord roles as editors, the ones already chosen first."""
        super().__init__(*args, **kwargs)
        chosen = [str(rid) for rid in (self.instance.editor_role_ids or [])]
        self.initial["editor_role_ids"] = chosen
        self.fields["editor_role_ids"].choices = _editor_role_choices(chosen)


def _editor_role_choices(chosen: list[str]) -> list[tuple[str, str]]:
    """List the roles that can be made editors of a page.

    Bot-managed roles and @everyone are left out. A role already chosen is always listed, even
    one since deleted from Discord, so that saving the page never drops it unseen.

    Args:
        chosen: The role ids saved on the page.

    Returns:
        ``(role_id, name)`` pairs, chosen roles first and then by name.

    """
    names = {}
    offered = []
    for role in DiscordRole.objects.all():
        names[role.role_id] = role.name
        if not role.managed and role.name != "@everyone" and role.role_id not in chosen:
            offered.append((role.role_id, role.name))
    kept = [(rid, names.get(rid, f"Unknown role ({rid})")) for rid in chosen]
    return sorted(kept, key=_by_name) + sorted(offered, key=_by_name)


def _by_name(choice: tuple[str, str]) -> str:
    """Sort key: the role's name, ignoring case.

    Returns:
        The name to compare.

    """
    return choice[1].casefold()
