# Discord Bot

The Discord bot provides slash commands for users to interact with the team platform.

## Setup

### Requirements

1. Create a bot at [Discord Developer Portal](https://discord.com/developers/applications)
2. Enable these Privileged Gateway Intents:
   - **Server Members Intent** - Required for guild member sync
3. Invite bot to your server with required permissions:
   - Read Messages/View Channels
   - Send Messages
   - Manage Roles (for race ready role assignment)

### Environment Variables

```bash
DISCORD_BOT_TOKEN=your_bot_token
DISCORD_GUILD_ID=your_guild_id  # For instant command registration
API_BASE_URL=https://your-domain.com
API_KEY=your_dbot_auth_key  # Must match DBOT_AUTH_KEY in Django
```

### Instant Command Registration

By default, Discord slash commands take up to 1 hour to register globally. For instant registration during development:

```python
# src/bot.py
guild_id = os.getenv("DISCORD_GUILD_ID")
debug_guilds = [int(guild_id)] if guild_id else None
bot = commands.Bot(intents=intents, debug_guilds=debug_guilds)
```

## Cogs

The bot is organized into cogs (modules):

| Cog | File | Description |
|-----|------|-------------|
| About | `about.py` | Informational commands |
| Availability | `availability.py` | The next-race availability post and its button |
| LetsRace | `lets_race.py` | A race's start, course and voice channel, posted where it is run |
| Diagnostics | `diagnostics.py` | Debug commands (debug mode only) |
| MemberSync | `member_sync.py` | Sync Discord members to Django |
| RoleSync | `role_sync.py` | Sync Discord roles to Django |
| TeamLinks | `team_links.py` | Team link magic URLs |
| ZwiftPower | `zwiftpower.py` | ZwiftPower and profile commands |

## Slash Commands

### Everyone

| Command | Description |
|---------|-------------|
| `/help` | Get philosophical wisdom about Zwift racing |
| `/my_profile` | View your combined ZwiftPower and Zwift Racing profile |
| `/teammate_profile` | View a teammate's profile (with autocomplete search) |
| `/team_links` | Get a link to the team links page |
| `/sync_my_roles` | Sync your Discord roles to the team database |
| `/availability` | Ask your squad to check their availability for the next race (see below) |
| `/lets_race` | Post a race's start time, course and voice channel (see below) |

#### `/availability`

For squads in a race series. Run it in the squad's channel, or a thread there; from any other channel it uses your own squad, and asks which one if you have several. It always posts in the squad's own channel.

The post shows the squad's next race: its time, course, whether there are riders enough, and who answered what. Riders' notes are never shown. Two buttons sit under it:

- **Mine is right** confirms the answer you already gave, and puts a tick by your name.
- **Change mine** opens your answers on the site. Saving there gives you the tick too.

The post follows the site: it is redrawn when someone answers, a stage time or lineup changes, or the sheet is closed. A rider in the lineup who answers No is flagged at the top. Once the race starts, the buttons go.

**Who can use it:** the squad's riders and leaders, and anyone else who can manage its availability. Only those who can manage it ping the squad role, at most once every 30 minutes, counted together with the site's Re-Post button. A new post takes the buttons off the one before it.

The site makes the post, so its Discord bot token (site settings, Discord Guild) must belong to the same bot that runs the commands. If not, the command says so and posts nothing.

#### `/lets_race`

Everybody where it is run sees the reply, and nobody is pinged. There are two versions, picked by where you run it.

**In a scheduled race's thread**, it shows the race:

- **Start**, in each reader's own time zone.
- **Course:** the course link on the race, or the one on its availability sheet. Discord shows no preview of it.
- **Voice channel:** the squad's audio channel. Without one, the voice channel `/audio_channel` finds by name.

A race's thread is the one whose link is on the race, whether the site made it or a captain pasted the link. If several races share a thread, the reply is about the one on now, or the next one.

**In the channel of a squad in a race series, or any thread there**, it shows the stage the squad is racing now or next. No scheduled race or thread is needed. It has the start and the voice channel, and also:

- The stage's number, name and format.
- **Course** in words, for the option the squad races (such as "Short: Volcano Circuit · 2 laps · 8.2 km"), with a link to the route's page.

Stages the squad isn't racing are skipped, and so are times on a draft sheet. A series race's own thread always shows that race's stage. If several squads share the channel, your own squad comes first.

Anywhere else, the person who ran it is told privately that there is no race there.

**Who can use it:** any team member.

### Debug Mode Only

| Command | Description |
|---------|-------------|
| `/diag` | Show diagnostic information (Discord ID, roles, etc.) |

### Admin Only

| Command | Description |
|---------|-------------|
| `/sync_members` | Sync all guild members to Django database |
| `/sync_roles` | Manually sync all guild roles to the database |
| `/update_zp_team` | Trigger ZwiftPower team roster update |
| `/update_zp_results` | Trigger ZwiftPower team results update |

## Background Tasks

The RoleSync cog runs automatic background tasks:

| Task | Trigger |
|------|---------|
| Sync all roles | On bot ready |
| Periodic sync | Every hour |
| Role created | When a role is created |
| Role deleted | When a role is deleted |
| Role updated | When a role is updated |
| Member update | When a member's roles change |

The MemberSync cog runs these:

| Task | Trigger |
|------|---------|
| Member push (`POST /api/dbot/sync_guild_members`) | Every 6 hours by default, and `/sync_members` |
| Leave report (`POST /api/dbot/member_left/{discord_id}`) | `on_raw_member_remove`: a member leaves, is kicked or is banned |

## API Integration

The bot communicates with Django via the Discord Bot API:

| Endpoint | Description |
|----------|-------------|
| `GET /api/dbot/my_profile` | Get requesting user's profile |
| `GET /api/dbot/teammate_profile/{zwid}` | Get teammate's profile |
| `GET /api/dbot/zwiftpower_profile/{zwid}` | Get ZwiftPower data |
| `POST /api/dbot/sync_guild_roles` | Sync all Discord roles |
| `POST /api/dbot/sync_guild_members` | Sync all guild members |
| `POST /api/dbot/member_left/{discord_id}` | Report that a member left the server (signs them out at once) |
| `POST /api/dbot/sync_user_roles/{discord_id}` | Sync a user's roles |
| `POST /api/dbot/availability` | Post a squad's next race in its channel |
| `POST /api/dbot/availability/confirm` | Record a press of "Mine is right" |
| `GET /api/dbot/lets_race` | Get the message about a thread's race or a series squad's next stage |

### Authentication

All API requests require:
- `X-API-Key` header - Must match `DBOT_AUTH_KEY`
- `X-Guild-Id` header - Must match `GUILD_ID`
- `X-Discord-User-Id` header - The requesting user's Discord ID, or the bot's own ID for calls no person triggered (periodic syncs, the member-leave report)

## Race Ready Role Assignment

When users run `/my_profile` or `/sync_my_roles`:

1. API returns `is_race_ready` status and `race_ready_role_id`
2. Bot checks if user should have the race ready role
3. Bot adds/removes the role as needed

Configure `RACE_READY_ROLE_ID` in Django admin (set to `0` to disable).

## Troubleshooting

### Commands not visible

1. Wait up to 1 hour for global registration, OR
2. Set `DISCORD_GUILD_ID` for instant registration to that guild

### Bot can't assign roles

1. Ensure bot has `Manage Roles` permission
2. The role to assign must be below the bot's highest role

### API returns 401/403

1. Check `API_KEY` matches `DBOT_AUTH_KEY` in Django
2. Check `DISCORD_GUILD_ID` matches `GUILD_ID` in Django
