# API Reference

The platform provides two REST APIs built with Django Ninja.

## Discord Bot API

Base URL: `/api/dbot/`

### Authentication

All endpoints require these headers:

| Header | Description |
|--------|-------------|
| `X-API-Key` | Must match `DBOT_AUTH_KEY` constance setting |
| `X-Guild-Id` | Must match `GUILD_ID` constance setting |
| `X-Discord-User-Id` | The requesting user's Discord ID, or the bot's own ID for calls no person triggered (periodic syncs, the member-leave report) |

### Endpoints

#### GET /api/dbot/my_profile

Get the combined profile for the requesting Discord user.

**Response:**
```json
{
  "user": {
    "discord_id": "123456789",
    "discord_username": "user#1234",
    "first_name": "John",
    "last_name": "Doe",
    "zwid": 12345,
    "zwid_verified": true
  },
  "zwiftpower": {
    "name": "John Doe",
    "team": "The Coalition",
    "ftp": 280,
    "weight": 75.0
  },
  "zwiftracing": {
    "rating": 850,
    "division": 2
  },
  "is_race_ready": true,
  "race_ready_role_id": "1234567890123456789"
}
```

#### GET /api/dbot/teammate_profile/{zwid}

Get the combined profile for any teammate by Zwift ID.

**Parameters:**
- `zwid` (path) - Zwift user ID

**Response:** Same as `/my_profile` (but includes `account` object instead of `discord_username`)

#### GET /api/dbot/search_teammates

Search for teammates by name (for Discord autocomplete).

**Parameters:**
- `q` (query) - Search query (minimum 2 characters)

**Response:**
```json
{
  "results": [
    {
      "zwid": 12345,
      "name": "John Doe",
      "flag": "us"
    }
  ]
}
```

#### GET /api/dbot/team_links

Generate a magic link to the team links page for the requesting Discord user.

**Response:**
```json
{
  "magic_link_url": "https://domain.com/m/abc123/",
  "expires_in_seconds": 300,
  "redirect_to": "/team/links/"
}
```

#### GET /api/dbot/zwiftpower_profile/{zwid}

Get ZwiftPower data for a rider.

**Parameters:**
- `zwid` (path) - Zwift user ID

**Response:**
```json
{
  "name": "John Doe",
  "team": "The Coalition",
  "ftp": 280,
  "weight": 75.0,
  "category": "B",
  "race_count": 42
}
```

#### POST /api/dbot/sync_guild_roles

Sync all Discord roles to Django.

**Body:**
```json
{
  "roles": [
    {
      "id": "123456789",
      "name": "Team Member",
      "color": 16711680,
      "position": 5
    }
  ]
}
```

**Response:**
```json
{
  "synced": 10
}
```

#### POST /api/dbot/sync_guild_members

Push the bot's view of the guild members to Django. See [Guild Sync](guild-sync.md) for details.
This push upserts members and clears departures for members it lists, but **never marks anyone as
left** (`left` is always 0 and `departures_evaluated` is `false`): the bot's list comes from its
gateway cache, which can be partial after a restart, so only the platform's scheduled REST sync
decides departures from a member list.

`observed_at` is optional: an ISO-8601 UTC time when the bot read the list. A departure recorded
at or after it is not cleared, and is counted in `rejoin_deferred`. If it is missing or cannot be
read, the platform uses its own clock; a time in the future is treated as now.

**Body:**
```json
{
  "observed_at": "2026-09-16T12:00:00Z",
  "members": [...]
}
```

**Response:**
```json
{
  "created": 5,
  "updated": 10,
  "rejoined": 1,
  "rejoin_deferred": 0,
  "left": 0,
  "linked": 2,
  "departures_evaluated": false,
  "departures_refused": "",
  "departures_skipped": 0,
  "total_received": 1145,
  "total_active": 1150
}
```

#### POST /api/dbot/member_left/{discord_id}

Record that a member has just left the guild. The bot calls it from its member-remove event,
sending its own user ID as `X-Discord-User-Id`. The departure is stamped at once, so the rider is
signed out on their next request and their API keys stop working. See
[Guild Sync](guild-sync.md#the-leave-report).

**Parameters:**
- `discord_id` (path) - The departed member's Discord ID: 1-20 ASCII digits, otherwise 400

**Body** (every field optional; `{}` is valid; only used to create a row the platform does not have):
```json
{
  "username": "leaver",
  "display_name": "The Leaver",
  "avatar_hash": "a1b2c3",
  "is_bot": false
}
```

**Response:**
```json
{
  "status": "departed",
  "created": false,
  "ticket_created": true
}
```

`status` is `departed`, or `already_departed` when the member was already recorded as left. In
that case no ticket is filed, but the departure time is moved up to now, so a member list read
before this report cannot clear it. For a member the platform had no row for (`created: true`), a
ticket is filed only when a site account has that Discord ID. Safe to repeat. Errors: 401 bad
auth, 400 bad ID or a missing or non-JSON body, 422 a field of the wrong type.

#### POST /api/dbot/sync_user_roles/{discord_id}

Sync a single user's Discord roles.

**Parameters:**
- `discord_id` (path) - Discord user ID

**Body:**
```json
{
  "roles": {
    "123456789": "Team Member",
    "987654321": "Captain"
  }
}
```

**Response:**
```json
{
  "updated": true,
  "is_race_ready": true,
  "race_ready_role_id": "1234567890123456789"
}
```

#### POST /api/dbot/roster_filter

Create a filtered roster link from Discord channel members.

**Body:**
```json
{
  "discord_ids": ["123456789", "987654321"],
  "channel_name": "race-team-a"
}
```

**Response:**
```json
{
  "filter_id": "uuid",
  "url": "https://domain.com/team/roster/f/uuid/",
  "expires_in_seconds": 300,
  "member_count": 2,
  "channel_name": "race-team-a"
}
```

#### POST /api/dbot/availability

Post a race-series squad's next race in its Discord channel, for `/availability`. The requesting user must be a team member who is in the squad or manages its availability.

**Body:**
```json
{
  "channel_id": "123456789",
  "bot_user_id": "987654321",
  "squad_id": null
}
```

`channel_id` is where the command was run (a thread's parent channel). `bot_user_id` is the bot's own ID: the call is refused when the site posts as a different bot. `squad_id` is only sent after a `choose` answer.

**Response:**
```json
{
  "status": "posted",
  "message": "Posted and pinged the squad: https://discord.com/channels/...",
  "squads": []
}
```

`status` is `posted`, `existing` (a recent post is linked instead), `choose` (pick from `squads`, each `{"id", "label"}`, and call again) or `refused`. `message` is ready to show.

#### POST /api/dbot/availability/confirm

Record a press of "Mine is right" for the requesting user. The body is `{"message_id": "123456789"}`; the answer has the same shape, with `status` `confirmed` or `refused`.

#### GET /api/dbot/lets_race

Get the message `/lets_race` posts in a race's thread. The requesting user must be a team member.

**Parameters:**
- `channel_id` (query) - The thread the command was run in
- `voice_channel_id` (query, optional) - A voice channel to name when the squad has none set on the site

**Response:**
```json
{
  "status": "ready",
  "message": "🚴 **Let's race! Stage 3**\n**Start:** <t:1735500600:F> ..."
}
```

`status` is `ready` (show `message` to everybody) or `refused` (show it only to the person who asked, for example when no race is linked to the thread).

#### POST /api/dbot/membership_application

Create a new membership application from Discord modal.

**Body:**
```json
{
  "discord_id": "123456789",
  "discord_username": "user#1234",
  "server_nickname": "Nickname",
  "avatar_url": "https://cdn.discordapp.com/...",
  "modal_form_data": {"interest": "Racing"}
}
```

**Response:**
```json
{
  "id": "uuid",
  "discord_id": "123456789",
  "discord_username": "user#1234",
  "status": "pending",
  "application_url": "https://domain.com/team/apply/uuid/",
  "is_complete": false,
  "date_created": "2024-01-15T10:30:00+00:00",
  "already_exists": false
}
```

#### GET /api/dbot/membership_application/{discord_id}

Get membership application by Discord ID.

**Parameters:**
- `discord_id` (path) - Discord user ID

**Response:**
```json
{
  "id": "uuid",
  "discord_id": "123456789",
  "discord_username": "user#1234",
  "status": "pending",
  "status_display": "Pending Review",
  "application_url": "https://domain.com/team/apply/uuid/",
  "is_complete": true,
  "is_editable": true
}
```

#### POST /api/dbot/update_zp_team

Trigger the ZwiftPower team riders update task.

**Response:**
```json
{
  "status": "queued",
  "message": "ZwiftPower team update task has been queued."
}
```

#### POST /api/dbot/update_zp_results

Trigger the ZwiftPower team results update task.

**Response:**
```json
{
  "status": "queued",
  "message": "ZwiftPower team results update task has been queued."
}
```

---

## Background Tasks

Scheduled and manually-triggerable tasks live in `gotta_bike_platform/task_registry.py`. There is no public HTTP API for triggering tasks — the previous `/api/cron/` endpoints were removed.

- **Scheduled execution**: the in-process APScheduler (`uv run python manage.py scheduler`) reads `TASK_REGISTRY`, filters entries with `scheduled=True`, and registers each with its `SCHEDULER_*_HOURS` Constance interval.
- **Manual execution**: admins can fire any registry entry from `/site/config/background_tasks/` (requires `app_admin` or superuser).
- Both paths enqueue via django-tasks; the `db_worker` process executes the queued task.

To add a new task, import it in `task_registry.py` and add an entry:

```python
from apps.your_app.tasks import your_task

TASK_REGISTRY: dict[str, dict[str, Any]] = {
    "your_task_name": {
        "task": your_task,
        "description": "What the task does",
        "scheduled": True,                                  # omit for manual-only
        "hours_setting": "SCHEDULER_YOUR_TASK_HOURS",       # only if scheduled
        # "kwargs": {...},                                  # optional
    },
}
```

If scheduled, also add the matching `SCHEDULER_*_HOURS` Constance setting in `settings.py` and list it in the `Scheduler` fieldset.

---

## URL Routes

| Route | Description |
|-------|-------------|
| `/` | Home page |
| `/about/` | About page |
| `/admin/` | Django admin |
| `/accounts/` | allauth (login, logout, MFA) |
| `/user/` | User profile and settings |
| `/team/` | Team management |
| `/team/roster/` | Team roster |
| `/team/roster/f/{uuid}/` | Filtered roster view |
| `/team/links/` | Team links |
| `/team/verification/` | Verification records (approvers only) |
| `/team/applications/` | Membership applications (admins only) |
| `/team/apply/{uuid}/` | Public membership application form |
| `/team/performance-review/` | Performance review |
| `/team/team-feed/` | Team social media feed |
| `/page/<slug>/` | CMS pages |
| `/data-connections/` | Google Sheets exports |
| `/site/config/` | Site configuration (admin) |
| `/api/dbot/` | Discord bot API |
| `/m/` | Magic links (legacy) |
