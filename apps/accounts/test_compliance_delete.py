"""Admin-initiated account deletion, for honouring an erasure request on someone's behalf.

Runs the same service the rider's own Delete Account page runs, so the two cannot drift.
The confirmation differs on purpose: an admin can pick the wrong person out of a long
list, which typing a fixed word would never catch.
"""

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import BlockedDiscordId, User


@pytest.fixture
def victim(user_model):
    """Build the account to be deleted.

    Returns:
        The user.

    """
    return user_model.objects.create_user(
        username="lapsed_rider", email="lapsed@example.test",
        first_name="Lapsed", last_name="Rider", discord_id="123", zwid=555,
    )


@pytest.mark.django_db
def test_the_section_lists_members(admin_authed_client, victim) -> None:
    """The picker has to offer the account being erased."""
    body = admin_authed_client.get(
        reverse("config_section_page", args=["compliance"])
    ).content.decode()

    assert "Delete a member&#x27;s account" in body or "Delete a member's account" in body
    assert "Lapsed Rider" in body


@pytest.mark.django_db
def test_the_confirm_page_names_the_account_and_its_effects(admin_authed_client, victim) -> None:
    """Same warning the rider would see, plus who it is about."""
    body = admin_authed_client.get(
        reverse("compliance_delete_confirm"), {"user_id": victim.pk}
    ).content.decode()

    assert "lapsed_rider" in body
    assert "What is deleted" in body
    assert "What we keep" in body


@pytest.mark.django_db
def test_the_wrong_username_does_not_delete(admin_authed_client, victim) -> None:
    """The whole point of typing it: catching a mis-picked person."""
    response = admin_authed_client.post(
        reverse("compliance_delete_user"),
        {"user_id": victim.pk, "confirmation": "Delete"},
    )

    assert response.status_code == 302
    assert User.objects.filter(pk=victim.pk).exists()


@pytest.mark.django_db
def test_the_matching_username_deletes(admin_authed_client, victim) -> None:
    """The happy path."""
    admin_authed_client.post(
        reverse("compliance_delete_user"),
        {"user_id": victim.pk, "confirmation": "lapsed_rider"},
    )

    assert not User.objects.filter(pk=victim.pk).exists()


@pytest.mark.django_db
def test_an_admin_cannot_delete_themselves_here(admin_authed_client, app_admin) -> None:
    """The view does not log the actor out, so it would leave a dead session behind."""
    response = admin_authed_client.post(
        reverse("compliance_delete_user"),
        {"user_id": app_admin.pk, "confirmation": app_admin.username},
    )

    assert response.status_code == 302
    assert User.objects.filter(pk=app_admin.pk).exists()


@pytest.mark.django_db
def test_a_plain_team_member_cannot_reach_it(auth_client, victim) -> None:
    """Irreversible deletion of someone else's account stays behind the config gate."""
    assert auth_client.get(reverse("compliance_delete_confirm"), {"user_id": victim.pk}).status_code == 403
    assert auth_client.post(
        reverse("compliance_delete_user"),
        {"user_id": victim.pk, "confirmation": victim.username},
    ).status_code == 403
    assert User.objects.filter(pk=victim.pk).exists()


@pytest.mark.django_db
def test_it_runs_the_same_deletion_as_the_self_serve_page(admin_authed_client, victim) -> None:
    """Both paths go through delete_user_account, so neither can drift from the other.

    That service is what performs the media purge and the zauth disconnect, so an erasure
    carried out on someone's behalf reaches exactly what theirs would.
    """
    from unittest.mock import patch

    with patch("apps.team.services.purge_user_verification_media") as purge:
        purge.return_value = {"purged": 0, "failed": 0, "failed_files": [], "considered": 0}
        admin_authed_client.post(
            reverse("compliance_delete_user"),
            {"user_id": victim.pk, "confirmation": "lapsed_rider"},
        )

    purge.assert_called_once()
    assert not User.objects.filter(pk=victim.pk).exists()


@pytest.mark.django_db
def test_the_audit_records_who_did_it(victim, app_admin) -> None:
    """A deletion carried out by somebody else must not look self-serve in the log."""
    from apps.accounts.services import delete_user_account

    audit = delete_user_account(victim, deleted_by=app_admin)

    assert audit["deleted_by_id"] == app_admin.pk
    assert audit["self_serve"] is False
    # Name and email stay out: the person is being forgotten.
    assert "email" not in audit
    assert audit["discord_id"] == "123"


@pytest.mark.django_db
def test_the_membership_application_is_purged(victim) -> None:
    """It has no FK to User -- keyed by discord_id -- so the cascade never touched it.

    It holds a complete second copy of the profile, which made "delete my account" untrue.
    """
    from apps.accounts.services import delete_user_account
    from apps.team.models import MembershipApplication

    MembershipApplication.objects.create(
        discord_id=victim.discord_id, discord_username="lapsed",
        first_name="Lapsed", last_name="Rider", email="lapsed@example.test",
    )

    audit = delete_user_account(victim)

    assert not MembershipApplication.objects.filter(discord_id="123").exists()
    assert audit["membership_applications_deleted"] == 1


@pytest.mark.django_db
def test_the_guild_member_row_is_removed(victim) -> None:
    """GuildMember.user is SET_NULL, so the row survived with the full Discord identity."""
    from apps.accounts.models import GuildMember
    from apps.accounts.services import delete_user_account

    GuildMember.objects.create(discord_id=victim.discord_id, username="lapsed", user=victim)

    audit = delete_user_account(victim)

    assert not GuildMember.objects.filter(discord_id="123").exists()
    assert audit["guild_members_deleted"] == 1


@pytest.mark.django_db
def test_an_older_discord_identity_goes_too(victim) -> None:
    """Someone who replaced their Discord account has a second, differently-keyed row."""
    from apps.accounts.models import GuildMember
    from apps.accounts.services import delete_user_account

    GuildMember.objects.create(discord_id="999", username="old-account", user=victim)
    GuildMember.objects.create(discord_id=victim.discord_id, username="lapsed")

    delete_user_account(victim)

    assert GuildMember.objects.count() == 0


@pytest.mark.django_db
def test_another_members_records_are_untouched(victim, user_model) -> None:
    """Matching on discord_id must not reach past the account being deleted."""
    from apps.accounts.models import GuildMember
    from apps.accounts.services import delete_user_account
    from apps.team.models import MembershipApplication

    bystander = user_model.objects.create_user(
        username="bystander", email="b@example.test", discord_id="456",
    )
    GuildMember.objects.create(discord_id="456", username="bystander", user=bystander)
    MembershipApplication.objects.create(discord_id="456", discord_username="bystander")

    delete_user_account(victim)

    assert GuildMember.objects.filter(discord_id="456").exists()
    assert MembershipApplication.objects.filter(discord_id="456").exists()


# --- superusers ----------------------------------------------------------------------------


@pytest.fixture
def owner(user_model):
    """Build a superuser who also signs in with Discord.

    Returns:
        The user.

    """
    return user_model.objects.create_superuser(
        username="site_owner", email="owner@example.test", password="right-password-for-tests",  # noqa: S106
        first_name="Site", last_name="Owner", discord_id="987654321",
    )


@pytest.fixture(params=["app admin", "another superuser"])
def acting_client(request, user_model):
    """Sign in as each kind of person who can open the Compliance page.

    Returns:
        The signed-in client.

    """
    if request.param == "app admin":
        return request.getfixturevalue("admin_authed_client")
    client = Client()
    client.force_login(user_model.objects.create_superuser(username="second_owner", password=None))
    return client


@pytest.mark.django_db
def test_superusers_are_not_offered_for_deletion(acting_client, owner, victim) -> None:
    listed = acting_client.get(reverse("config_section_page", args=["compliance"])).context["deletable_users"]
    assert victim in listed
    assert owner not in listed


@pytest.mark.django_db
def test_a_superuser_cannot_be_deleted_here(acting_client, owner) -> None:
    """Posting the id by hand skips the list, so the list is not the gate."""
    chosen = acting_client.get(reverse("compliance_delete_confirm"), {"user_id": owner.pk}, follow=True)
    posted = acting_client.post(
        reverse("compliance_delete_user"), {"user_id": owner.pk, "confirmation": owner.username}, follow=True
    )

    assert User.objects.filter(pk=owner.pk).exists()
    for response in (chosen, posted):
        assert "can&#x27;t be deleted here" in response.content.decode()
        assert "What is deleted" not in response.content.decode()


@pytest.mark.django_db
def test_a_superuser_cannot_be_blocked(acting_client, owner) -> None:
    """A block also wipes the password, so it would shut both ways in."""
    response = acting_client.post(reverse("compliance_block_add"), {"discord_id": owner.discord_id}, follow=True)

    assert "can&#x27;t be blocked here" in response.content.decode()
    assert not BlockedDiscordId.objects.exists()
    owner.refresh_from_db()
    assert owner.check_password("right-password-for-tests")


@pytest.mark.django_db
def test_removing_the_status_first_allows_it(admin_authed_client, owner) -> None:
    User.objects.filter(pk=owner.pk).update(is_superuser=False)
    admin_authed_client.post(
        reverse("compliance_delete_user"), {"user_id": owner.pk, "confirmation": owner.username}
    )
    assert not User.objects.filter(pk=owner.pk).exists()
