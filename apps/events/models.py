"""Models for events app."""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.accounts.markdown_safe import validate_site_markdown
from apps.events.squad_tags import tags_in_event
from gotta_bike_platform.retention import RetentionPolicy

ZR_CATEGORY_ORDER = [
    "Diamond",
    "Ruby",
    "Emerald",
    "Sapphire",
    "Amethyst",
    "Platinum",
    "Gold",
    "Silver",
    "Bronze",
    "Copper",
]
ZR_CATEGORY_CHOICES = [(cat, cat) for cat in ZR_CATEGORY_ORDER]

# Zwift category ranking, highest -> lowest. "A+" is a real ZwiftPower category
# (division 5); squads only set bounds from A..E, but riders may be A+, so the rank
# used for comparison includes it.
ZWIFT_CATEGORY_ORDER = ["A+", "A", "B", "C", "D", "E"]
ZWIFT_CATEGORY_BOUND_CHOICES = [(c, c) for c in ("A", "B", "C", "D", "E")]


DEFAULT_TIMEZONE_OPTIONS = ["US EAST", "US WEST", "Atlantic", "EMEA Central", "EMEA West"]
# Fixed squad-gender options. "Male"/"Female" require a matching User.gender when enforced;
# "COED" allows any gender. This list is intentionally not user-configurable.
DEFAULT_SQUAD_GENDER_OPTIONS = ["Male", "Female", "COED"]
SQUAD_GENDER_CHOICES = [(g, g) for g in DEFAULT_SQUAD_GENDER_OPTIONS]


def _default_timezone_options() -> list[str]:
    """Return a copy of the default timezone options list.

    Returns:
        List of default timezone option strings.

    """
    return list(DEFAULT_TIMEZONE_OPTIONS)


def _default_squad_gender_options() -> list[str]:
    """Return a copy of the default squad gender options list.

    Returns:
        List of default squad gender option strings.

    """
    return list(DEFAULT_SQUAD_GENDER_OPTIONS)


class Event(models.Model):
    """A team event such as a race series, time trial, or club ride.

    Attributes:
        title: Display name for the event.
        description: Longer description of the event (supports Markdown).
        config_option: Configuration profile (LADDER/SERIES/TTT) gating optional event behaviors.
        start_date: Event start date.
        end_date: Event end date.
        visible: Whether the event is visible to team members.
        head_captain_role_id: Discord role ID for the head captain of this event.
        squad_tags: Labels a squad in this event may carry (list of strings). The only
            source of squad tags: saving the event prunes every squad's ``tags`` to it
            (``apps.events.squad_tags.prune_squad_tags``).
        url: External URL for event details or signup.
        discord_channel_id: Discord channel ID for event coordination.
        created_at: When the record was created.
        updated_at: When the record was last modified.
        created_by: User who created the event.

    """

    class ConfigOption(models.TextChoices):
        """Event configuration profiles that gate optional event behaviors."""

        LADDER = "LADDER", "Ladder"
        SERIES = "SERIES", "Series"
        TTT = "TTT", "TTT"

    class AvailabilityType(models.TextChoices):
        """How the event's squads collect availability."""

        WEEKLY = "weekly", "Weekly availability"
        SERIES = "series", "Race series"

    prefixes = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            'Channel/role prefixes (list), e.g. ["$", "~"]. '
            "Roles matching any of these prefixes appear in event/squad selectors."
        ),
    )
    config_option = models.CharField(
        max_length=20,
        choices=ConfigOption.choices,
        blank=True,
        default="",
        help_text="Configuration profile used to enable optional event behaviors",
    )
    # Kept apart from config_option on purpose: that one says what kind of racing this is,
    # this one how squads ask their riders. A TTT league can be a series of stages too.
    availability_type = models.CharField(
        max_length=10,
        choices=AvailabilityType.choices,
        default=AvailabilityType.WEEKLY,
        help_text=(
            "Weekly: captains publish date x time grids. Race series: the event lists its stages, "
            "each squad sets a time per stage, and riders answer per stage."
        ),
    )
    title = models.CharField(max_length=200, help_text="Event title")
    description = models.TextField(
        blank=True, validators=[validate_site_markdown], help_text="Event description (supports Markdown)"
    )
    start_date = models.DateField(help_text="Event start date")
    end_date = models.DateField(help_text="Event end date")
    visible = models.BooleanField(default=True, help_text="Whether the event is visible to team members")
    signups_open = models.BooleanField(default=False, help_text="Whether signups are currently open")
    show_signups = models.BooleanField(
        default=False,
        help_text="Let all logged-in members expand the signup list (names only); admins see full details",
    )
    signup_instructions = models.TextField(
        blank=True, validators=[validate_site_markdown], help_text="Instructions shown at the top of the signup form"
    )
    timezone_options = models.JSONField(
        default=_default_timezone_options,
        blank=True,
        help_text="Timezone options available at signup",
    )
    timezone_required = models.BooleanField(default=False, help_text="Whether timezone selection is required at signup")
    timezone_role_map = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Optional map of timezone/region option -> Discord role ID, granted on signup. "
            "Empty means the feature is off for this event."
        ),
    )
    squad_gender_options = models.JSONField(
        default=_default_squad_gender_options,
        blank=True,
        help_text="Squad gender preference options available at signup",
    )
    squad_gender_required = models.BooleanField(
        default=False,
        help_text="Require squad gender preference at signup (also gates whether the field appears)",
    )
    require_race_verified_availability = models.BooleanField(
        default=False,
        help_text="Require Race Verified status before a member can submit availability for this event",
    )
    # Who may be put on this event at all -- by signing up, through a squad invite link, or by
    # a captain adding them. See apps.events.signup_requirements.
    require_complete_profile_signup = models.BooleanField(
        default=True,
        help_text="Only riders with a complete profile can sign up (or be added by a captain)",
    )
    require_race_verified_signup = models.BooleanField(
        default=False,
        help_text="Only Race Verified riders can sign up (or be added by a captain)",
    )
    require_zauth_signup = models.BooleanField(
        default=False,
        help_text=(
            "Only riders who have linked their Zwift account through Zwift Link (Zwift OAuth) can "
            "sign up (or be added by a captain)"
        ),
    )

    # Event-level defaults for the availability builder's toggles. Each is a pair:
    #
    #   grid_default_*  null means "no event default" -- the builder keeps its own.
    #                   True/False seeds a new grid with that value.
    #   grid_enforce_*  locks the control to the default, in both directions, so an
    #                   event can require a setting be off as well as on.
    #
    # Deliberately not retroactive: changing a default seeds new grids and is applied
    # on save, rather than silently rewriting grids captains have already published.
    # Enforcement is re-applied server-side because the builder posts JSON.
    grid_default_max_races_question = models.BooleanField(
        null=True,
        blank=True,
        help_text='Default for "Ask: Max number of races" on new availability grids. Unset leaves it to the captain.',
    )
    grid_enforce_max_races_question = models.BooleanField(
        default=False,
        help_text='Lock "Ask: Max number of races" to the event default; captains cannot change it.',
    )
    grid_default_rest_days_question = models.BooleanField(
        null=True,
        blank=True,
        help_text=(
            'Default for "Ask: Rest days between races" on new availability grids. '
            "Unset leaves it to the captain."
        ),
    )
    grid_enforce_rest_days_question = models.BooleanField(
        default=False,
        help_text='Lock "Ask: Rest days between races" to the event default; captains cannot change it.',
    )
    grid_default_hide_empty_days = models.BooleanField(
        null=True,
        blank=True,
        help_text=(
            'Default for "Hide days with no available times" on new availability grids. '
            "Unset leaves it to the captain."
        ),
    )
    grid_enforce_hide_empty_days = models.BooleanField(
        default=False,
        help_text='Lock "Hide days with no available times" to the event default; captains cannot change it.',
    )
    grid_default_single_slot = models.BooleanField(
        null=True,
        blank=True,
        help_text='Default for "Single Time Slot" on new availability grids. Unset leaves it to the captain.',
    )
    grid_enforce_single_slot = models.BooleanField(
        default=False,
        help_text='Lock "Single Time Slot" to the event default; captains cannot change it.',
    )
    grid_default_expanded_features = models.BooleanField(
        null=True,
        blank=True,
        help_text='Default for "Expand Features" on new availability grids. Unset leaves it to the captain.',
    )
    grid_enforce_expanded_features = models.BooleanField(
        default=False,
        help_text='Lock "Expand Features" to the event default; captains cannot change it.',
    )

    logo = models.ImageField(upload_to="event_logos/", blank=True, help_text="Optional logo image for the event")
    url = models.URLField(max_length=500, blank=True, help_text="External URL for event details or signup")
    discord_channel_id = models.BigIntegerField(
        default=0,
        help_text="Discord channel ID for event coordination (0 = none)",
    )
    signup_notification_channel_id = models.BigIntegerField(
        default=0,
        help_text="Discord channel ID for rider signup notifications (0 = disabled)",
    )
    signup_message_fields = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="Fields the signup notification carries, as signup_message's keys (null = the usual ones)",
    )
    head_captain_role_id = models.BigIntegerField(
        default=0,
        help_text="Discord role ID for the head captain of this event (0 = none)",
    )
    event_role = models.BigIntegerField(
        default=0,
        help_text="Discord role ID for the event (0 = none)",
    )
    coordinator_role_ids = models.JSONField(
        default=list,
        blank=True,
        help_text="List of Discord role IDs (strings) for regional/group coordinators",
    )
    region_role_ids = models.JSONField(
        default=list,
        blank=True,
        help_text="List of Discord role IDs (strings) a squad's Region Role may be chosen from",
    )
    captain_role_ids = models.JSONField(
        default=list,
        blank=True,
        help_text="List of Discord role IDs (strings) a squad's Captain Discord Role may be chosen from",
    )
    signup_export_emails = models.BooleanField(
        default=False,
        help_text=(
            "Let the people who can download this event's signups include members' email addresses. "
            "Only event admins can change it."
        ),
    )
    squad_tags = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Labels a squad in this event can carry, e.g. Red, Blue, Tall, Short. "
            "Removing a tag here removes it from every squad."
        ),
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the event was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the event was last updated")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_events",
        help_text="User who created this event",
    )

    class Meta:
        """Meta options for Event model."""

        ordering = ["-start_date"]  # noqa: RUF012
        verbose_name = "Event"
        verbose_name_plural = "Events"

    def __str__(self) -> str:
        """Return the event title.

        Returns:
            The event title string.

        """
        return self.title

    @property
    def is_race_series(self) -> bool:
        """Whether squads collect availability per stage rather than on weekly grids.

        Returns:
            True for a race-series event.

        """
        return self.availability_type == self.AvailabilityType.SERIES


class SeriesStage(models.Model):
    """One stage of a race-series event: what is raced, and where.

    The event lists its stages; each squad then gives every stage its own date and time
    on its series sheet (``SheetStage``), and riders answer per stage. Nothing here is
    about a squad or a rider. Where a stage is raced lives in its ``courses``
    (``StageCourse``): usually one, or several named options squads choose between.

    Attributes:
        event: The race-series event.
        order: Position in the series; the stages page keeps it 0..n-1.
        name: Stage name shown to riders, e.g. "Innsbruck Points".
        stage_type: The race format.
        window_start: First day squads should race it (a guide, not a rule).
        window_end: Last day squads should race it.
        riders_min: Fewest riders a squad must start, or None for no requirement.
        riders_max: Most riders a squad may start, or None.

    """

    retention = RetentionPolicy.keep(
        "Event configuration: stage names, formats, routes and dates. No personal content."
    )

    class StageType(models.TextChoices):
        """Race formats a stage can have."""

        POINTS = "points", "Points race"
        SCRATCH = "scratch", "Scratch race"
        TTT = "ttt", "Team time trial"
        ITT = "itt", "Individual time trial"
        CLIMB = "climb", "Climb"
        CRIT = "crit", "Crit"
        OTHER = "other", "Other"

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="series_stages",
        help_text="The race-series event this stage belongs to",
    )
    order = models.PositiveSmallIntegerField(default=0, help_text="Position in the series, first stage lowest")
    name = models.CharField(max_length=100, help_text="Stage name shown to riders")
    stage_type = models.CharField(
        max_length=10,
        choices=StageType.choices,
        default=StageType.POINTS,
        help_text="Race format",
    )
    window_start = models.DateField(null=True, blank=True, help_text="First day squads should race this stage")
    window_end = models.DateField(null=True, blank=True, help_text="Last day squads should race this stage")
    riders_min = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Fewest riders a squad must start (blank: no requirement)"
    )
    riders_max = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Most riders a squad may start (blank: no limit)"
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the stage was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the stage was last updated")

    class Meta:
        """Meta options for SeriesStage model."""

        ordering = ["order", "pk"]  # noqa: RUF012
        verbose_name = "Series Stage"
        verbose_name_plural = "Series Stages"

    def __str__(self) -> str:
        """Return the stage name.

        Returns:
            The stage name.

        """
        return self.name

    def in_window(self, day: date) -> bool:
        """Whether a squad racing on ``day`` is inside this stage's window.

        Args:
            day: The race day, in the squad's own timezone.

        Returns:
            False only when the stage has a window and the day falls outside it.

        """
        if self.window_start and day < self.window_start:
            return False
        return not (self.window_end and day > self.window_end)


class StageCourse(models.Model):
    """One course a race-series stage can be raced on.

    A stage has one, and needs no name for it. With more than one, each is a named option
    ("Long", "Short") the event admin sets up on the stage's Course options page, and each
    squad's captain picks the one their squad races on its stage times page
    (``SheetStage.course``). ``apps.events.series.squad_courses`` decides which a squad is on.

    Attributes:
        stage: The stage.
        name: The option's name; blank for a stage's only course.
        route: The Zwift route, when the course is on one.
        laps: Laps of the route.
        distance_km: Where the race finishes, when it ends on distance rather than laps.
        order: Position among the stage's courses.

    """

    retention = RetentionPolicy.keep(
        "Event configuration: course names, routes, laps and distances. No personal content."
    )

    MAX_NAME_LENGTH = 40

    stage = models.ForeignKey(
        SeriesStage,
        on_delete=models.CASCADE,
        related_name="courses",
        help_text="The stage this course is for",
    )
    name = models.CharField(
        max_length=MAX_NAME_LENGTH,
        blank=True,
        help_text="The option's name, such as Long or Short; blank for a stage's only course",
    )
    route = models.ForeignKey(
        "zwift_data.ZwiftRoute",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stage_courses",
        help_text="The Zwift route, if the course is on one",
    )
    laps = models.PositiveSmallIntegerField(default=1, help_text="Laps of the route")
    distance_km = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        null=True,
        blank=True,
        help_text="Where the race finishes (km), when it ends on distance rather than laps",
    )
    order = models.PositiveSmallIntegerField(default=0, help_text="Position among the stage's courses")

    class Meta:
        """Meta options for StageCourse model."""

        ordering = ["order", "pk"]  # noqa: RUF012
        verbose_name = "Stage Course"
        verbose_name_plural = "Stage Courses"

    def __str__(self) -> str:
        """Return the course's name, or its stage's for an unnamed course.

        Returns:
            The name.

        """
        return self.name or f"{self.stage} course"


class Race(models.Model):
    """A single race within an event.

    Each race belongs to exactly one Event. An Event can have many Races
    (e.g., weekly rounds in a ZRL season).

    Attributes:
        event: The parent event this race belongs to.
        title: Display name for the race.
        description: Details about the race.
        zwift_category: Zwift category letter (e.g., A, B, C, D, E).
        zwift_rating: Zwift Racing rating range or threshold.
        start_date: Date the race takes place.
        start_time: Scheduled start time (optional).
        end_date: End date if the race spans multiple days.
        url: External URL for race details.
        race_pass: URL for the Zwift race pass/join link.
        discord_channel_id: Discord channel ID for race coordination.
        created_at: When the record was created.
        updated_at: When the record was last modified.
        created_by: User who created the race.

    """

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="races",
        help_text="The event this race belongs to",
    )
    title = models.CharField(max_length=200, help_text="Race title")
    description = models.TextField(help_text="Race description")
    zwift_category = models.CharField(max_length=20, blank=True, help_text="Zwift category (e.g., A, B, C, D, E)")
    zwift_rating = models.CharField(max_length=50, blank=True, help_text="Zwift Racing rating range or threshold")
    start_date = models.DateField(help_text="Race date")
    start_time = models.TimeField(null=True, blank=True, help_text="Scheduled start time")
    end_date = models.DateField(null=True, blank=True, help_text="End date if race spans multiple days")
    url = models.URLField(max_length=500, blank=True, help_text="External URL for race details")
    race_pass = models.URLField(max_length=500, blank=True, help_text="Zwift race pass/join link URL")
    discord_channel_id = models.BigIntegerField(
        default=0,
        help_text="Discord channel ID for race coordination (0 = none)",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the race was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the race was last updated")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_races",
        help_text="User who created this race",
    )

    class Meta:
        """Meta options for Race model."""

        ordering = ["start_date", "start_time"]  # noqa: RUF012
        verbose_name = "Race"
        verbose_name_plural = "Races"

    def __str__(self) -> str:
        """Return the race title with event name.

        Returns:
            String in format "Event Title - Race Title".

        """
        return f"{self.event.title} - {self.title}"


class RaceRegistration(models.Model):
    """Links a user to a race they have registered for.

    A user can register for many races, and a race can have many registered users.
    The unique constraint on (user, race) prevents duplicate registrations.

    Attributes:
        user: The registered user.
        race: The race the user registered for.
        status: Registration status (registered, confirmed, withdrawn, no_show).
        notes: Optional notes from the user or admin.
        created_at: When the registration was created.
        updated_at: When the registration was last modified.

    """

    class Status(models.TextChoices):
        """Registration status choices."""

        REGISTERED = "registered", "Registered"
        CONFIRMED = "confirmed", "Confirmed"
        WITHDRAWN = "withdrawn", "Withdrawn"
        NO_SHOW = "no_show", "No Show"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="race_registrations",
        help_text="The registered user",
    )
    race = models.ForeignKey(
        Race,
        on_delete=models.CASCADE,
        related_name="registrations",
        help_text="The race the user registered for",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.REGISTERED,
        help_text="Registration status",
    )
    notes = models.TextField(blank=True, help_text="Optional notes from the user or admin")
    created_at = models.DateTimeField(default=timezone.now, help_text="When the registration was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the registration was last updated")

    class Meta:
        """Meta options for RaceRegistration model."""

        ordering = ["-created_at"]  # noqa: RUF012
        unique_together = [("user", "race")]  # noqa: RUF012
        verbose_name = "Race Registration"
        verbose_name_plural = "Race Registrations"

    def __str__(self) -> str:
        """Return user and race description.

        Returns:
            String in format "username - Race Title".

        """
        return f"{self.user} - {self.race.title}"


#: Each status colour's badge classes, spelled out in full so the stylesheet build (which scans
#: Python files too) keeps every one. All are daisyUI solid colours whose text passes contrast
#: in both themes; grey's ghost badge gets a border so it still reads on a base-200 card.
STATUS_BADGE_CLASSES = {
    "info": "badge-info",
    "success": "badge-success",
    "warning": "badge-warning",
    "error": "badge-error",
    "neutral": "badge-neutral",
    "ghost": "badge-ghost border-base-300",
}


class SignupStatus(models.Model):
    """A status event staff can give a signup, from one event's own list.

    Each event keeps its own list, empty until staff add to it or copy another event's. A
    status's kind decides what the app does with the riders who have it: *waiting* riders are
    still offered when placing riders, after those who need a squad, and lose the status when
    they join one; *set aside* riders are not offered until someone changes it. Withdrawn and
    "left the team" are not rows here: the first is the signup's own ``status``, the second is
    worked out from the Discord server (``apps.events.signup_status``).

    Attributes:
        event: The event whose list this is on.
        name: The label on the badge.
        kind: What having this status does.
        colour: The badge colour, a ``Colour`` value.
        rider_message: Shown to a rider who has this status; blank keeps it to event staff.
        order: Position in the list.
        retired: No longer offered when setting a status; signups that have it keep it.

    """

    retention = RetentionPolicy.keep(
        "Event configuration: status names, colours and the message riders see, written by event staff. "
        "No personal content."
    )

    MAX_NAME_LENGTH = 24
    MAX_PER_EVENT = 20

    class Kind(models.TextChoices):
        """What a status does to the riders who have it."""

        WAITING = "waiting", "Waiting for a squad"
        SET_ASIDE = "set_aside", "Set aside"

    class Colour(models.TextChoices):
        """Badge colours; the values are daisyUI colour names (``STATUS_BADGE_CLASSES``)."""

        BLUE = "info", "Blue"
        GREEN = "success", "Green"
        YELLOW = "warning", "Yellow"
        RED = "error", "Red"
        DARK = "neutral", "Dark"
        GREY = "ghost", "Grey"

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="signup_statuses",
        help_text="The event whose list this status is on",
    )
    name = models.CharField(max_length=MAX_NAME_LENGTH, help_text="The label on the badge")
    kind = models.CharField(
        max_length=12,
        choices=Kind.choices,
        default=Kind.WAITING,
        help_text="What having this status does",
    )
    colour = models.CharField(
        max_length=10,
        choices=Colour.choices,
        default=Colour.BLUE,
        help_text="The badge colour",
    )
    rider_message = models.CharField(
        max_length=300,
        blank=True,
        help_text="Shown to a rider who has this status; leave blank to keep it to event staff",
    )
    order = models.PositiveSmallIntegerField(default=0, help_text="Position in the list (lower first)")
    retired = models.BooleanField(
        default=False,
        help_text="No longer offered when setting a status; signups that have it keep it",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the status was added")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the status was last changed")

    class Meta:
        """Meta options for SignupStatus model."""

        ordering = ["order", "id"]  # noqa: RUF012
        verbose_name = "Signup Status"
        verbose_name_plural = "Signup Statuses"
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["event", "name"], name="unique_signup_status_name_per_event"),
        ]

    def __str__(self) -> str:
        """Return the status's name.

        Returns:
            The label on the badge.

        """
        return self.name

    @property
    def is_waiting(self) -> bool:
        """Whether riders with this status are waiting for a squad.

        Returns:
            True for the waiting kind.

        """
        return self.kind == self.Kind.WAITING

    @property
    def badge_class(self) -> str:
        """The badge classes for this status's colour.

        Returns:
            daisyUI classes, without the size.

        """
        return STATUS_BADGE_CLASSES.get(self.colour, STATUS_BADGE_CLASSES[self.Colour.BLUE])


class EventSignup(models.Model):
    """Links a user to an event they have signed up for.

    Event-level signup independent of squads and races. Squad/race assignment
    happens separately after signup.

    Attributes:
        event: The event the user signed up for.
        user: The signed-up user.
        signup_timezone: Selected timezone from event's timezone_options.
        status: Signup status (registered or withdrawn).
        notes: Optional notes.
        staff_status: The status event staff gave the signup, from the event's own list.
        status_note: Event staff's note on the signup; never shown to the rider.
        status_set_by: Who last set the status or note.
        status_set_at: When they did.
        created_at: When the signup was created.
        updated_at: When the signup was last modified.

    """

    class Status(models.TextChoices):
        """Signup status choices."""

        REGISTERED = "registered", "Registered"
        WITHDRAWN = "withdrawn", "Withdrawn"

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="signups",
        help_text="The event the user signed up for",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="event_signups",
        help_text="The signed-up user",
    )
    signup_timezone = models.JSONField(default=list, blank=True, help_text="Selected timezones from event options")
    signup_squad_gender = models.JSONField(
        default=list,
        blank=True,
        help_text="Selected squad gender preferences from event options",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.REGISTERED,
        help_text="Signup status",
    )
    notes = models.TextField(blank=True, help_text="Optional notes")
    custom_answers = models.JSONField(
        default=dict,
        blank=True,
        help_text="Answers to the event's custom signup questions, keyed by question id (as a string)",
    )
    staff_status = models.ForeignKey(
        SignupStatus,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signups",
        help_text="The status event staff gave this signup, from the event's own list",
    )
    status_note = models.TextField(
        blank=True,
        max_length=500,
        help_text="Event staff's note on this signup; never shown to the rider",
    )
    status_set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who last set this signup's status or note",
    )
    status_set_at = models.DateTimeField(null=True, blank=True, help_text="When the status or note was last set")
    created_at = models.DateTimeField(default=timezone.now, help_text="When the signup was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the signup was last updated")

    class Meta:
        """Meta options for EventSignup model."""

        ordering = ["-created_at"]  # noqa: RUF012
        unique_together = [("event", "user")]  # noqa: RUF012
        verbose_name = "Event Signup"
        verbose_name_plural = "Event Signups"

    def __str__(self) -> str:
        """Return user and event description.

        Returns:
            String in format "username - Event Title".

        """
        return f"{self.user} - {self.event.title}"

    @property
    def is_withdrawn(self) -> bool:
        """Whether the rider has pulled out of the event.

        Withdrawing flips the status rather than deleting the row, so a signup queryset that
        does not filter counts riders who are no longer taking part.

        Returns:
            True if this signup has been withdrawn.

        """
        return self.status == self.Status.WITHDRAWN


class SignupQuestion(models.Model):
    """A custom question an admin adds to an event's signup form.

    Riders answer these when they sign up (and can edit their answers afterwards).
    Answers are stored on ``EventSignup.custom_answers`` keyed by ``str(question.id)``.
    ``options`` applies only to the single/multi choice types and is ignored for
    text and boolean questions.

    Attributes:
        event: The event this question belongs to.
        label: The question text shown to riders.
        question_type: The answer type (text/single/multi/boolean).
        options: Choices for single/multi questions (list of label strings).
        required: Whether riders must answer before signing up.
        help_text: Optional helper text shown under the question.
        order: Display order (lower first).

    """

    class Type(models.TextChoices):
        """Custom signup-question answer types."""

        TEXT = "text", "Short text"
        SINGLE = "single", "Single choice"
        MULTI = "multi", "Multiple choice"
        BOOLEAN = "boolean", "Yes / No"

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="signup_questions",
        help_text="The event this signup question belongs to",
    )
    label = models.CharField(
        max_length=200, validators=[validate_site_markdown], help_text="The question shown to riders"
    )
    question_type = models.CharField(
        max_length=20,
        choices=Type.choices,
        default=Type.TEXT,
        help_text="Answer type",
    )
    options = models.JSONField(
        default=list,
        blank=True,
        help_text="Choices for single/multiple-choice questions (ignored for text and yes/no)",
    )
    required = models.BooleanField(default=False, help_text="Riders must answer before signing up")
    help_text = models.CharField(
        max_length=300,
        blank=True,
        validators=[validate_site_markdown],
        help_text="Optional helper text shown under the question",
    )
    order = models.PositiveSmallIntegerField(default=0, help_text="Display order (lower numbers first)")
    created_at = models.DateTimeField(default=timezone.now, help_text="When the question was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the question was last updated")

    class Meta:
        """Meta options for SignupQuestion model."""

        ordering = ["order", "id"]  # noqa: RUF012
        verbose_name = "Signup Question"
        verbose_name_plural = "Signup Questions"

    def __str__(self) -> str:
        """Return event and question label.

        Returns:
            String in format "Event Title: label".

        """
        return f"{self.event.title}: {self.label}"

    @property
    def is_choice(self) -> bool:
        """Whether this question type uses the ``options`` list.

        Returns:
            True for single/multiple choice questions.

        """
        return self.question_type in {self.Type.SINGLE, self.Type.MULTI}

    @property
    def has_answers(self) -> bool:
        """Whether any signup for this event has answered this question.

        Used to freeze ``question_type`` once answers exist.

        Returns:
            True if at least one EventSignup stores an answer for this question.

        """
        return self.event.signups.filter(custom_answers__has_key=str(self.pk)).exists()


class Squad(models.Model):
    """A squad within an event (e.g., racing squads/divisions).

    An event has many squads. Users join squads via the SquadMember through model.

    Attributes:
        event: The parent event this squad belongs to.
        name: Squad name.
        squad_timezone: Optional timezone string for the squad.
        discord_channel_id: Discord channel ID for squad coordination.
        audio_channel_id: Discord voice/stage channel ID for squad audio.
        captain: Squad captain.
        vice_captain: Squad vice captain.
        team_discord_role: Discord role ID for the squad.
        discord_captain_role: Discord role ID for the squad captain.
        regional_coordinator_role: Discord role ID for this squad's regional
            coordinator, chosen from the event's coordinator roles.
        region_role: Discord role auto-added to riders assigned to this squad
            and removed on leave, unless the rider still belongs to another
            squad carrying the same region role.
        tags: The event's squad tags this squad carries (list of strings, a subset of
            ``Event.squad_tags`` in the event's order and spelling).
        min_zwift_category: Minimum Zwift category letter.
        max_zwift_category: Maximum Zwift category letter.
        min_womens_zwift_category: Minimum women's Zwift category letter.
        max_womens_zwift_category: Maximum women's Zwift category letter.
        min_zwift_racing_category: Minimum Zwift Racing category.
        max_zwift_racing_category: Maximum Zwift Racing category.
        url: External URL for squad details.
        invite_url: Invite URL for joining the squad.
        members: Many-to-many relation to users via SquadMember.
        created_by: User who created this squad.
        created_at: When the record was created.
        updated_at: When the record was last modified.

    """

    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        related_name="squads",
        help_text="The event this squad belongs to",
    )
    name = models.CharField(max_length=200, help_text="Squad name")
    squad_timezone = models.CharField(max_length=50, blank=True, help_text="Optional timezone string")
    gender = models.CharField(
        max_length=50,
        blank=True,
        choices=SQUAD_GENDER_CHOICES,
        help_text="Squad gender (Male, Female, or COED)",
    )
    enforce_gender = models.BooleanField(
        default=False,
        help_text="Block adding a rider whose gender does not match the squad gender (COED allows any)",
    )
    discord_channel_id = models.BigIntegerField(
        default=0,
        help_text="Discord channel ID for squad coordination (0 = none)",
    )
    audio_channel_id = models.BigIntegerField(
        default=0,
        help_text="Discord voice/stage channel ID for squad audio (0 = none)",
    )
    captains = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="captain_squads",
        help_text="Squad captains",
    )
    vice_captains = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="vice_captain_squads",
        help_text="Squad vice captains",
    )
    team_discord_role = models.BigIntegerField(
        default=0,
        help_text="Discord role ID for the squad (0 = none)",
    )
    discord_captain_role = models.BigIntegerField(
        default=0,
        help_text="Discord role ID for the squad captain (0 = none)",
    )
    regional_coordinator_role = models.BigIntegerField(
        default=0,
        help_text="Discord role ID for this squad's regional coordinator, "
        "chosen from the event's coordinator roles (0 = none)",
    )
    region_role = models.BigIntegerField(
        default=0,
        help_text="Discord role added to riders assigned to this squad and removed when they leave — "
        "unless they still belong to another squad with the same region role (0 = none)",
    )
    tags = models.JSONField(
        default=list,
        blank=True,
        help_text="Tags from the event's squad tags that this squad carries",
    )
    min_zwift_category = models.CharField(
        max_length=20,
        blank=True,
        choices=ZWIFT_CATEGORY_BOUND_CHOICES,
        help_text="Minimum Zwift category (lowest allowed; A high, E low)",
    )
    max_zwift_category = models.CharField(
        max_length=20,
        blank=True,
        choices=ZWIFT_CATEGORY_BOUND_CHOICES,
        help_text="Maximum Zwift category (highest allowed; A high, E low)",
    )
    enforce_min_zwift_category = models.BooleanField(
        default=False,
        help_text="Block adding a rider lower than the minimum Zwift category",
    )
    enforce_max_zwift_category = models.BooleanField(
        default=False,
        help_text="Block adding a rider higher than the maximum Zwift category",
    )
    min_womens_zwift_category = models.CharField(
        max_length=20,
        blank=True,
        choices=ZWIFT_CATEGORY_BOUND_CHOICES,
        help_text="Minimum women's Zwift category (lowest allowed; A high, E low)",
    )
    max_womens_zwift_category = models.CharField(
        max_length=20,
        blank=True,
        choices=ZWIFT_CATEGORY_BOUND_CHOICES,
        help_text="Maximum women's Zwift category (highest allowed; A high, E low)",
    )
    enforce_min_womens_zwift_category = models.BooleanField(
        default=False,
        help_text="Block adding a woman lower than the minimum women's Zwift category",
    )
    enforce_max_womens_zwift_category = models.BooleanField(
        default=False,
        help_text="Block adding a woman higher than the maximum women's Zwift category",
    )
    min_zwift_racing_category = models.CharField(
        max_length=20,
        blank=True,
        choices=ZR_CATEGORY_CHOICES,
        help_text="Minimum Zwift Racing category",
    )
    max_zwift_racing_category = models.CharField(
        max_length=20,
        blank=True,
        choices=ZR_CATEGORY_CHOICES,
        help_text="Maximum Zwift Racing category",
    )
    enforce_min_zwift_racing_category = models.BooleanField(
        default=False,
        help_text="Block adding a rider lower than the minimum Zwift Racing category",
    )
    enforce_max_zwift_racing_category = models.BooleanField(
        default=False,
        help_text="Block adding a rider higher than the maximum Zwift Racing category",
    )

    require_zauth = models.BooleanField(
        default=False,
        help_text="Require members to have connected their Zwift account through zauth",
    )

    # zFTP / zMAP bounds. Both units are offered because the ZRL division tables
    # combine them -- e.g. "zFTP < 3.74 W/kg AND >= 200W" -- so a W/kg-only bound
    # cannot express a real division. W/kg is derived from the weight Zwift used
    # when it computed the metric (see User.z_ftp_wkg), never the rider's own.
    min_zftp_wkg = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Minimum zFTP in W/kg",
    )
    max_zftp_wkg = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Maximum zFTP in W/kg",
    )
    enforce_min_zftp_wkg = models.BooleanField(
        default=False,
        help_text="Block adding a rider below the minimum zFTP in W/kg",
    )
    enforce_max_zftp_wkg = models.BooleanField(
        default=False,
        help_text="Block adding a rider above the maximum zFTP in W/kg",
    )
    min_zftp_w = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        null=True,
        blank=True,
        help_text="Minimum zFTP in watts",
    )
    max_zftp_w = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        null=True,
        blank=True,
        help_text="Maximum zFTP in watts",
    )
    enforce_min_zftp_w = models.BooleanField(
        default=False,
        help_text="Block adding a rider below the minimum zFTP in watts",
    )
    enforce_max_zftp_w = models.BooleanField(
        default=False,
        help_text="Block adding a rider above the maximum zFTP in watts",
    )
    min_zmap_wkg = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Minimum zMAP in W/kg",
    )
    max_zmap_wkg = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Maximum zMAP in W/kg",
    )
    enforce_min_zmap_wkg = models.BooleanField(
        default=False,
        help_text="Block adding a rider below the minimum zMAP in W/kg",
    )
    enforce_max_zmap_wkg = models.BooleanField(
        default=False,
        help_text="Block adding a rider above the maximum zMAP in W/kg",
    )
    min_zmap_w = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        null=True,
        blank=True,
        help_text="Minimum zMAP in watts",
    )
    max_zmap_w = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        null=True,
        blank=True,
        help_text="Maximum zMAP in watts",
    )
    enforce_min_zmap_w = models.BooleanField(
        default=False,
        help_text="Block adding a rider below the minimum zMAP in watts",
    )
    enforce_max_zmap_w = models.BooleanField(
        default=False,
        help_text="Block adding a rider above the maximum zMAP in watts",
    )
    url = models.URLField(max_length=500, blank=True, help_text="External URL for squad details")
    invite_url = models.URLField(max_length=500, blank=True, help_text="Invite URL for joining the squad")
    captain_notifications = models.BooleanField(
        default=True,
        help_text="Notify captain/vice-captain via Discord DM when squad members' verification records change",
    )
    # Off by default: it puts a banner in front of the captains of every squad that turns it
    # on, and a squad that is not actively chasing verifications does not want one.
    notify_captain_expiring_verification = models.BooleanField(
        default=False,
        help_text=(
            "Show this squad's captains and vice-captains a banner listing members whose Race "
            "Verified status is expiring or has lapsed, until the event's end date passes"
        ),
    )
    invite_token = models.UUIDField(
        null=True,
        blank=True,
        unique=True,
        editable=False,
        help_text="Token for shareable squad invite links",
    )
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="SquadMember",
        related_name="squads",
        help_text="Squad members",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_squads",
        help_text="User who created this squad",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the squad was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the squad was last updated")

    class Meta:
        """Meta options for Squad model."""

        ordering = ["name"]  # noqa: RUF012
        verbose_name = "Squad"
        verbose_name_plural = "Squads"

    def __str__(self) -> str:
        """Return event and squad name.

        Returns:
            String in format "Event Title - Squad Name".

        """
        return f"{self.event.title} - {self.name}"

    def regenerate_invite_token(self) -> None:
        """Generate or regenerate the squad invite token, invalidating the old one."""
        self.invite_token = uuid.uuid4()
        self.save(update_fields=["invite_token"])

    @property
    def tag_list(self) -> list[str]:
        """The squad's tags as its event lists them -- what every page that shows tags renders.

        ``Event.squad_tags`` is the only source. Every UI write path already prunes ``tags``
        to it, and this prunes again at render, so a write that bypassed them (a shell
        ``update()``, a data migration, a fixture load) cannot leave one page showing a tag
        another page has already dropped, in a spelling the event no longer uses.

        It lives on the model rather than being annotated per view because four call sites
        render the squad card and two more render tags of their own: an annotation would be
        forgotten at one of them, exactly as the squad's Discord roles once were (see
        ``apps.events.views._annotate_squad_role_names``). Reading it costs no query where
        the squads came from ``event.squads`` (Django caches the event on each of them).

        Returns:
            The squad's tags the event still lists, in the event's spelling and order.

        """
        return tags_in_event(self.tags, self.event.squad_tags)

    @property
    def captain_pks(self) -> set[int]:
        """The set of captain user PKs (uses prefetched ``captains`` when available)."""
        return {u.pk for u in self.captains.all()}

    @property
    def vice_captain_pks(self) -> set[int]:
        """The set of vice-captain user PKs (uses prefetched ``vice_captains`` when available)."""
        return {u.pk for u in self.vice_captains.all()}

    def leader_roles(self) -> dict[int, str]:
        """Map each captain and vice-captain to the role a page marks them with.

        A rider listed as both reads as Captain. Uses prefetched ``captains`` and
        ``vice_captains`` when available, two small queries otherwise -- read it once per
        page, not once per rider.

        Returns:
            ``{user pk: "Captain" | "Vice Captain"}``.

        """
        roles = dict.fromkeys(self.vice_captain_pks, "Vice Captain")
        roles.update(dict.fromkeys(self.captain_pks, "Captain"))
        return roles

    def is_leader(self, user) -> bool:
        """Return whether ``user`` is a captain or vice-captain of this squad.

        Args:
            user: The user to check (may be None or anonymous).

        Returns:
            True if the user is a captain or vice-captain.

        """
        if user is None or not getattr(user, "pk", None):
            return False
        return user.pk in self.captain_pks or user.pk in self.vice_captain_pks

    @property
    def zr_requirement_text(self) -> str:
        """A human description of the enforced ZR category bounds (empty if none enforced).

        ZR tiers rank Diamond (highest) to Copper (lowest). ``min_zwift_racing_category`` is the
        lowest tier allowed and ``max_zwift_racing_category`` is the highest tier allowed.
        """
        enforce_min = self.enforce_min_zwift_racing_category and self.min_zwift_racing_category
        enforce_max = self.enforce_max_zwift_racing_category and self.max_zwift_racing_category
        if enforce_min and enforce_max:
            return f"{self.max_zwift_racing_category} to {self.min_zwift_racing_category}"
        if enforce_max:
            return f"{self.max_zwift_racing_category} or lower"
        if enforce_min:
            return f"{self.min_zwift_racing_category} or higher"
        return ""

    def check_zr_eligibility(self, zr_category: str) -> tuple[bool, str]:
        """Check a rider's ZR category against this squad's enforced bounds.

        ZR tiers rank Diamond (highest) to Copper (lowest). A rider must be no higher than
        ``max_zwift_racing_category`` and no lower than ``min_zwift_racing_category`` for the bounds
        that are enforced.

        Args:
            zr_category: The rider's current ZR category (e.g. "Gold"); blank/unknown if not in ZR.

        Returns:
            ``(ok, reason)`` where ``reason`` is a human-readable explanation when ``ok`` is False.

        """
        enforce_min = self.enforce_min_zwift_racing_category and self.min_zwift_racing_category
        enforce_max = self.enforce_max_zwift_racing_category and self.max_zwift_racing_category
        if not enforce_min and not enforce_max:
            return True, ""

        order = ZR_CATEGORY_ORDER  # index 0 = Diamond (highest) ... index 9 = Copper (lowest)
        cat = (zr_category or "").strip()
        if cat not in order:
            return False, f"no ZR category on record; this squad requires {self.zr_requirement_text}"

        rider_idx = order.index(cat)
        if enforce_max and self.max_zwift_racing_category in order:
            max_idx = order.index(self.max_zwift_racing_category)
            if rider_idx < max_idx:
                return False, (
                    f"ZR category {cat} is above this squad's maximum ({self.max_zwift_racing_category})"
                )
        if enforce_min and self.min_zwift_racing_category in order:
            min_idx = order.index(self.min_zwift_racing_category)
            if rider_idx > min_idx:
                return False, (
                    f"ZR category {cat} is below this squad's minimum ({self.min_zwift_racing_category})"
                )
        return True, ""

    def check_gender_eligibility(self, user_gender: str) -> tuple[bool, str]:
        """Check a rider's gender against this squad's enforced gender.

        A "Male" squad requires ``User.gender == "male"``, "Female" requires ``"female"``, and
        "COED" allows any gender. Only enforced when ``enforce_gender`` is set and a squad gender
        is configured.

        Args:
            user_gender: The rider's gender by the one rule, ``rider_data.models.member_gender``
                (their own answer, else zauth's): "male"/"female"/"other"/blank.

        Returns:
            ``(ok, reason)`` where ``reason`` is a human-readable explanation when ``ok`` is False.

        """
        if not self.enforce_gender or not self.gender or self.gender == "COED":
            return True, ""
        required = {"Male": "male", "Female": "female"}.get(self.gender)
        if required is None:
            return True, ""  # unknown squad gender value; do not block
        if (user_gender or "").strip().lower() == required:
            return True, ""
        shown = user_gender or "unset"
        return False, f"gender ({shown}) does not match this squad's required gender ({self.gender})"

    @staticmethod
    def _check_zwift_category_bounds(
        category: str,
        min_cat: str,
        max_cat: str,
        *,
        enforce_min: bool,
        enforce_max: bool,
        label: str,
    ) -> tuple[bool, str]:
        """Shared A+/A-E category-bounds check for the men's and women's Zwift categories.

        Categories rank A (highest) to E (lowest), with A+ higher than A. A rider must be no
        higher than ``max_cat`` and no lower than ``min_cat`` for the bounds that are enforced.
        Riders without a category of this kind are not blocked (the bounds simply don't apply).

        Args:
            category: The rider's category letter (e.g. "B"); blank/unknown if not categorized.
            min_cat: The squad's minimum (lowest allowed) category.
            max_cat: The squad's maximum (highest allowed) category.
            enforce_min: Whether the minimum bound is enforced.
            enforce_max: Whether the maximum bound is enforced.
            label: Human label for the category kind, used in the block message.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        enforce_min = enforce_min and bool(min_cat)
        enforce_max = enforce_max and bool(max_cat)
        if not enforce_min and not enforce_max:
            return True, ""

        order = ZWIFT_CATEGORY_ORDER  # index 0 = A+ (highest) ... index 5 = E (lowest)
        cat = (category or "").strip().upper()
        if cat not in order:
            return True, ""  # no category of this kind on record; bounds don't apply

        rider_idx = order.index(cat)
        if enforce_max and max_cat in order and rider_idx < order.index(max_cat):
            return False, f"{label} {cat} is above this squad's maximum ({max_cat})"
        if enforce_min and min_cat in order and rider_idx > order.index(min_cat):
            return False, f"{label} {cat} is below this squad's minimum ({min_cat})"
        return True, ""

    def check_zwift_eligibility(self, zwift_category: str) -> tuple[bool, str]:
        """Check a rider's (overall) Zwift category against this squad's enforced bounds.

        Args:
            zwift_category: The rider's overall ZwiftPower category letter; blank if uncategorized.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        return self._check_zwift_category_bounds(
            zwift_category,
            self.min_zwift_category,
            self.max_zwift_category,
            enforce_min=self.enforce_min_zwift_category,
            enforce_max=self.enforce_max_zwift_category,
            label="Zwift category",
        )

    def check_womens_zwift_eligibility(self, womens_category: str) -> tuple[bool, str]:
        """Check a rider's women's Zwift category against this squad's enforced bounds.

        Riders without a women's category (e.g. men, or women not yet categorized) are not
        blocked — the women's bounds only apply to riders who have a women's Zwift category.

        Args:
            womens_category: The rider's women's Zwift category letter (e.g. "B"); blank if none.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        return self._check_zwift_category_bounds(
            womens_category,
            self.min_womens_zwift_category,
            self.max_womens_zwift_category,
            enforce_min=self.enforce_min_womens_zwift_category,
            enforce_max=self.enforce_max_womens_zwift_category,
            label="women's Zwift category",
        )

    # Field-name contract for the metric bounds below: for prefix "zftp" and unit
    # "wkg" the four fields are min_zftp_wkg / max_zftp_wkg and their two
    # enforce_ twins. Sixteen explicit parameters would be worse than this getattr.
    _METRIC_UNITS = (("wkg", "W/kg", 2), ("w", "W", 0))

    def _check_metric_bounds(
        self,
        prefix: str,
        label: str,
        watts: float | None,
        wkg: float | None,
    ) -> tuple[bool, str]:
        """Check one Zwift metric against this squad's enforced W/kg and watt bounds.

        A rider with no value for an enforced bound is blocked rather than waved
        through -- unlike the category rules, which ignore riders they can't classify.
        These metrics only exist for zauth-connected riders, so "no data" here means
        "not connected", and a squad that enforces a power floor means it.

        Args:
            prefix: Field-name stem, "zftp" or "zmap".
            label: Human name for messages, e.g. "zFTP".
            watts: The rider's metric in watts, or None.
            wkg: The rider's metric in W/kg, or None.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        for unit, unit_label, places in self._METRIC_UNITS:
            value = wkg if unit == "wkg" else watts
            for bound in ("min", "max"):
                if not getattr(self, f"enforce_{bound}_{prefix}_{unit}"):
                    continue
                limit = getattr(self, f"{bound}_{prefix}_{unit}")
                if limit is None:
                    continue
                if value is None:
                    return False, f"No {label} data - connect Zwift to join"
                shown = f"{value:.{places}f}"
                if bound == "min" and Decimal(str(value)) < limit:
                    return False, f"{label} {shown} {unit_label} is below this squad's minimum ({limit})"
                if bound == "max" and Decimal(str(value)) > limit:
                    return False, f"{label} {shown} {unit_label} is above this squad's maximum ({limit})"
        return True, ""

    def check_zauth_eligibility(self, is_zauth_verified: bool) -> tuple[bool, str]:
        """Check whether a rider satisfies this squad's zauth requirement.

        A legacy or admin-granted Zwift verification does not count: the point of the
        requirement is that Zwift itself confirmed the account, which is also what makes
        zFTP/zMAP available. Squads enforcing a power bound will usually want this on,
        so the reason a rider is turned away names the connection rather than the metric.

        Args:
            is_zauth_verified: Whether the rider verified through Zwift OAuth.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        if self.require_zauth and not is_zauth_verified:
            return False, "This squad requires a Zwift account connected through zauth"
        return True, ""

    def check_zftp_eligibility(self, watts: float | None, wkg: float | None) -> tuple[bool, str]:
        """Check a rider's zFTP against this squad's enforced bounds.

        Args:
            watts: The rider's zFTP in watts, or None if not connected.
            wkg: The rider's zFTP in W/kg, or None if unknown.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        return self._check_metric_bounds("zftp", "zFTP", watts, wkg)

    def check_zmap_eligibility(self, watts: float | None, wkg: float | None) -> tuple[bool, str]:
        """Check a rider's zMAP against this squad's enforced bounds.

        Args:
            watts: The rider's zMAP in watts, or None if not connected.
            wkg: The rider's zMAP in W/kg, or None if unknown.

        Returns:
            ``(ok, reason)`` where ``reason`` explains a block.

        """
        return self._check_metric_bounds("zmap", "zMAP", watts, wkg)

    @staticmethod
    def _bounds_text(min_cat: str, max_cat: str, enforce_min: bool, enforce_max: bool) -> str:
        """Describe an enforced category range. ``max_cat`` is highest, ``min_cat`` lowest.

        Returns:
            A short range label (e.g. "B-D", "B or lower"), or "" if nothing is enforced.

        """
        emin = enforce_min and min_cat
        emax = enforce_max and max_cat
        if emin and emax:
            return f"{max_cat}-{min_cat}"
        if emax:
            return f"{max_cat} or lower"
        if emin:
            return f"{min_cat} or higher"
        return ""

    @property
    def enforcement_summary(self) -> list[str]:
        """Short labels for each membership requirement this squad enforces.

        Used to show enforcement status on the squad list. Empty when nothing is enforced.
        """
        items: list[str] = []
        if self.enforce_gender and self.gender:
            items.append(f"Gender: {self.gender}")
        zwift = self._bounds_text(
            self.min_zwift_category,
            self.max_zwift_category,
            self.enforce_min_zwift_category,
            self.enforce_max_zwift_category,
        )
        if zwift:
            items.append(f"Zwift: {zwift}")
        womens = self._bounds_text(
            self.min_womens_zwift_category,
            self.max_womens_zwift_category,
            self.enforce_min_womens_zwift_category,
            self.enforce_max_womens_zwift_category,
        )
        if womens:
            items.append(f"Women's Zwift: {womens}")
        zr = self._bounds_text(
            self.min_zwift_racing_category,
            self.max_zwift_racing_category,
            self.enforce_min_zwift_racing_category,
            self.enforce_max_zwift_racing_category,
        )
        if zr:
            items.append(f"ZR: {zr}")
        if self.require_zauth:
            items.append("Zwift connected (zauth)")
        for prefix, label in (("zftp", "zFTP"), ("zmap", "zMAP")):
            for unit, unit_label, _places in self._METRIC_UNITS:
                text = self._metric_bounds_text(prefix, unit)
                if text:
                    items.append(f"{label}: {text} {unit_label}")
        return items

    def _metric_bounds_text(self, prefix: str, unit: str) -> str:
        """Describe one metric's enforced range in one unit.

        Args:
            prefix: Field-name stem, "zftp" or "zmap".
            unit: Field-name suffix, "wkg" or "w".

        Returns:
            A short range label (e.g. "3.08-3.74", ">= 200"), or "" if nothing is enforced.

        """
        low = getattr(self, f"min_{prefix}_{unit}") if getattr(self, f"enforce_min_{prefix}_{unit}") else None
        high = getattr(self, f"max_{prefix}_{unit}") if getattr(self, f"enforce_max_{prefix}_{unit}") else None
        if low is not None and high is not None:
            return f"{low}-{high}"
        if low is not None:
            return f">= {low}"
        if high is not None:
            return f"<= {high}"
        return ""


class SquadMember(models.Model):
    """Links a user to a squad with membership status.

    Attributes:
        squad: The squad.
        user: The member.
        status: Membership status (member, pending, rejected).
        created_at: When the membership was created.
        updated_at: When the membership was last modified.

    """

    class Status(models.TextChoices):
        """Squad membership status choices."""

        MEMBER = "member", "Member"
        PENDING = "pending", "Pending"
        REJECTED = "rejected", "Rejected"

    squad = models.ForeignKey(
        Squad,
        on_delete=models.CASCADE,
        related_name="squad_members",
        help_text="The squad",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="squad_memberships",
        help_text="The squad member",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        help_text="Membership status",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the membership was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the membership was last updated")

    class Meta:
        """Meta options for SquadMember model."""

        ordering = ["user__first_name", "user__last_name"]  # noqa: RUF012
        unique_together = [("squad", "user")]  # noqa: RUF012
        verbose_name = "Squad Member"
        verbose_name_plural = "Squad Members"

    def __str__(self) -> str:
        """Return squad and user.

        Returns:
            String in format "Squad Name - User".

        """
        return f"{self.squad.name} - {self.user}"


class KeptCaptainRole(models.Model):
    """Someone meant to hold a captain role without captaining a squad.

    Manage Squads asks about anyone holding one of the event's captain roles while
    captaining none of its squads (``captain_roles.review``). Pressing Keep there makes one
    of these, and they are not asked about again for that role in that event.

    Attributes:
        event: The event whose captain role it is.
        user: Who keeps the role.
        role_id: The Discord role ID.
        kept_by: Who pressed Keep.
        created_at: When they pressed it.

    """

    retention = RetentionPolicy.cascade(
        "An answer about one person's Discord role in one event. Goes with either: both the user and the "
        "event are CASCADE."
    )

    event = models.ForeignKey(
        Event, on_delete=models.CASCADE, related_name="kept_captain_roles", help_text="The event"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="kept_captain_roles",
        help_text="Who keeps the role",
    )
    role_id = models.BigIntegerField(help_text="Discord role ID of the captain role they keep")
    kept_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who chose to keep it",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When it was kept")

    class Meta:
        """Meta options for KeptCaptainRole model."""

        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["event", "user", "role_id"], name="unique_kept_captain_role")
        ]
        verbose_name = "Kept Captain Role"
        verbose_name_plural = "Kept Captain Roles"

    def __str__(self) -> str:
        """Return who keeps which role.

        Returns:
            String in format "User keeps role 123 (Event)".

        """
        return f"{self.user} keeps role {self.role_id} ({self.event})"


# How long after notifying a squad about a sheet before it can be done again. The re-post
# @-mentions the whole squad role, so the thing being rate-limited is everyone's phone, not
# a row in a table. Long enough that a double-click or two captains acting on the same
# request cannot double-ping; short enough to re-send after a genuine correction.
AVAILABILITY_REPOST_COOLDOWN = timedelta(minutes=30)


class AvailabilityGrid(models.Model):
    """A date/time grid configuration for collecting squad member availability.

    Created by event admins or squad captains. Members respond by marking
    which time slots they are available.

    Attributes:
        id: UUID primary key for shareable member-facing URLs.
        squad: The squad this grid belongs to.
        title: Optional label; auto-generated on save if blank.
        start_date: Grid start date.
        end_date: Grid end date.
        start_time: UTC start time as "HH:MM" string.
        end_time: UTC end time as "HH:MM" string.
        slot_duration: Minutes per slot (15, 30, or 60).
        blocked_cells: JSON list of blocked cell dicts.
        status: Grid lifecycle status (draft/published/closed).
        expires: Optional date when this grid expires.
        created_by: User who created this grid.
        created_at: When the grid was created.
        updated_at: When the grid was last modified.

    """

    class Status(models.TextChoices):
        """Grid lifecycle status choices."""

        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        CLOSED = "closed", "Closed"

    class Kind(models.TextChoices):
        """What a sheet asks riders."""

        WEEKLY = "weekly", "Weekly grid"
        SERIES = "series", "Race series stages"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    squad = models.ForeignKey(
        Squad,
        on_delete=models.CASCADE,
        related_name="availability_grids",
        help_text="The squad this availability grid belongs to",
    )
    # A series sheet keeps the grid's lifecycle (draft/published/closed, notifications, the
    # pending badge) but asks about stages instead of cells: its times are SheetStage rows,
    # its answers AvailabilityResponse.stage_answers. Its date/time span is kept equal to its
    # first and last racing stage (apps.events.series.sync_sheet_span), so code that only
    # reads the span -- the participation report, My Events, the badge -- needs no branch.
    kind = models.CharField(
        max_length=10,
        choices=Kind.choices,
        default=Kind.WEEKLY,
        help_text="Weekly date x time grid, or a race series sheet of stage times",
    )
    title = models.CharField(max_length=200, blank=True, help_text="Optional label for this grid")
    start_date = models.DateField(help_text="Grid start date")
    end_date = models.DateField(help_text="Grid end date")
    start_time = models.CharField(max_length=5, help_text='UTC start time as "HH:MM"')
    end_time = models.CharField(max_length=5, help_text='UTC end time as "HH:MM"')
    slot_duration = models.PositiveSmallIntegerField(
        help_text="Minutes per time slot (15, 30, or 60)",
    )
    grid_timezone = models.CharField(
        max_length=50,
        default="UTC",
        help_text="IANA timezone used when creating this grid",
    )
    blocked_cells = models.JSONField(
        default=list,
        blank=True,
        help_text='List of blocked cells, each {"date": "YYYY-MM-DD", "time": "HH:MM"}',
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        help_text="Grid lifecycle status",
    )
    # Set every time the squad is pinged about this sheet, by the publish notification and
    # by a re-post alike. It exists to rate-limit the re-post: that message @-mentions the
    # whole squad role, so a double-click is not a duplicate row somewhere quiet, it is a
    # second notification on every rider's phone.
    last_notified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the squad was last notified in Discord about this sheet",
    )
    max_races_question = models.BooleanField(
        default=False,
        help_text="Ask responders: What is the max number of races you would like to do?",
    )
    rest_days_question = models.BooleanField(
        default=False,
        help_text="Ask responders: How many days rest between races do you require?",
    )
    hide_empty_days = models.BooleanField(
        default=False,
        help_text="Hide days where every time slot is blocked from the response/results grids",
    )
    require_race_verified_availability = models.BooleanField(
        default=False,
        help_text=(
            "Require Race Verified status before a member can submit this grid. "
            "Forced on when the parent event requires it."
        ),
    )
    expires = models.DateField(null=True, blank=True, help_text="Date when this grid expires and is no longer visible")

    # Set only on sheets a squad's AvailabilitySchedule made (apps.events.availability_schedules).
    # A sheet made by hand leaves all three empty. ``scheduled_for`` is the day the schedule
    # posted it, which is what makes the job idempotent: one sheet per schedule per post day.
    schedule = models.ForeignKey(
        "AvailabilitySchedule",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="grids",
        help_text="The schedule that made this sheet, if a schedule made it",
    )
    scheduled_for = models.DateField(
        null=True, blank=True, help_text="The day the schedule posted this sheet (in the schedule's timezone)"
    )
    reminders_sent = models.JSONField(
        default=list,
        blank=True,
        help_text="Days after posting whose reminder has been sent (or passed), e.g. [2, 4]",
    )

    # Presentation only. A single-slot grid is an ordinary grid whose time axis has one
    # row: end_date == start_date and end_time == start_time + slot_duration. Every
    # consumer -- responses, the v-report, scheduled races -- sees the same shape it
    # always did, so this flag only decides how the builder collects it and how the
    # response form renders it.
    single_slot = models.BooleanField(
        default=False,
        help_text="One date and time rather than a grid; riders answer available yes/no",
    )

    # Optional context shown to riders alongside the grid. Gated by expanded_features
    # rather than by "is any of them non-empty": a captain who fills these in and then
    # decides against showing them can untick the box without losing the text, and can
    # tick it back on next season. Blank-means-hidden would force them to delete it.
    expanded_features = models.BooleanField(
        default=False,
        help_text="Show the description and links below to riders filling in this grid",
    )
    # Rendered with `render_markdown_untrusted`, not `render_markdown`: a squad captain
    # is a rider with a Discord role, not a site admin, and event admins read these grids.
    description = models.TextField(
        blank=True,
        help_text="Markdown shown above the grid. Captain-authored, so markdown is rendered.",
    )
    website_url = models.URLField(max_length=500, blank=True, help_text="Event website")
    course_url = models.URLField(max_length=500, blank=True, help_text="Course or route details")
    recon_url = models.URLField(max_length=500, blank=True, help_text="Event recon (ride-through, preview)")
    invite_url = models.URLField(max_length=500, blank=True, help_text="Event invite / sign-up link")

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_availability_grids",
        help_text="User who created this grid",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the grid was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the grid was last updated")

    class Meta:
        """Meta options for AvailabilityGrid model."""

        ordering = ["-created_at"]  # noqa: RUF012
        verbose_name = "Availability Grid"
        verbose_name_plural = "Availability Grids"
        constraints = [  # noqa: RUF012
            # Two job runs that overlap cannot both make this week's sheet: the second insert fails.
            models.UniqueConstraint(
                fields=["schedule", "scheduled_for"],
                condition=models.Q(schedule__isnull=False),
                name="one_sheet_per_schedule_post",
            ),
        ]

    def __str__(self) -> str:
        """Return squad and title description.

        Returns:
            String in format "Squad - Title" or "Squad - Availability Grid".

        """
        return f"{self.squad} - {self.title or 'Availability Grid'}"

    def save(self, *args, **kwargs) -> None:
        """Auto-generate title if blank, then save.

        Args:
            *args: Positional arguments passed to Model.save().
            **kwargs: Keyword arguments passed to Model.save().

        """
        if not self.title:
            # A single-day grid would otherwise read "... 2026-10-27 - 2026-10-27".
            span = (
                str(self.start_date)
                if self.start_date == self.end_date
                else f"{self.start_date} - {self.end_date}"
            )
            self.title = f"{self.squad.event.title} {self.squad.name} {span}"
        super().save(*args, **kwargs)

    @property
    def require_race_verified_effective(self) -> bool:
        """Whether Race Verified status is required to submit this grid.

        Combines the grid's own setting with the parent event's floor: the event
        requirement forces the grid requirement on even if the grid was saved
        before the event toggle was enabled.

        Returns:
            True when either the grid or its event requires Race Verified status.

        """
        return bool(self.squad.event.require_race_verified_availability or self.require_race_verified_availability)

    @property
    def dates(self) -> list[str]:
        """List of date strings from start_date to end_date.

        Returns:
            List of "YYYY-MM-DD" strings for each day in the grid range.

        """
        result = []
        current = self.start_date
        while current <= self.end_date:
            result.append(current.isoformat())
            current += timedelta(days=1)
        return result

    def active_responses(self):
        """Responses from riders who are still members of this grid's squad.

        A response is keyed on (grid, user) with no link to the membership, so leaving a
        squad does not remove it -- and nothing should: the row is the rider's own answer.
        What must change is whether it COUNTS. Read through this, a rider who has left
        stops appearing as a responder, stops adding to the heatmap, stops being offered in
        the race-slot picker, and stops holding the sheet's shape lock.

        Both conditions sit in ONE ``filter()`` call deliberately. Across a multi-valued
        relation, two separate calls may match two different membership rows, so a rider
        who is a MEMBER of some other squad but only pending here would slip through.
        ``SquadMember`` is unique on (squad, user), so the join yields at most one row per
        response and needs no ``distinct()``.

        The participation report reaches the same answer from the other direction -- it
        starts from members and looks their answers up -- and uses the same status rule, so
        the two pages agree about who is in.

        Returns:
            A queryset of this grid's responses from current squad members.

        """
        return self.responses.filter(
            user__squad_memberships__squad=self.squad,
            user__squad_memberships__status=SquadMember.Status.MEMBER,
        )

    @property
    def response_count(self) -> int:
        """The number of responses for this grid from current squad members.

        Returns:
            Count of this grid's responses whose rider is still in the squad.

        """
        return self.active_responses().count()

    @property
    def is_series(self) -> bool:
        """Check if this is a race series sheet of stage times.

        Returns:
            True for a series sheet.

        """
        return self.kind == self.Kind.SERIES

    @property
    def is_draft(self) -> bool:
        """Check if grid is in draft status.

        Returns:
            True if status is draft.

        """
        return self.status == self.Status.DRAFT

    @property
    def is_published(self) -> bool:
        """Check if grid is published.

        Returns:
            True if status is published.

        """
        return self.status == self.Status.PUBLISHED

    @property
    def in_notify_cooldown(self) -> bool:
        """Report whether the squad was pinged about this sheet too recently to ping again.

        Read by the templates so the Re-Post control can say why it is unavailable. The view
        does not trust it -- it claims the cooldown in the database -- but a control that
        silently does nothing is worse than one that explains itself.

        Returns:
            True while another re-post would be refused.

        """
        if self.last_notified_at is None:
            return False
        return timezone.now() - self.last_notified_at < AVAILABILITY_REPOST_COOLDOWN

    @property
    def is_closed(self) -> bool:
        """Check if grid is closed.

        Returns:
            True if status is closed.

        """
        return self.status == self.Status.CLOSED

    @property
    def next_period_start_date(self) -> date:
        """Default start date for a copy of this grid: shifted by the grid's length.

        For a 7-day grid this lands on the day after ``end_date`` — i.e. the start
        of the next equivalent period.

        Returns:
            Suggested start date for a copy.

        """
        return self.start_date + timedelta(days=(self.end_date - self.start_date).days + 1)

    @property
    def next_period_end_date(self) -> date:
        """Default end date for a copy of this grid: shifted by the grid's length.

        Returns:
            Suggested end date for a copy.

        """
        return self.end_date + timedelta(days=(self.end_date - self.start_date).days + 1)


class SheetStage(models.Model):
    """A squad's date and time for one stage of a race series, on its series sheet.

    Attributes:
        grid: The squad's series sheet (an ``AvailabilityGrid`` of kind series).
        stage: The event's stage.
        racing: False when the squad sits this stage out.
        starts_at: When the squad races it (UTC), or None while it has no time.
        not_racing_reason: Shown to riders when the squad is not racing the stage.
        course: The course option the squad races, when the stage has more than one. None
            means none was picked (``apps.events.series.squad_courses`` fills the gap).

    """

    retention = RetentionPolicy.keep(
        "A squad's race schedule: one start time per stage. No personal content."
    )

    grid = models.ForeignKey(
        AvailabilityGrid,
        on_delete=models.CASCADE,
        related_name="sheet_stages",
        help_text="The squad's series sheet",
    )
    stage = models.ForeignKey(
        SeriesStage,
        on_delete=models.CASCADE,
        related_name="sheet_stages",
        help_text="The event's stage",
    )
    racing = models.BooleanField(default=True, help_text="Whether the squad races this stage")
    starts_at = models.DateTimeField(null=True, blank=True, help_text="When the squad races the stage (UTC)")
    not_racing_reason = models.CharField(
        max_length=200, blank=True, help_text="Shown to riders when the squad is not racing this stage"
    )
    course = models.ForeignKey(
        StageCourse,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sheet_stages",
        help_text="The course option the squad races, when the stage has more than one",
    )

    class Meta:
        """Meta options for SheetStage model."""

        ordering = ["stage__order", "stage__pk"]  # noqa: RUF012
        unique_together = [("grid", "stage")]  # noqa: RUF012
        verbose_name = "Sheet Stage"
        verbose_name_plural = "Sheet Stages"

    def __str__(self) -> str:
        """Return the stage and its time.

        Returns:
            String in format "Stage name @ start" or "Stage name (not racing)".

        """
        if not self.racing:
            return f"{self.stage} (not racing)"
        return f"{self.stage} @ {self.starts_at:%Y-%m-%d %H:%M} UTC" if self.starts_at else f"{self.stage} (no time)"

    @property
    def is_open(self) -> bool:
        """Whether riders can answer this stage: the squad races it and has timed it.

        Returns:
            True when racing with a start time.

        """
        return self.racing and self.starts_at is not None


class AvailabilityResponse(models.Model):
    """A single member's availability selections for an availability grid.

    Each user can submit one response per grid. Submitting again overwrites
    the previous response.

    Attributes:
        grid: The availability grid this response belongs to.
        user: The responding member.
        available_cells: JSON list of cells the user marked as available.
        stage_answers: Series sheets only: the rider's answer to each stage.
        checked_at: Series sheets only: when the rider last saved or confirmed their answers.
        created_at: When the response was created.
        updated_at: When the response was last modified.

    """

    class StageAnswer(models.TextChoices):
        """A rider's answer to one stage of a series sheet."""

        AVAILABLE = "available", "Available"
        MAYBE = "maybe", "Maybe"
        NO = "no", "No"

    grid = models.ForeignKey(
        AvailabilityGrid,
        on_delete=models.CASCADE,
        related_name="responses",
        help_text="The availability grid this response belongs to",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="availability_responses",
        help_text="The responding member",
    )
    available_cells = models.JSONField(
        default=list,
        blank=True,
        help_text='List of available cells, each {"date": "YYYY-MM-DD", "time": "HH:MM"}',
    )
    max_races = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Max number of races the responder wants to do",
    )
    rest_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Number of rest days required between races",
    )
    # Keyed by SeriesStage pk. "for" is the stage's start time the answer was given for
    # (apps.events.series.stamp); once the squad moves the stage the answer no longer
    # matches and the rider is asked again. Only real answers are stored, never blanks.
    stage_answers = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            'Series sheets only: {"<stage id>": {"answer": "available|maybe|no", "note": "...", '
            '"for": "<start time answered for>"}}'
        ),
    )
    checked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Series sheets only: when the rider last saved their answers, or confirmed them in Discord",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the response was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the response was last updated")

    class Meta:
        """Meta options for AvailabilityResponse model."""

        ordering = ["user__first_name", "user__last_name"]  # noqa: RUF012
        unique_together = [("grid", "user")]  # noqa: RUF012
        verbose_name = "Availability Response"
        verbose_name_plural = "Availability Responses"

    def __str__(self) -> str:
        """Return user and grid description.

        Returns:
            String in format "User - Grid".

        """
        return f"{self.user} - {self.grid}"


class AvailabilityPost(models.Model):
    """The latest ``/availability`` post for a series sheet, so it can be kept up to date.

    One per sheet: a newer post takes the row over, and the older message loses its buttons.
    See ``apps.events.availability_post``.

    Attributes:
        grid: The series sheet the post is about.
        stage: The stage it asks about: the squad's next race when it was posted.
        channel_id: The Discord channel it is in.
        message_id: The Discord message.
        site_url: The site's address, for the link on its button.
        posted_at: When it was posted. A rider who has checked since gets a tick.

    """

    retention = RetentionPolicy.keep(
        "One row per series sheet: where its latest Discord post is. No personal content."
    )

    grid = models.OneToOneField(
        AvailabilityGrid,
        on_delete=models.CASCADE,
        related_name="discord_post",
        help_text="The series sheet the post is about",
    )
    stage = models.ForeignKey(
        SeriesStage,
        on_delete=models.CASCADE,
        related_name="discord_posts",
        help_text="The stage the post asks about",
    )
    channel_id = models.BigIntegerField(help_text="Discord channel the post is in")
    message_id = models.BigIntegerField(unique=True, help_text="Discord message ID of the post")
    site_url = models.URLField(help_text="The site's address, for the link on the post's button")
    posted_at = models.DateTimeField(help_text="When it was posted")

    class Meta:
        """Meta options for AvailabilityPost model."""

        verbose_name = "Availability Post"
        verbose_name_plural = "Availability Posts"

    def __str__(self) -> str:
        """Return the sheet and stage.

        Returns:
            String in format "Sheet - Stage".

        """
        return f"{self.grid} - {self.stage}"


class AvailabilitySlotSelection(models.Model):
    """A named selection of riders for a specific date/time slot in an availability grid.

    Event admins create these from the results heatmap to plan races.
    Stores UTC coordinates consistent with AvailabilityResponse.available_cells.

    Attributes:
        grid: The availability grid this selection belongs to.
        name: Display name for this slot (e.g., "Race 1").
        slot_date: UTC date of the selected cell.
        slot_time: UTC time of the selected cell as "HH:MM".
        selected_users: Users selected for this slot.
        created_by: User who created this selection.
        created_at: When the selection was created.
        updated_at: When the selection was last modified.

    """

    class Status(models.TextChoices):
        """Scheduling status for a named slot."""

        NONE = "none", "None"
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"

    grid = models.ForeignKey(
        AvailabilityGrid,
        on_delete=models.CASCADE,
        related_name="slot_selections",
        help_text="The availability grid this selection belongs to",
    )
    name = models.CharField(max_length=200, help_text="Display name for this slot selection")
    slot_date = models.DateField(help_text="UTC date of the selected cell")
    slot_time = models.CharField(max_length=5, help_text='UTC time as "HH:MM"')
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.NONE,
        help_text="Scheduling status (none, pending, confirmed)",
    )
    opponent = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Optional opponent team or rider name for this scheduled race",
    )
    event_invite_url = models.URLField(
        blank=True,
        default="",
        help_text="Optional invite link to the scheduled event/race",
    )
    course_url = models.URLField(
        blank=True,
        default="",
        help_text="Optional link to the course/route page",
    )
    laps = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional number of laps for this race",
    )
    custom_finish_km = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional custom finish distance in km (e.g. 13.5)",
    )
    powerups = models.JSONField(
        default=list,
        blank=True,
        help_text="Optional list of enabled Zwift power-up slugs (ttt_planner.PowerUp.slug values)",
    )
    thread_link = models.URLField(
        blank=True,
        default="",
        help_text="Optional URL to a Discord thread for this race",
    )
    selected_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="availability_selections",
        help_text="Users selected for this slot",
    )
    substitutes = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="substitute_slot_selections",
        help_text="Optional substitute riders available to step in",
    )
    directeurs_sportifs = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="SlotDS",
        through_fields=("selection", "user"),
        related_name="directing_slot_selections",
        help_text="Team members helping with this race (DS); given the squad role while assigned",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_slot_selections",
        help_text="User who created this selection",
    )
    created_at = models.DateTimeField(auto_now_add=True, help_text="When the selection was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the selection was last modified")

    class Meta:
        """Meta options for AvailabilitySlotSelection model."""

        ordering = ["slot_date", "slot_time"]  # noqa: RUF012
        unique_together = [("grid", "slot_date", "slot_time")]  # noqa: RUF012
        verbose_name = "Availability Slot Selection"
        verbose_name_plural = "Availability Slot Selections"

    def __str__(self) -> str:
        """Return name and slot description.

        Returns:
            String in format "Name (date time)".

        """
        return f"{self.name} ({self.slot_date} {self.slot_time})"

    @property
    def race_datetime_utc(self) -> datetime:
        """The race start as a tz-aware UTC datetime (combining slot_date + slot_time)."""
        try:
            slot_t = time.fromisoformat(self.slot_time)
        except ValueError:
            slot_t = time(0, 0)
        return datetime.combine(self.slot_date, slot_t, tzinfo=UTC)

    @property
    def powerup_objects(self) -> list:
        """The enabled ``PowerUp`` records, in their configured display order.

        Resolves the stored slugs against ``ttt_planner.PowerUp``. Unknown slugs
        (e.g. a power-up later deleted) are skipped.

        Returns:
            A list of ``PowerUp`` instances.

        """
        slugs = self.powerups or []
        if not slugs:
            return []
        from apps.ttt_planner.models import PowerUp  # local import avoids a cross-app import cycle

        return list(PowerUp.objects.filter(slug__in=slugs))

    @property
    def powerup_labels(self) -> list[str]:
        """The enabled power-up names, in their configured display order."""
        return [p.name for p in self.powerup_objects]


class SlotDS(models.Model):
    """Through model linking a Directeur Sportif (DS) to a scheduled race.

    A DS is any team member helping with a race. When added they are given the squad's
    Discord role (``team_discord_role``); a daily sweep removes it after the race. We only
    remove what we assigned, and never strip a role the user holds for another reason.

    Attributes:
        selection: The scheduled race (slot selection).
        user: The DS team member.
        role_was_assigned: True only if we actually added the squad role (they didn't already hold it).
        role_removed_at: When the role was removed/handled; null while still assigned.
        added_by: Admin who added the DS.
        added_at: When the DS was added.

    """

    selection = models.ForeignKey(
        AvailabilitySlotSelection,
        on_delete=models.CASCADE,
        related_name="ds_assignments",
        help_text="The scheduled race this DS helps with",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ds_assignments",
        help_text="The Directeur Sportif",
    )
    role_was_assigned = models.BooleanField(
        default=False,
        help_text="Whether we added the squad role (only then do we remove it later)",
    )
    role_removed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the squad role was removed/handled for this DS (null while active)",
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="added_ds_assignments",
        help_text="Admin who added this DS",
    )
    added_at = models.DateTimeField(default=timezone.now, help_text="When the DS was added")

    class Meta:
        """Meta options for SlotDS model."""

        ordering = ["added_at"]  # noqa: RUF012
        unique_together = [("selection", "user")]  # noqa: RUF012
        verbose_name = "Slot Directeur Sportif"
        verbose_name_plural = "Slot Directeurs Sportifs"

    def __str__(self) -> str:
        """Return DS and race description.

        Returns:
            String in format "DS <user> for <race>".

        """
        return f"DS {self.user} for {self.selection}"


class AvailabilityGridTemplate(models.Model):
    """A reusable, per-squad availability-grid configuration.

    Stores the date-independent shape of a grid (times, slot size, timezone, and the
    optional questions) so captains can spin up a new draft grid for the squad without
    rebuilding the configuration each time. Times are stored as **local** "HH:MM" in
    ``timezone``; the apply flow converts them to UTC for the chosen dates so DST is
    handled correctly. Blocked times are kept by weekday and local time (``blocked_slots``),
    not by date, so they land on the same days of every sheet made from the template,
    including the weekly schedule's. A shared template is offered to the other squads of
    the same event, never to another event's.

    Attributes:
        squad: The squad this template belongs to.
        name: Library label shown in the template picker.
        start_time: Local start time as "HH:MM".
        end_time: Local end time as "HH:MM".
        grid_timezone: IANA timezone the times are expressed in.
        slot_duration: Minutes per slot (15, 30, or 60).
        default_length_days: Number of days a grid spans; used to derive end date on apply.
        max_races_question: Carry the "max races" question onto created grids.
        rest_days_question: Carry the "rest days" question onto created grids.
        blocked_slots: Times riders can't pick, as ``{"weekday": 0-6 (Monday = 0), "time":
            "HH:MM"}`` in ``grid_timezone``; on a sheet longer than a week they repeat weekly.
        require_race_verified_availability: Only Race Verified riders may answer sheets made
            from this template.
        created_by: User who created this template.
        created_at: When the template was created.
        updated_at: When the template was last modified.

    """

    squad = models.ForeignKey(
        Squad,
        on_delete=models.CASCADE,
        related_name="availability_templates",
        help_text="The squad this template belongs to",
    )
    name = models.CharField(max_length=200, help_text="Label shown in the template picker")
    start_time = models.CharField(max_length=5, help_text='Local start time as "HH:MM"')
    end_time = models.CharField(max_length=5, help_text='Local end time as "HH:MM"')
    grid_timezone = models.CharField(
        max_length=50,
        default="UTC",
        help_text="IANA timezone the times are expressed in",
    )
    slot_duration = models.PositiveSmallIntegerField(help_text="Minutes per time slot (15, 30, or 60)")
    default_length_days = models.PositiveSmallIntegerField(
        default=7,
        help_text="Number of days a created grid spans (used to derive the end date on apply)",
    )
    max_races_question = models.BooleanField(
        default=False,
        help_text="Carry the max-races question onto grids created from this template",
    )
    # A template is meant to be a whole starting point, so it carries every grid
    # setting the builder can produce -- not just the times. Anything omitted here is
    # silently dropped when the template is applied, which reads as the setting having
    # been forgotten rather than never saved.
    hide_empty_days = models.BooleanField(
        default=False,
        help_text="Hide days with no available times on grids made from this template",
    )
    single_slot = models.BooleanField(
        default=False,
        help_text="Grids from this template are a single date and time",
    )
    expanded_features = models.BooleanField(
        default=False,
        help_text="Show the description and links below on grids made from this template",
    )
    description = models.TextField(blank=True, help_text="Markdown shown above the grid")
    website_url = models.URLField(max_length=500, blank=True, help_text="Event website")
    course_url = models.URLField(max_length=500, blank=True, help_text="Course or route details")
    recon_url = models.URLField(max_length=500, blank=True, help_text="Event recon")
    invite_url = models.URLField(max_length=500, blank=True, help_text="Event invite / sign-up link")

    shared = models.BooleanField(
        default=False,
        help_text=(
            "Offer this template to every squad in this event, not just this one. Shared templates "
            "carry the times and timezone they were built with, so the squad using one "
            "is told to check both."
        ),
    )
    rest_days_question = models.BooleanField(
        default=False,
        help_text="Carry the rest-days question onto grids created from this template",
    )
    require_race_verified_availability = models.BooleanField(
        default=False,
        help_text="Only Race Verified riders may answer sheets made from this template",
    )
    blocked_slots = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            'Blocked times, each {"weekday": 0-6 (Monday = 0), "time": "HH:MM"} in the template\'s '
            "timezone. They land on the matching days of every sheet made from the template."
        ),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_availability_templates",
        help_text="User who created this template",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the template was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the template was last updated")

    class Meta:
        """Meta options for AvailabilityGridTemplate model."""

        ordering = ["name"]  # noqa: RUF012
        verbose_name = "Availability Grid Template"
        verbose_name_plural = "Availability Grid Templates"

    def __str__(self) -> str:
        """Return squad and template name.

        Returns:
            String in format "Squad - Name".

        """
        return f"{self.squad} - {self.name}"


class AvailabilitySchedule(models.Model):
    """A squad's standing order to post a new availability sheet every week, from a template.

    Each week, on ``weekday`` at ``post_time`` in ``schedule_timezone``, the job
    (``apps.events.availability_schedules.run_schedules``) makes a sheet from ``template``
    covering ``starts_after_days`` days later, publishes it and posts it to the squad's channel
    (or leaves it a draft and DMs the captains). Later it reminds the riders who have not
    answered, on each day in ``reminder_days``, and closes the sheet ``close_after_days`` after
    posting. One schedule per squad; a paused one does nothing at all.

    Attributes:
        squad: The squad it posts for.
        template: The template each sheet is made from. Deleting it leaves the schedule with
            nothing to post, which the page says.
        active: False while paused.
        weekday: Day to post, Monday = 0.
        post_time: Local "HH:MM" to post at.
        schedule_timezone: IANA timezone of ``weekday`` and ``post_time``.
        starts_after_days: Days from posting to the sheet's first day.
        reminder_days: Days after posting on which to remind riders who have not answered.
        close_after_days: Days after posting to close the sheet; None (or 0) leaves it open.
        publish_mode: Publish and post, or make a draft and DM the captains.
        skip_date: A post day to skip, set by "Skip next".
        not_before: Posts due before this are never made, so saving or resuming a schedule
            after this week's time has passed waits for next week instead of posting late.
        base_url: The site's address, taken from the page that saved the schedule, for the
            links the job posts (it has no request of its own).
        draft_warned_for: The post day whose captains were told that an unpublished draft
            was in the way, so they are told once.
        last_note: What the job last did or why it could not, shown on the schedule page.
        last_note_at: When ``last_note`` was written.

    """

    retention = RetentionPolicy.keep(
        "A squad's posting schedule: a template, a weekday and some times. No personal content."
    )

    class PublishMode(models.TextChoices):
        """What the job does with each sheet it makes."""

        PUBLISH = "publish", "Publish it and post it to the squad's channel"
        DRAFT = "draft", "Make a draft and DM the captains to publish it"

    WEEKDAYS = (
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    )

    squad = models.OneToOneField(
        Squad,
        on_delete=models.CASCADE,
        related_name="availability_schedule",
        help_text="The squad this schedule posts for",
    )
    template = models.ForeignKey(
        AvailabilityGridTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="schedules",
        help_text="The template each sheet is made from",
    )
    active = models.BooleanField(default=True, help_text="False while the schedule is paused")
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS, default=4, help_text="Day to post (Monday = 0)")
    post_time = models.CharField(max_length=5, default="18:00", help_text='Local time to post, "HH:MM"')
    schedule_timezone = models.CharField(
        max_length=50, default="UTC", help_text="IANA timezone of the post day and time"
    )
    starts_after_days = models.PositiveSmallIntegerField(
        default=7, help_text="Days from posting to the sheet's first day"
    )
    reminder_days = models.JSONField(
        default=list, blank=True, help_text="Days after posting to remind riders who have not answered"
    )
    close_after_days = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Days after posting to close the sheet (blank: leave it open)"
    )
    publish_mode = models.CharField(
        max_length=10, choices=PublishMode.choices, default=PublishMode.PUBLISH, help_text="What to do with each sheet"
    )
    skip_date = models.DateField(null=True, blank=True, help_text="A post day to skip")
    not_before = models.DateTimeField(default=timezone.now, help_text="Posts due before this are not made")
    base_url = models.CharField(max_length=200, blank=True, help_text="The site address used in posted links")
    draft_warned_for = models.DateField(
        null=True, blank=True, help_text="The post day whose captains were told a draft was in the way"
    )
    last_note = models.CharField(max_length=500, blank=True, help_text="What the job last did, or why it could not")
    last_note_at = models.DateTimeField(null=True, blank=True, help_text="When last_note was written")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_availability_schedules",
        help_text="Who last saved the schedule",
    )
    created_at = models.DateTimeField(default=timezone.now, help_text="When the schedule was created")
    updated_at = models.DateTimeField(auto_now=True, help_text="When the schedule was last saved")

    class Meta:
        """Meta options for AvailabilitySchedule model."""

        verbose_name = "Availability Schedule"
        verbose_name_plural = "Availability Schedules"

    def __str__(self) -> str:
        """Return the squad and when it posts.

        Returns:
            String in format "Squad - Fridays 18:00 Europe/London".

        """
        return f"{self.squad} - {self.get_weekday_display()}s {self.post_time} {self.schedule_timezone}"
