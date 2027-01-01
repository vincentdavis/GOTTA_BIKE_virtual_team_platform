# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Django 6.1 application for The Coalition Zwift racing team. Integrates with ZwiftPower and Zwift Racing APIs to manage
team data and member information.

## Commands

```bash
# Package management (uses uv)
uv sync                          # Install dependencies
uv add <package>                 # Add production dependency
uv add --dev <package>           # Add dev dependency

# Django
uv run python manage.py runserver              # Dev server
uv run python manage.py check                  # Validate config
uv run python manage.py makemigrations         # Create migrations
uv run python manage.py migrate                # Apply migrations
uv run python manage.py createsuperuser        # Create admin user
uv run python manage.py ensuresuperuser        # Idempotent bootstrap: no-op if a superuser exists, otherwise creates one from SUPERUSER_USERNAME / SUPERUSER_PASSWORD / SUPERUSER_EMAIL env vars. Not run on deploy (commented out in entrypoint.sh) — run by hand

# Background Tasks (django.tasks API; DB backend + db_worker from django-tasks-db)
uv run python manage.py db_worker              # Run task worker

# Tailwind CSS
uv run python manage.py tailwind install       # Install npm deps
uv run python manage.py tailwind start         # Dev mode with watch
uv run python manage.py tailwind build         # Production build

# Testing & Linting
uv run pytest                                  # Run tests
uv run pytest <path>::<test>                   # Run single test
uv run ruff check .                            # Lint
uv run ruff check . --fix                      # Lint and fix
uv run ruff format .                           # Format code

# Production = entrypoint.sh (Dockerfile CMD): migrate, seed, db_worker &, scheduler &, then Granian.
# --host :: for Railway's IPv6 private network; workers x blocking-threads = the DB connection budget
uv run granian gotta_bike_platform.wsgi:application --interface wsgi --host :: --port "${PORT:-8000}" --workers "${WEB_WORKERS:-2}" --blocking-threads "${WEB_BLOCKING_THREADS:-2}"
```

## Git Remotes

Two remotes, and only one of them deploys.

- **`origin`** (`GOTTA_BIKE_virtual_team_platform`) — the working remote. Push here freely when asked.
- **`THE_COALITION`** (`THE_COALITION_TEAM_APP`) — **what Railway deploys from.** Vincent pushes to it **manually, always**. Never push to it, and never delete the remote. A push here runs migrations against the production database, so the timing is his to choose, not something to fold into a catch-up push.

The practical consequence: **pushing to `origin` deploys nothing.** Work can be committed, pushed and merged while production stays on whatever `THE_COALITION` last received — so "pushed" and "live" are different claims, and the remotes drift apart by design. Before saying a fix is in production, check `THE_COALITION/<branch>` rather than `origin/<branch>`, or confirm it in Logfire.

## Architecture

### Configuration

- `gotta_bike_platform/config.py` - pydantic-settings for environment variables (loaded from `.env`)
- `gotta_bike_platform/settings.py` - Django settings, imports config values from `config.py`
- Required env vars: `SECRET_KEY`, `DATABASE_URL` (defaults exist for local dev only — must be set in production)
- Optional env vars: `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET` (OAuth)
- Optional env vars: `LOGFIRE_TOKEN`, `LOGFIRE_ENVIRONMENT` (observability)
- Optional env vars: `SUPERUSER_USERNAME`, `SUPERUSER_PASSWORD`, `SUPERUSER_EMAIL` (read only by a hand-run `manage.py ensuresuperuser`)
- Runtime settings (via constance): API credentials and team settings (see Dynamic Settings below). **Note**: code that does `from constance import config` (e.g. `config.DISCORD_BOT_TOKEN`, `config.GUILD_ID`) reads from constance, *not* from `gotta_bike_platform/config.py` — the two `config` objects are unrelated.

### Static Files & Storage

- **Static files**: WhiteNoise (compressed, cached, served from memory). `collectstatic` writes to `staticfiles/`.
- **Media files**: S3-compatible storage when configured (Railway), otherwise local filesystem.
- S3 env vars (optional): `AWS_S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME`
- **Verification media: never render `media_file.url`** (template, admin, API). On S3 every `FieldFile.url` is a 15-min presigned URL that can be forwarded and not revoked. Link `team:verification_record_media`, which re-checks `can_view_verification_media` on every request (404 on deny, `Cache-Control: no-store`) before minting a short-lived URL; `RaceReadyRecordAdmin` excludes `media_file` for the same reason

### Apps (in `apps/`)

Read each app's `models.py` for full field lists. Bullets below capture purpose + cross-app interactions + non-obvious behavior only.

- **Account deletion** — `apps/accounts/services.py:delete_user_account(user, *, deleted_by)` is the single implementation, used by the rider's own `/user/profile/delete/` page and the admin Compliance tool. It purges verification media *before* the cascade (Django's Collector bulk-deletes and never calls `Model.delete()`, so nothing on the model can hook it), drops the account's zauth link (`disconnect_link`), drops the zauth link of any `MembershipApplication` (keyed by its UUID in the service), and deletes those `MembershipApplication` (keyed by `discord_id`, no FK) and `GuildMember` rows the cascade cannot reach. The "what is deleted / what we keep" copy is one partial, `accounts/partials/_deletion_effects.html`, shared by both screens. **Note the `GuildMember` row returns on the next guild sync if the person is still in the Discord server** — deleting the account does not remove them from Discord
- `accounts` - Custom User model (Discord/Zwift fields), django-allauth adapters, role-based permissions. Key entry points: `decorators.py` (`discord_permission_required`, `team_member_required`), `GuildMember` (Discord member tracking — see Guild Member Sync), `YouTubeVideo` (RSS-fetched videos for Team Feed). **`User.save()` clears `youtube_channel_id` and deletes that rider's `YouTubeVideo` rows whenever `youtube_channel` changes or is blanked** — the ID is scraped once by `sync_youtube_channel_ids` (which only looks at riders with a URL and no ID) and never re-checked, so a stale one feeds the old channel's videos to the profile, the Team Feed and `/api/dbot/recent_videos` forever. It lives on the model so the profile form, the admin and the shell are all covered; a save that does not write the URL (`update_fields` without it) is left alone, and an explicitly edited `youtube_channel_id` wins over the clear
- **Team kit lives in one place: `User.team_kit`**, a per-kit `{slug: KitStatus}` map with five statuses (`apps/team/kits.py`), written from the rider's profile form, the admin's "Team kit" section and the bulk CSV import at `/site/config/team_kit/` (`apps/team/kit_csv.py`). A legacy `User.has_jersey` boolean answered roughly the same question and was retired in `accounts/0023` — don't reintroduce a second field for it
- `team` - Core team management. Models: `RaceReadyRecord` (see Race Ready Verification), `TeamLink`, `RosterFilter` (**5-min expiration**), `MembershipApplication` (see Membership Registration), `DiscordRole` / `DiscordChannel` (synced from server, used as Select dropdown choices in Event/Squad forms). Services: `get_unified_team_roster()` merges ZP + ZR + User data; `get_user_verification_types(user)` returns required verification types per ZP category
- `zwift` - Zwift integration, entirely OAuth-based. `client.py` talks to the private zauth microservice (connect / disconnect / status / relink / racing profile), `verification.py` reconciles `zwid_verified` from it, `profile_fields.py` fills blank country/gender from the Zwift profile. **Verification is zauth-only**: there is no manual path, no staff grant and no reviewer queue (`manual_zwift_verify`, the "Pending ZWID Verifications" list and the registration's staff verify were all removed). A rider who cannot connect is told to ask a team admin in Discord. Do not reintroduce a typed-zwid or credential-based path — the old Sauce-mod flow sent Zwift passwords as URL query parameters to a third party, one caller being the *unauthenticated* registration form. The Django admin shows `zwid`, `zwid_verified`, `zwid_verification_method` and `zwid_verified_at` **read-only** on change and omits them on add. `User.VerificationMethod.ADMIN` stays for historical rows. **The zauth connection wins:** `verification.reconcile_all` (hourly) and every `/user/zauth/` visit re-grant `zwid_verified` to anyone the service reports connected, so un-verifying needs `apps.zwift.client.disconnect(str(user.pk))` first — the profile's "Remove" (`accounts.views.unverify_zwift`) does that through `client.disconnect_link`, and only on `removed`/`no_link` (or `unconfigured` for a non-zauth method) clears `zwid` and the provenance in one save, refreshes `is_race_ready` (required types are keyed on zwid → ZP category) and moves the Discord role; on a failed call it changes nothing and tells the rider to try later, as `/user/zauth/`'s Disconnect does. **Status reads happen while a page renders**, so `client.get_connection_status` defaults to a 3 s (1 s connect) timeout and remembers a failed read per id for 60 s; the consent-return paths (`/user/zauth/?status=…`, the registration page) and a just-moved link call `client.forget_status_failure` first so a fresh connection is never hidden. Tests driving the real function need `cache.clear()`. No staff action revokes a verification any more (see TODO.md). **Registration carry-over:** a registration connects under its own UUID (`reconcile_all` and `refresh_zwift_racing_metrics` skip non-numeric ids). Importing an approved registration (`/user/profile/import/<uuid>/`) no longer copies `zwift_id`/`zwift_verified`. The carry-over is offered (`can_carry_over_zwift`) only while the registration is `zwift_verified`, the service confirms it holds a link (`registration_zwift_link` — rows verified by the retired paths carry the flag with no link; a "no link" answer is cached an hour), the member is not zauth-verified, and the member's Discord *social account* has the registration's Discord ID (`User.discord_id` alone is admin-editable, so it is not proof). `apps.accounts.services.carry_over_zwift_link` then calls `client.relink_connection(from, to)` — `POST /api/zwift/oauth/relink` with the app key, `{from_user_id, to_user_id}`; 200 moved (or already the same account), 404 no link *or an older zauth without the endpoint*, 409 target linked to a different account, 400 ids equal, 401 bad key — which returns a `RelinkResult` and never raises. On `moved` the member's status is read back and applied through `verification.apply_status`, so they are verified with the service's zwid at once; on `conflict` the member's own link wins and the registration's is disconnected; on `error`/`not_found` the member's own status is still re-read (a lost 200 or a double submit may have moved it), and the import view words its message from the member's resulting state. The view decides the offer once and passes it in (`offered=`) so the POST does not re-ask the service. **Deleting a registration drops its link first** (`apps.team.services.release_application_zwift_links`): the single and bulk delete views, `MembershipApplicationAdmin.delete_model`/`delete_queryset`, and `delete_user_account`. It reads the service's connections list once and disconnects only the registrations on it, through `client.disconnect_link`, which — unlike `disconnect`, whose `False` means both "no link" and "call failed" — returns `removed`/`no_link`/`failed`/`unconfigured`. A failed call, or a service that cannot be asked, counts as `failed` (with the ids logged) for every registration showing a sign of a link, and `delete_user_account` then reports the erasure incomplete; its own-account link uses `disconnect_link` the same way. `application_unverify_zwift` disconnects too, or the next page load would re-grant, and clears the registration's fields only once the service confirms the link is gone — those fields are what marks the row for the next deletion.
- `zwiftpower` - ZwiftPower API integration. Models: `ZPTeamRiders`, `ZPEvent`, `ZPRiderResults`. Client in `zp_client.py` (session-based; logs in by posting the team account's constance `ZWIFT_USERNAME`/`ZWIFT_PASSWORD` to Zwift's SSO form — the one sanctioned credential login, unrelated to zauth)
- `zwiftracing` - Zwift Racing API integration. `ZRRider` stores per-discipline `seed_*` and `velo_*` rating fields. Client in `zr_client.py` returns `(status_code, json)` tuples; 429s return data with `retryAfter` instead of raising. **Names arrive HTML-encoded** (`&quot;`, `&#128062;`), as ZwiftPower's do: decode at ingestion (`tasks._clean_str`, the ladder's `normalize.clean_text`), never in a template
- `rider_data` - `RiderProfile`, a cache of zauth's merged rider profile (ProfileFull) keyed by zwid, refreshed daily by `sync_rider_profiles` for `services.zwids_to_refresh()` plus the riders linked to this app. A field earns a column only if something filters, sorts or gates on it (pinned by `test_the_promoted_columns_are_only_the_ones_something_queries`); the rest stays in `payload`. **`on_zwiftpower_team`** is zauth's report of whether the rider was on the latest successful roster fetch of the Constance `ZWIFTPOWER_TEAM_ID` team (None when it cannot say; a failed or empty fetch never clears it). It is zauth's answer, not the team's membership record: never feed it into `zwids_to_refresh()` (a cache cannot discover riders it does not hold), and a row the sync has stopped refreshing keeps its last answer. A sync that finds nobody on the team logs a warning, meaning zauth does not have our roster. **vELO 2 has a mixed category, which is what every page shows by default, and a women's one** (`velo2.category_women`, `_max30`, `_max90`) that zwiftracing sends for every rider. The roster card's icon row shows it beside the ZR (vELO 1 *mixed*) tier, marked "v2". **The name strip after a rider's name shows the ZR tier only** (Vincent's call: the rider popover's trigger on 23 pages, and the availability race picker); there vELO 2 is a line inside the popover (`zr_v2`; `test_every_popover_given_a_zr_category_is_given_the_velo2_one_too` fails on a new include without it). **The women's category is never a default display** (Vincent's call): only a woman's member profile, the signups table's optional columns, and the vELO 2 women's filters on the card roster, the roster table and the signups table. The member profile's Ratings card shows vELO and vELO 2 as two tables (`templates/accounts/partials/_rating_table.html`, rows from `RiderProfile.velo_table(gender)` / `velo2_table(gender)`): rating, mixed category and, for a woman, the women's category, each now and at the 30- and 90-day peaks; vELO 1's women's categories are zauth's `category.racing_women` and `ratings.category_women_max30/90`, read by `velo_women(gender)`. Whether it applies is decided in one place per scale: `RiderProfile.velo2_women(gender)` / `velo_women(gender)` via `is_woman(member's gender, profile's gender)` — the first non-blank answer wins, so a member's own word beats zauth's. **A rider's gender follows that one rule everywhere it is shown, filtered or checked** (Vincent's call, 2026-11-08): `rider_data.models.rider_gender` — the member's own account first, then zauth's `RiderProfile.gender` (zauth's order: Zwift's own `male` flag, then ZwiftPower — a women's category or a race result, since its team roster sends no gender — then zwiftracing), then our own ZwiftPower row (a women's category means female) and zwiftracing row where a page holds them. An account's "other" wins and counts as neither. `member_gender(user)` applies it to a member (the event pages' squad gender check, signup rows, signup notices, and which ZwiftPower category the profile's Zwift status card shows), reading zauth only when the account is blank. The card roster, the roster table (unknown is no longer counted as male), the Sheets export's Gender filter and column, and the event pages use it; the zwiftracing `gender` in the bot and user APIs is that source's own field. Still on the account alone: the same-gender verification reviewer and the women's-category verification requirements. Guarded by `apps/team/test_gender_rule.py`. Event pages get both through `zr_fields(profile, gender=user.gender)` (`zr_v2_category`, `zr_v2_women_category`); pages still on ZRRider through `velo2_categories_by_zwid()`, one light query that reads the two names out of each payload by JSON key rather than loading it. Not the ladder planner, whose riders come from zwiftracing's club data. Guarded by `apps/rider_data/tests.py`, `apps/accounts/test_rider_profile_card.py`, `apps/team/test_womens_velo2.py`, `apps/team/test_rosterv2_filters.py`
- `site_status` - The members' status page at `/status/` (`login_required` only, so it holds counts and times, never a name). See Status Page
- `analytics` - Server-side page-visit tracking enriched by a client-side JS snippet in `base.html`. Dashboard at `/analytics/` (`app_admin` only). Tracking endpoint: `POST /api/analytics/track/` (Django Ninja)
- `club_strava` - Strava club activity sync. See Strava Integration section
- `dbot_api` - Discord bot REST API using Django Ninja (see Discord Bot API section). The task registry it used to host has moved to `gotta_bike_platform/task_registry.py`.
- `data_connection` - Configurable Google Sheets exports via service account. Field selection across User/ZP/ZR, filters by gender/division/rating/phenotype. **Manual sync clears the sheet and rewrites all data**
- `events` - Event management with squads, signups, availability grids, scheduled races, and Discord thread integration. See Event Permission Gates below for the load-bearing behavior
- `magic_links` - Retired: nothing creates these any more. `/m/` only honours links sent before that, until they expire (5 min), so the app can be deleted. **Nothing may hand out a link that signs its holder in** — the bot sends ordinary addresses and the page's own login gates them
- `user_api` - Per-user API keys with bearer auth (Django Ninja). `UserApiKey`: 30-day default expiry, hashed at rest, scoped to one user. `purge_expired_api_keys` scheduled task hard-deletes keys expired > 90 days. A key stops working when its owner leaves the Discord server (see Authentication)
- `tickets` - **Internal only** (sidebar link intentionally disabled). Member-support / team-management ticket queue. Non-obvious: `Ticket.closed_at` is auto-managed by `save()` on status transitions to/from `closed`; `apps/tickets/services.py:create_member_left_ticket` fires when `date_left` is freshly stamped, by the guild-member sync or by the bot's leave report (`record_member_departure`, which skips it for a new row no account holds the id of); idempotent while a non-closed ticket exists for that `GuildMember`. A row with no names is titled by its Discord ID, and a linked account that has since moved to another Discord ID is named as such, with no cleanup checklist. Gated by `team_member_required`, then scoped by `apps/tickets/views.py:visible_tickets` — `ticket_admin` sees the whole queue, everyone else only tickets they submitted or are assigned. **System-generated tickets have `submitted_by=None`, so they belong to nobody and are admin-only.** Out-of-scope tickets 404 rather than 403, so ids are not confirmed
- `cms` - Dynamic CMS pages (`Page` model) with markdown body, draft/published workflow, sidebar/user-menu placement (`nav_location` = `main_nav` or `user_menu`), per-page `require_login` / `require_team_member`. `Page.editor_role_ids` lists Discord roles whose holders can edit that one page's title and content (`apps/cms/permissions.py`); they get `PageContentForm`, so a new page setting belongs in `PageForm` only. Context processor exposes `cms_nav_pages` + `cms_user_menu_pages`
- `zwift_data` - **Canonical, single source of truth** for Zwift worlds/routes/segments, synced from the [Zwift Speed Lab](https://zwiftspeedlab.coalitionracing.com) `/api/data/all.zip` bundle. Models `ZwiftWorld` / `ZwiftRoute` / `ZwiftSegment` + a `ZwiftDataset` version singleton. **The planners FK straight to `ZwiftRoute`** (`ttt_planner.TttPlan.route`, `ladder_planner.LadderMatchup.route`). `ZwiftRoute` also carries **curated** fields not in the dataset — the ZwiftRacing vELO2 Race weights (`velo_sprint/punch/climb/endurance/pursuit` as percent, + `velo_num_events`) plus `recommended_laps` / `supports_laps` — with `VELO_FACTOR_META` / `has_velo_factors` / `velo_factor_bars()` (same API the ladder `compute.py` uses). `services/sync.py:sync_dataset()` downloads the bundle, stores `routes.json` / `segments.json` / `route_profiles.json` in object storage (bucket) under `zwift_data/`. **Route sync upserts by `name_hash` (writing only `ZwiftRoute.SYNCED_FIELDS`) so curated vELO/laps survive a re-sync and row PKs stay stable for the FKs**; worlds/segments are delete-and-recreate. `catalog.py` serves the bulk geometry (per-route elevation/GPS profile, route↔segment crossings) from storage via a **synced_at-stamped in-process cache** (reloads only when a newer sync lands — safe across web workers). `services/velo.py` imports the ZwiftRacing routes JSON (`apps/zwiftracing/docs/ZwiftRacing Routes VELO WEIGHTS.json`) joining by `routeId == name_hash` — via `manage.py import_velo_weights` or the "Load vELO weights" button (`routes:load_velo`, `racing_admin`). Scheduled weekly (`SCHEDULER_SYNC_ZWIFT_DATA_HOURS`); manual seed via `manage.py sync_zwift_data`. Source of truth for the `/routes/` reference page — see Routes Page below
- `ttt_planner` - TTT planner + the shared `/routes/` reference page. Owns `TttPlan` / `PlanRider` / `PowerUp` (power-ups are locally curated). **`Route`/`Segment` were retired** (migration `ttt_planner/0022`) — routes/segments now come entirely from `apps.zwift_data`; the planner route pickers (`terrain.route_options()`, `ladder_planner.services.courses.route_options()`) read `ZwiftRoute` cycling routes. `worlds.py` + `data/*.json` remain only because historical migrations import them. **The target speed is a flat speed**: every power in `services/compute.py` (pull, draft, the limits Optimize works to) is computed on level road, and the route's climbing enters once, in `physics.estimate_time_seconds`; powers used to be computed at the route's average gradient as well, which counted hills twice (guarded by `apps/ttt_planner/test_flat_speed.py`). In the pull schedule, "Pull %FTP" is pull power ÷ FTP and "IF" is NP ÷ FTP. **Every rider with an FTP — riders who take no pulls too, so a plan never goes faster by leaving someone to be dropped — is held to two limits**: IF at or under Target IF, and W′ balance (differential model, `services/effort.py`, exact from one rotation) at or above the plan's `w_prime_reserve_pct`. **Sitting in rides the wheels the order gives** (`compute.wheel_seconds`): a rider sits at wheel k for the pull of the rider k−1 places ahead, and a no-pull rider comes through and swings straight off (0 s, but everyone moves up a wheel), so the pull order changes every rider's Avg W, NP, IF and W′; `effort.rotation_np` / `rotation_lowest_w_prime_bal` are exact for any run of steady stretches (`_rolling_fourth` integrates stretches under NP's 30 s window piece by piece). A lone puller's wheel never rotates: the rider behind sits on the 2nd wheel all race, which the old even share of every wheel missed (guarded by `test_time_at_wheel.py`). **Rider figures come from `rider_data.RiderProfile`, not the ZwiftPower/ZwiftRacing tables** (`services/roster.py`): weight/height columns, FTP = `zftp` (Zwift → ZwiftPower → Zwift Racing, as the team roster uses; the in-game `ftp` only when it is missing), CP/W′ = payload `power.cp`/`power.awc` (Zwift Racing's) via `power_extras`; search and add see only the team (`rider_data.services.zwids_to_refresh()`, the roster's set), since the cache keeps leavers and other teams' riders until purged. The climb compare reads `RiderProfile.power_curve_w` in one query. CP/W′ are snapshotted into `PlanRider.cp_w`/`w_prime_j` (migration `ttt_planner/0026` backfilled older riders from `ZRRider`); without them CP = FTP and W′ = 20 kJ, shown with a "~". **Page layout:** Parameters is a `<details>` closed by default (its form stays in the DOM, so Optimize's `hx-include` and the speed field's OOB update still work); **Optimize is a full-width `btn-accent` in the plan body just above Pull Stats** (`btn-primary` fails contrast in dark) with the goal sentence and a link that opens Parameters. Its result shows under it when `_render_plan_body(optimized=True)`, and is announced from `#ttt-optimize-announcer` outside the body (OOB `innerHTML`, so the live region keeps its role); focus returns to the new button after the swap. **A plan's goal is two stored choices, carried out by one Optimize button** (`compute.optimize_plan`): `TttPlan.speed_goal` (`fastest` — the fastest speed the limits allow — or `hold`, the typed speed; typing a new speed switches to `hold`, client and server) and `TttPlan.pull_rule` (`even` — keep the highest IF lowest; `reserve` — keep the lowest W′ highest; `keep` — leave pulls and order alone). `fastest`+`keep` is the old Calculate speed, `fastest`+`even` the old Auto-balance; `hold`+`keep` has nothing to do, so the button is disabled. The fastest speed is bisected with a cheap any-rotation-fits check; at the chosen speed every rotation on the plan's grid (`min_pull_s`/`max_pull_s`/`pull_step_s`) is tried, each filled by bisecting a ceiling on the rule's score and handing out steps greedily, and rotations compare worst-rider-first. That fill and the speed bisection give every rider an even share of every wheel (quick, riders independent); the best `_SETTLED_ROTATIONS` are then `_settle`d onto the wheels their order (`_line`: longest pull first, then sitters, then no-FTP riders) gives each rider and judged exactly, best pass kept. If none keeps the strict rule at the bisected `fastest` speed, the closest pulls are taken and `_max_speed` lowers the speed to fit them — always for the riders in the line's order, which now matters. Pulls are judged for a long race (route-independent); `fastest` then sets the speed by `sustainable_speed` for the chosen pulls, so re-optimizing with `keep` changes nothing. When a held speed is too fast for the rule's other limit, that limit is dropped and the result says `relaxed`. `PlanStatus` (on every `PlanResult`) is the line above the pull schedule: fits or who is over, the fastest speed the current pulls allow, and who would cross which limit 0.1 kph above it (guarded by `apps/ttt_planner/test_optimize.py` and `test_w_prime.py`). **Every TTT rider is on Zwift's TT bike**: `physics.estimate_cda` is the body (the `TTT_CDA_COEF` formula, which matches Zwift's own body formula to ~1%) plus `PhysicsParams.bike_cda_m2`, read from Constance `TTT_BIKE_CDA_M2` (default -0.050 m²: TT frame -0.030, deep front -0.010, disc -0.010, from the Speed Lab's equipment data). Zwift has no riding position, so equipment is the whole TT gain (about 15% of the power at TTT speeds). `params_from_constance(bike_cda_key=None)` leaves the bike out, as the two climb compares (`STD_CDA_COEF`, upright road riders) do; guarded by `test_tt_bike.py` against the Speed Lab's TT powers. **The finish time rides the route's real profile** (`services/course.py`): with a Speed Lab profile (`zwift_data.catalog.route_profile`), the typical rider's (team-average body) power for the flat speed is held over every ~50 m stretch, slope measured over `course.GRADE_WINDOW_M`, lead-in included, so `course_km`/`course_avg_kph` include the lead-in; without a profile, `physics.estimate_time_seconds` (average gradient, no lead-in) stands in. `physics.speed_on_grade` solves the power cubic directly (~35x faster than the bisection) because the speed search times the course at every step; get the course once per call with `compute.course_for` and pass it down (`_race_seconds`/`_fastest` look it up when left out). `PlanResult.course_chart` feeds the "On the course" card (`static/ttt_planner/course_plot.js` + `.css`: hover, touch drag, keyboard slider; theme tokens only; the readout rows, names included, are server-rendered, so names never pass through the script). `effort.lowest_w_prime_bal` is closed-form for any pull count: its old per-pull loop hung the speed search near 0 kph (billions of pulls), which the fit line made reachable on every render. Planner tests stub the catalog through the autouse `route_profiles` fixture (`apps/ttt_planner/conftest.py`); guarded by `test_course.py`. **Two tables:** the **Pull schedule** (rider-facing, above: pull length, pull W/kg and W, and `RiderResult.wheel_powers` / `wheel_seconds`, the sitting-in watts at each wheel 2..N with that wheel's own draft saving and the seconds there per rotation; the Discord text and image carry the watts only) with "Copy for Discord" (the server lays the text out as one code block, `services/schedule.py` via the `discord_schedule` filter; backticks in names become apostrophes) and "Copy image" (the off-screen capture sheet); and **Pull Stats** (the planning table, with the fit line). **`/ttt/help/` (`ttt_planner/help.html`) explains the model to riders**: its numbers are read live, its prose is not, so update it whenever `compute.py` or `course.py` changes
- `ladder_planner` - Club ladder matchup scouting. Our riders are snapshotted from `ZRRider`, opponents from the `CachedRider` cache (club refreshes and live fetches), each frozen as `LadderRider.zr_data` (`services/normalize.py`). **The projected score ranks on route-weighted vELO 2** (`compute.projected_score`, Vincent's call): each rider's Race factors times the matchup route's imported `ZwiftRoute` weights, over the weights' total — zwiftracing's own event rating. Without route weights, or for a rider missing a weighted factor (shown "~"), the vELO 2 race rating stands in; a rider with neither is named as not ranked. **zwiftracing removed terrain handicaps from its API on 2026-10-29** (between the 00:01 and 05:42 UTC club sweeps), so `ZRRider.handicap_*` and snapshot `handicaps` are empty for anything fetched since: rank or display nothing on them. The course profile is a description only. Guarded by `apps/ladder_planner/tests.py`
- **Planner editing** (`gotta_bike_platform/planner_access.py`, one rule for ladder matchups and TTT plans). `can_manage` — creator, superuser, or the `edit_squad` roster (MEMBER, captain, vice-captain) — may delete a document, pick its edit squad, and edit it unasked. **Any other team member may change its contents too**: the page opens read-only with an "Edit anyway" `<dialog>` (`templates/shared/_planner_edit_access.html`) that reloads it with `?edit=1`. That is a speed bump, not a lock — the content views take any team member's change — so the only server-side refusals are delete and an `edit_squad` POST (refused before anything saves). Every content change goes through each app's `_changing()`, which stamps `updated_by` (SET_NULL) and moves `updated_at`; the page shows "last edited by". The lazy panels (ladder climb, TTT zwiftgopher) carry `?edit=1` in their `hx-get`, or their controls would not follow the page's mode. Guarded by `gotta_bike_platform/test_planner_access.py`, which runs every case against both planners

#### Event Permission Gates (`apps/events/views.py`)

Read these helpers before touching event/squad views — most non-trivial behavior in the events app routes through them.

- `_can_manage_event_squads(user, event)` — gates squad create/delete, set captain/vice-captain, "remove from all squads" and the channel-access audit. Event admins, superusers, and holders of the event's `head_captain_role_id` **or any of its `coordinator_role_ids`** (`_is_event_coordinator`). Squad **edit** is gated by `_can_manage_squad_availability`, so a squad's own captains can edit it
- `_can_manage_squad_availability(user, squad)` — gates squad edit, availability grids, scheduled races, and Discord thread actions. Adds squad captain/vice-captain and squad `discord_captain_role` holders to the set above
- **Channel access audit** — `/events/<id>/squads/<sid>/channel-access/` (gated `_can_manage_event_squads`, read-only, HTMX partial from the Manage Squads panel). Reads the channel's `permission_overwrites` and the guild's roles **live** from Discord, computes VIEW_CHANNEL per guild member using `apps/events/channel_access.py`, and diffs against the squad roster. Answers "who can actually see this channel", which is **not** the same question as "who holds the squad role" — any other role or a member-specific overwrite grants it too. Member→roles comes from the `GuildMember` cache, so that half is only as fresh as the last guild-member sync. Category permissions are deliberately not fetched: Discord implements category inheritance by copying overwrites onto the child channel
- **Squad Discord access check** (`apps/events/squad_access.py`): the "Discord access" box on each Manage Squads card. From cached `User.discord_roles` only (no Discord calls): roster riders missing the squad or region role, captains/vice captains missing the captain role, holders of the squad role on no squad using it, holders of a captain role **only this squad uses** who don't lead it (it lets them manage the squad), a captain role with another job (one "clash" row, not a list of holders), riders who left the server (`signup_status.departed_user_ids`; counted apart, never granted), and the public-channel check. `annotate()` must get **every** squad of the event; squads of other events not yet over that share a role are added via `squad_roles.earners`. **Grant missing roles** (`events:squad_grant_roles`, gated `_can_manage_squad_availability`) only adds, via `_assign_discord_role`; extra holders are named, never removed. Guarded by `apps/events/test_squad_access.py`
- **Captain role banner** (`apps/events/captain_roles.py`, `templates/events/_captain_role_review.html`): anyone captaining or vice-captaining **any** squad of the event may hold any *shared* captain role, whichever one their own squad uses (`may_hold`; Vincent's call, 2026-12-28). `may_hold` only decides who is an extra holder; what is *missing* still comes from `squad_roles.earners`, or every captain would be missing the other regions' roles. People holding a captain role while captaining nothing are asked about once, above the squads on Manage Squads (`review`), for whoever passes `_can_manage_event_roles`: **Remove role** or **Keep** (`KeptCaptainRole`, per event + person + role). `events:captain_role_review` recomputes the list and never trusts a role id from the request. A captain role with another job (`other_uses`: squad, region, event or timezone role; the event's coordinator or head captain role) is never offered for removal, so its holders are not listed; the banner reports the role itself as a clash, and says when holding it opens squads (a coordinator or head captain role opens **every** squad of the event). The Discord Roles page uses the same rule. Guarded by `apps/events/test_captain_roles.py`
- **Shared squad roles** (`apps/events/squad_roles.py`): a role can be shared (one captain role for every squad's captains; or next season's event set up on this season's roles), so "who should hold it" asks every squad using it, in events whose `end_date` is today or later (ended rosters would keep a reused role on everyone): squad role = riders and leaders, captain role = captains and vice captains, region role = riders. Every removal on leaving a squad or captaincy goes through `views._unassign_role_unless_earned` (call it **after** the membership/captaincy is gone; `squad_assign_view` drops captaincies first for that reason). The Discord Roles page measures its drift lists and per-rider cells the same way, shows one column per distinct captain role, and measures the captain column by captaincy, not membership. Holding a squad's captain role lets you manage it (`_can_manage_squad_availability`, `_can_view_squad_manage`, the series board's `_leads_squad`) **only while no other squad of the event uses that role** (Vincent's call, 2026-12-14: "own squads only"); named captains/VCs are unaffected. Manual role toggles act as pressed. Guarded by `apps/events/test_squad_roles.py`
- `_can_view_v_report(user, event)` — gates the Eligibility page (`/events/<id>/squads/eligibility/`) **and**, via `can_view_signup_table`, the signup table on the event page. Event admins, superusers, head-captain-role holders, **coordinator-role holders**, and captains/vice-captains of any squad in the event. Coordinators are in because they can already export the full signup CSV, which carries strictly more than either surface — so the two are no longer allowed to disagree. It is the `_can_manage_squad_availability` set minus squad `discord_captain_role` holders, but event-scoped (a captain of any squad sees the whole event)
- **A role that carries power can never be handed to a squad's members.** `SquadForm` refuses the event's `head_captain_role_id` on all four role fields, and refuses its `coordinator_role_ids` and `captain_role_ids` on the two member-facing ones (`team_discord_role`, `region_role`) — those are auto-assigned to riders as they join, so a squad captain, who may edit their own squad, could otherwise point its role at a coordinator role, add themselves and come out an event coordinator. The designation fields (`discord_captain_role`, `regional_coordinator_role`) still take their own roles. The clean methods are the gate (`_refuse_privileged_role`); pruning the pickers is only convenience. Guarded by `apps/events/test_squad_role_guards.py`
- `Squad.discord_captain_role` must be one of the event's `captain_role_ids` (Role Setup page) — same shape as the region and coordinator roles. Migration `events/0069` seeds it from squads' existing captain roles but **only those matching the event's prefixes** — `0068` seeded region roles unfiltered and made Role Setup un-saveable, because `clean()` rejects an off-prefix id while the checkbox list hides anything off-prefix, leaving no way to untick it
- `Squad.region_role` must be one of the event's `region_role_ids` (Role Setup page) — same shape as the coordinator role: server-side re-validated in `clean_region_role`, stale ids dropped from `initial`, picker disabled when the event has none. Migration `events/0068` seeds each event's list from the region roles its squads already used, so tightening the rule did not orphan existing data
- `Squad.regional_coordinator_role` must be one of the event's `coordinator_role_ids` (Role Setup page) — server-side re-validated in `clean_regional_coordinator_role`, and a since-removed id is dropped from `initial` rather than offered back, or the whole squad form would be un-saveable
- Squad Discord roles **must** start with one of the event's `prefixes` (server-side re-validated against `DiscordRole` even if the client tampers with the choices list). The squad-role dropdown is disabled when the event has no prefixes set
- `coordinator_role_ids` ("Regional/Group Coordinators"), `region_role_ids` ("Region Roles") and `captain_role_ids` ("Captain Roles") — multi-selects on Role Setup, all restricted to roles starting with `EVENT_ROLE_PREFIXES` and all validated through `EventRoleSetupForm._clean_prefixed_role_ids`. The template renders the three checkbox lists from one slug-keyed JS helper
- `Squad.region_role` — optional prefix-filtered Discord role auto-**added** when a rider is assigned to the squad and auto-**removed** when they leave, wired into the same `squad_assign_view` add/remove branches and self-join invite flow that manage `team_discord_role` (helpers `_assign_region_role` / `_unassign_region_role_if_unused`). The remove is guarded: `_unassign_region_role_if_unused` keeps the role while the rider is still a `MEMBER` of any **other** squad (across **all** events) whose `region_role` is the same ID — so a region role shared by several squads survives leaving one of them. Like `team_discord_role`, withdraw/signup-delete do **not** strip it (parity, not a bug)
- Role Setup (`/events/<id>/role-setup/`) and Discord Roles (`/events/<id>/discord-roles/`) share `_can_manage_event_roles`: `assign_roles`, event head captain, **or a coordinator role** can edit (so a coordinator can change `head_captain_role_id` / `coordinator_role_ids`); `event_admin` alone gets Role Setup read-only
- "Save & Create Thread" (`_create_slot_thread`) requires `status=confirmed`, riders selected, `squad.discord_channel_id` and no existing thread; the URL lands on `slot.thread_link`. "Save & Post Update" only needs an existing `thread_link` (any status or riders). Both go through `apps/accounts/discord_service.py`. Riders, subs, captain, vice-captain and DSs are in `allowed_user_ids`, so they get pinged even when not racing
- **Signup message** (`apps/events/signup_message.py` the fields and the text, `signup_message_views.py` the page at `/events/<id>/signup-message/`): what is posted to `Event.signup_notification_channel_id` (`0` disables it) when a rider signs up. **The fields on offer are `signup_export.export_groups`' columns**, so message, CSV and signup table agree and a new download column is offered here too; email is never offered. `Event.signup_message_fields` is the chosen keys, `null` = `DEFAULT_KEYS`; `all_questions` also covers questions added later. The rider's name always links to their profile. Vincent's calls (2026-12-29): event admins **and the event's head captain** may change it (`_can_manage_signup_message`; the channel itself stays on Edit Event), a rider changing an answer **the message shows** posts again headed "Updated" (`enqueue_signup_update`, changed lines marked), an unticked yes/no question reads "No", and a rider added through Add Members gets their DM but no channel post. Rider-typed text is escaped and trimmed and the post allows no mentions. The preview and "Send a test" are about a made-up rider (`example_entry`), which must have a value for every field on offer (pinned by a test). Joining by squad invite link posts nothing
- **Signup requirements** (`apps/events/signup_requirements.py`): `Event.require_complete_profile_signup` (default **on** — `User.is_profile_complete`, which includes Zwift verification) and `Event.require_race_verified_signup` (default off — the cached `is_race_ready`), and `Event.require_zauth_signup` (default off — `User.is_zauth_verified`, Zwift OAuth only regardless of `ZAUTH_VERIFICATION_REQUIRED`; checked first). Its fix is a POST to `zwift:zauth_connect` carrying `next` (the event page with `?signup=1`, or the invite URL): `zauth_connect` threads a same-site `next` onto the return URL and `zauth_view` redirects there after syncing, so the rider lands back on the signup dialog. `signup_blockers(event, user)` is the one rule, and **every way onto an event asks it**: `event_signup_view`; `squad_invite_view` (joining signs the rider up, and would otherwise also re-activate a withdrawn signup); the status dialog bringing a withdrawn rider back (`signup_status_views._save`); and `add_members_view`, because a captain adding a rider must not bypass it — ineligible riders are skipped and named, and the member search marks them "can't add". A rider already REGISTERED is neither removed nor re-checked (edit still works; an invite only adds a squad place). No superuser exception. The Django admin is deliberately unrestricted. Tests that sign a rider up and are not about these use the `complete_profile` fixture
- **Signup statuses** (`apps/events/signup_status.py` the rules, `signup_status_views.py` the pages). Each event keeps its own list of `SignupStatus` rows, **empty to start** (Vincent's call), filled on its Signup Statuses page (`/events/<id>/signup-statuses/`, linked from Edit Event, gated like Signup Questions) or copied from another event's (`copy_statuses`, skipping names already there in any case). A status is *waiting for a squad* — still offered when placing riders, after those who need one, and cleared by `clear_waiting` wherever a rider becomes a squad member (the assign view, invite links, captains added from the squad form) — or *set aside*, not offered. One in use is retired, never deleted. **Withdrawn stays `EventSignup.status`** (`signup_status.withdraw` frees every squad place and takes the rider out of every lineup, picked or substitute, of the event's races that have not started — `leave_upcoming_races`, which a rider deleting their own signup goes through too; races already started keep them; it is what the edit page's Withdraw uses too); **left the team is never stored**: `departed_user_ids` reads `GuildMember.date_left` for the rider's Discord id, with no staff exemption. `bucket()` ranks withdrawn > left > set aside > in a squad > waiting > needs a squad, and every count and filter reads it. Staff set a status and a note in one dialog (`/events/<id>/signups/<sid>/status/`, fetched with `HX-Target: status-dialog-body`, a page of its own without JS; gated `_can_manage_event_squads`; a refused fetch is a 403, never a redirect). The note is seen only by those people — the same ones who see riders' own notes — and never reaches Logfire; a rider sees a status only through its `rider_message`. `squad_assign_view` refuses withdrawn and departed riders, as does the squad form's "Also add new captains to the squad" (`_squad_place_refusals`, one rule for both: the leader is kept and the form warns), and the pickers (`_placeable_signups`) leave out withdrawn, departed and set-aside ones. A withdrawn rider can sign up again: `event_signup_view` brings the row back. Guarded by `apps/events/test_signup_statuses.py`
- **Published sheets are editable; their *shape* is not, once anyone has answered.** `SHAPE_FIELDS` in `apps/events/views.py` (dates, times, `slot_duration`, `grid_timezone`, `single_slot`, `blocked_cells`) is refused by `_changed_shape_fields` when `grid.active_responses().exists()` — only answers from current squad `MEMBER`s count, for the lock and for counts/heatmap/slot picker. Anything counting responders must use `active_responses()`, not `grid.responses` (and keep its two membership conditions in one `filter()`). A response stores UTC `{date, time}` cells with **no FK to a cell**, and the rider's next submit is a wholesale replace — so a shape change orphans answers and the next submit deletes them. Closed sheets are not editable at all. The builder disables the controls, but it posts JSON, so the server check is the real one.
- **Availability templates** (`AvailabilityGridTemplate`) belong to a squad; `shared` offers one to the other squads **of the same event only**, never across events (Vincent's call). The squad availability page's list and `availability_template_apply_view` both filter on `squad__event`, so the rule reached every existing template with no data change. Guarded by `apps/events/test_shared_templates.py`. **A template keeps its blocked times by weekday and local time** (`blocked_slots`, `{"weekday": 0-6 Monday = 0, "time": "HH:MM"}` in `grid_timezone`), sent by the builder's Save as Template; `availability_schedules.template_blocked_cells` places them on every sheet `grid_from_template` makes (a hand-applied template and the weekly schedule alike) by walking the new sheet's own cells, so a block only lands on a real cell and one with no cell is dropped. Templates saved before 2026-11-26 have none until re-saved. Guarded by `apps/events/test_template_blocked_slots.py`. **A template carries every builder setting, Race Verified only (`require_race_verified_availability`) included**: a setting the template lacks, Save as Template doesn't send, or `grid_from_template` doesn't copy is silently dropped from every sheet the weekly schedule posts (the blocked times and Race Verified were both found that way). The only sheet fields a template lacks are per-sheet: dates, status, title, `expires`, reminders, `blocked_cells` (kept as `blocked_slots`). Guarded by `apps/events/test_template_race_verified.py`
- **Race series availability** (`apps/events/series.py`, `series_views.py`): `Event.availability_type` = series replaces weekly grids with stages (kept apart from `config_option`: a TTT league can be a series too). The event admin lists `SeriesStage`s on `/events/<id>/stages/` (name, format, course, window, fewest/most riders); a stage riders have answered cannot be removed. **Where a stage is raced is its `StageCourse` rows** (route, laps, or a finish `distance_km` instead of laps): usually one, unnamed, edited on the stage's row; or several **named course options** ("Long", "Short"), set on `/events/<id>/stages/<sid>/courses/` (unique names, case aside; at least one course; the first is the default), and each squad's captain picks theirs on the stage times page (`SheetStage.course`, SET_NULL). `series.squad_courses` is the one rule for which option a squad races: its pick, else the option named like its last real pick on an earlier stage (a fallback is never carried on), else the first; copying another squad's times never copies its picks. The rider's sheet and the lineup dialog's defaults (`_race_defaults`: laps, or the finish km) follow it; the series board does not — it stays about stages, naming a stage's options in its header but never a squad's pick (Vincent's call). Migration `events/0078` made each stage's old route and laps its first course and `0079` dropped those columns (guarded by `apps/events/test_stage_courses.py`). Each squad has **one** series sheet, an `AvailabilityGrid` of `kind=series`, so draft/publish/notify/re-post/close, the pending badge and My Events work unchanged. It holds a `SheetStage` per stage (UTC `starts_at`, `racing`, reason riders see), set on `/events/<id>/squads/<sid>/availability/stages/`; the grid's builder, copy and templates refuse series sheets. **That page never guesses UTC** (`_start_timezone`: the sheet's zone, the squad's if it is a real one, the captain's, else they must choose): `Squad.squad_timezone` is mostly a region label ("New York", "EMEA"), and captains who missed the UTC it fell back to saved every stage hours out. One start time (and a race day, when a window is longer than a day) sets every stage in the page's script, never by a reload, which used to put the timezone back; a stage given its own time keeps it, and one already raced (`_already_raced`) is left alone. Under each time is the same moment on the captain's own clock ("5:30pm mtn", `tz_utils.own_time`), said again after a save and on Manage Availability (`series.sheet_when`). Dates outside a stage's window (last round's, usually) get a "Use the window dates" button. Copying another squad's times sits under More options and brings its timezone too. Guarded by `apps/events/test_stage_times_page.py`. Riders answer **Available / Maybe / No** per stage (Vincent's call) into `AvailabilityResponse.stage_answers` `{stage pk: {answer, note, for}}`. `for` is the start time the answer was given for, so moving a stage makes only that stage's answers stale: those riders are asked again (the captain can mention exactly them in Discord), instead of the weekly sheet's shape lock. The rider's sheet is a radio list per stage, and **a submit must answer every open stage** (Vincent's call, 2026-11-11; Maybe is for "not sure"): `SeriesAnswerForm` requires each, so a blank, a stale answer included, saves nothing and marks the stage; the page's script marks them before posting and goes to the first. A bar with the count and Submit sticks to the bottom of the screen at every width, above the phone's tab bar; at the two largest text sizes it stays at the end of the form. `sync_sheet_span` keeps the grid's span equal to its first and last open stage, which is all the participation report, the badge and My Events read. A stage's lineup is an ordinary scheduled race at its UTC slot (the results page reuses `_slot_modal.html`, shared with the weekly heatmap), and moving a stage moves its race. **For a series stage that dialog shows every rider's answer** (Vincent's call, 2026-11-11): the results page sends `utc_cell_answers_json` (each member's state, with their note, or what they `said` before the stage moved; captains only, as notes are) and `answer_legend_json` (the results grid's `CELL` words and badges), and both lists then hold the whole squad sorted Available, Maybe, Old time, No answer, No, with a count line above; "Select all available" picks only Available, and "Everyone else on this squad" is not used. Weekly sheets send neither and keep the available pool plus that disclosure. Only current members count; riders' notes are for captains only; a stage that has started is no longer asked, so nothing counts it as owed: not the badge or My Events, the results page's "answered every upcoming stage", re-confirm count and "No answer yet", nor the board's Re-confirm and Short. Switching to a series is always allowed, since each sheet keeps its `kind` and published weekly sheets keep working; switching back to weekly is refused once a squad has published stage times, because a series sheet's times can't be edited on a weekly event (`EventForm.clean_availability_type`). A refused event save says "Not saved" at the top of the form, and Logfire gets the refused field names. Coordinators get `/events/<id>/series/` (`_can_view_v_report`), linked from the event page (its own tab and the Actions menu), Manage Squads' Actions menu (Reports; greyed out for a squad's Discord-captain-role holder, who can open that page but not the board) and the Participation page's header. The board filters by squad gender (`?gender=male|female|coed`, offering only those the event's squads use, with counts; one no squad has shows them all): its rows, each stage's racing count and Needs attention follow it. A choice swaps the board in place, in the tab (`BOARD_PANEL_ID`) and on the page (`BOARD_PAGE_ID`, which sets `HX-Replace-Url`) rather than reloading, which sent a keyboard user to the top at every arrow key; each radio keeps its id so focus returns to it, and the result is read from `#series-board-announcer`, outside the swapped region. Guarded by `apps/events/test_race_series.py`, `test_stage_courses.py`, `test_series_board_links.py` and `test_series_board_gender.py`
- **`/availability` post** (`apps/events/availability_post.py`; the version with a confirm button and a link was Vincent's pick, 2026-12-24): the bot command posts a series squad's **next race** in the squad's own channel, with who answered what. **The site posts and edits the message**, and words every reply; the bot only passes on the command and the button (`POST /api/dbot/availability`, `/availability/confirm`), so `DISCORD_BOT_TOKEN` must be the bot's own token (`get_bot_user_id` is compared with the caller's id, else refused). "Mine is right" stamps `AvailabilityResponse.checked_at` with a queryset update (no answer changes, `updated_at` stays) and only when the answer is for the race's present time; "Change mine" links to the answer page, so the every-open-stage rule holds (its address is `_public_site_url` in `apps/dbot_api/api.py`: the bot calls over Railway's private network, so `request.build_absolute_uri` gives a link nobody can open; every link an endpoint there returns goes through `_public_url`, guarded by `apps/dbot_api/test_public_links.py`). A tick means `checked_at` is at or after the post. One `AvailabilityPost` per sheet: a newer post takes the row and strips the old message's buttons. **Anything that changes what the post shows must call `queue_refresh(grid)`** (answers, stage times, lineup, sheet status do; a squad's riders changing does not, and shows at the next refresh). Riders in the squad and those who pass `_can_manage_squad_availability` may post; only the latter ping the role, claiming `last_notified_at` as Re-Post does. Weekly sheets are refused so far. Guarded by `apps/events/test_availability_post.py`
- **Squads together** (`/events/<id>/series/squads/?squad=<pk>&squad=<pk>`, `series_views.series_squads_view`; mockups approved by Vincent 2026-11-12, option A): several squads' series answers on one page, a card each, opened from the series board, where each squad row has a tick box (only squads whose sheet is published or closed; the others say why not) and a sticky "Open together" bar. The boxes belong to `#series-squad-pick` by their `form` attribute, since the board's own choices are another form; those choices carry the ticks through their swap (`hx-include`), and ticked squads the gender filter hides go as hidden inputs. The bar's script runs in a `setTimeout`: htmx inserts a swapped-in board before removing the old one, so running at once counted both copies' boxes. "Select my squads" ticks the squads the viewer captains, vice-captains, or holds the captain or regional coordinator role of (`_leads_squad`). The page is gated like the board (`_can_view_v_report`) and shows at most `MAX_SQUADS_TOGETHER` (12); everything it shows is in its address, so a saved lineup's reload brings it back as it was, and folding a card is kept per tab in sessionStorage. Each card is the squad's results grid from **`squad_results`, the one builder the squad's results page also uses**, rendered by the shared partials `events/_series_answer_summary.html` and `_series_squad_answers.html`; its lineup buttons, "Edit stage times" and riders' notes only for those who manage that squad (`_can_manage_squad_availability`), so a captain sees another squad read-only ("View only"). A card's button loads that squad's lineup dialog into `#lineup-dialog-host` (`series_lineup_dialog_view`, `?slot=<UTC date>|<HH:MM>` sent with `hx-vals`, `_series_lineup_dialog.html`, which names the squad and stage under the heading as `lineup_context`) and opens it on the stage; refusals are a 204 with a toast. **`_slot_modal.html`'s script is one function scope** that exports `window.openSlotModal` / `toggleAllRiders` and adds its body listeners once (`window.__slotModalWired`), so it can be loaded again for another squad; a second top-level `const` would not run. The button is never disabled while the dialog loads, or focus has nowhere to return to when it closes. Guarded by `apps/events/test_series_squads_together.py`
- **Rider sort on a series sheet's results page** (`series_results` passes `sortable`; not the Squads together cards): a "Sort riders" menu over the grid, sorted in the browser, with the chosen figure shown beside each name and an "Available first" button per open stage (the figure stays the tie-break). Options and values come from `rider_sort.sort_data`, which reuses `signup_export`'s columns and `ExportRow` reader, so figures are named and read as on the signups table and in the CSV. **A sort gives away a ranking, so hidden figures never reach the page**: a plain member gets only `rider_sort.PUBLIC_KEYS` (what the rider popover already shows); power, the other ratings and race counts only for `is_event_admin or _can_view_v_report`, the signups table's full-column rule. Guarded by `apps/events/test_series_rider_sort.py`
- All grid/response/slot times stored in UTC, converted at render. `EventSignup.signup_timezone` is saved whenever the event has `timezone_options` (`timezone_required` only makes a pick mandatory); `signup_squad_gender` only when `squad_gender_required` is on
- **A grid's UTC span is worked out from its first local day** (`tz_utils.convert_local_to_utc`, used by the builder's save and preview and by `availability_schedules.template_span_utc` for scheduled sheets): UTC start = the first day's local start, UTC end = that plus the local span in minutes, UTC end date = UTC start date + the local day count. A grid stores one UTC start/end for every day, so a range that crosses a daylight-saving change keeps its number of slots per day, and its days after the change show an hour off locally. Taking the end from the last day instead lost a slot a day in a spring week and added one in an autumn week. `convert_utc_to_local_config` (the builder's re-edit) is its exact inverse. Guarded by `apps/events/test_availability_dst.py`
- **A race is over `series.RACE_OVER_AFTER` (3 hours) after it starts** (`series.race_is_over`; a scheduled race stores only its start). On My Events a finished stage reads **"Raced"** for a rider in its lineup (confirmed or still a draft), "Substitute" for a sub, and **"DNR"** (did not race) for everyone else, whatever they answered (`series.rider_stage_status`, Vincent's call 2026-11-26); a confirmed race's card reads "Raced" once over, a pending one stays "Pending" (`views._race_status_badge`, used by My Events and `_build_scheduled_race_slots`). Worked out on every page load, no task. The app has no race results, so "Raced" means picked for a race that has finished. Guarded by `apps/events/test_race_series.py`
- **The results heatmap lays each time slot out in rider lanes** (`_results_row_in_lanes`, `apps/events/views.py`): one line per rider free at that time on any day shown, repeated in the same order in every open cell and blank where the rider is not free, so a rider reads straight across the row. A lane is one fixed-height line — nothing in it may wrap, or every lane below it moves out of step (an over-long name is cut short instead) — and a scheduled race's badge reserves a line in every open cell of its row. Guarded by `apps/events/test_availability_rider_lanes.py`. A rider picked for a race (not a substitute) gets 🏁 before their name in every slot of that day — the race's day in the **display** timezone, i.e. the column its badge sits in, not its UTC date — so each cell holds its own copy of the rider entries (`racing` is per day). Guarded by `apps/events/test_availability_racing_flag.py`
- **Zwift Racing figures on the event pages come from `rider_data.RiderProfile`** (`apps/events/rider_stats.py`), not ZRRider: `zr_fields(profile)` fills the `zr_*` keys every events template reads (signups, squad members, availability results, race slots; ratings are whole numbers, peak categories come from zauth's `ratings.category_max30/90`). The signups table's Columns menu adds 53 columns (`STAT_GROUPS`: vELO 2 race rating and its 30/90-day peaks, each with its open category and a woman's women's category, and six factors, seed, phenotype scores, terrain handicaps, compound score/CP/W′/power curve in W/kg and W, race counts). They travel as JSON (`#signup-stat-values`, keyed by signup pk) that an inline script after the table turns into hidden cells before the sort script binds headers, so a big event does not carry thousands of hidden cells; their boxes use `data-stat-col` and their own localStorage key. **Only `can_view_signup_table` gets the JSON** — a `show_signups` names-only viewer must not receive everyone's power. vELO 2's peaks and categories are zwiftracing's own (`velo.max30`/`max90` — each now an object with its `open` and `womens` category — `velo.category` and `velo.womensCategory`, read by zauth from the stored payload); the phenotype comes from v3's `label` ("sprinter"), which zauth turns back into the v2 name ("Sprinter") the Sheets filter uses. **Squad eligibility still reads ZRRider** (`_rider_categories`, `squad_assign_view`, `squad_invite_view`). Guarded by `apps/events/test_signup_stats.py`
- **Squad tags** (`apps/events/squad_tags.py`): `Event.squad_tags` (chip editor on the event edit page, or the admin) is the **only** source; `Squad.tags` is a subset, picked on the squad form by anyone who can edit the squad (`_can_manage_squad_availability`, so a squad's own captains too — no separate permission). `SquadForm` offers only the event's tags (a tampered one is refused, a stale one dropped from `initial`; disabled when the event has none). Saving the event runs `prune_squad_tags`, which drops removed tags from every squad and rewrites a case-only rename to the event's spelling and order — `event_edit_view`, `EventAdmin.save_related` (after the squad inline, which would otherwise write old tags back) and `SquadAdmin.save_model`. Case is kept as typed; limits `MAX_TAG_LENGTH`/`MAX_SQUAD_TAGS` are refused, never truncated. Tags show as plain badges (`events/_squad_tag_badges.html`) on the Assign Riders squad panel, the Manage Squads cards and a Tags column on the event page's squads table (toggleable, sortable); above that table a **client-side, single-select** tag filter hides non-matching squads and their detail rows (Expand all skips them). Column, menu entry and filter render only when the event has tags. Tag text is admin-authored: auto-escaped, never `|safe` or markdown; Logfire gets counts only. Guarded by `apps/events/test_squad_tags.py`
- **The event page's sections are tabs** (`templates/events/event_detail.html`): Signups, By Squad, By Category, Races, in that order (Vincent's call). A race series adds **Series board** before Races, only for viewers the board admits (`_can_view_v_report`): unlike the other panels it is not rendered with the page — it fetches the board with `HX-Target: series-board-panel` the first time it is shown (`intersect once`), and `series_board_view` answers that with `events/_series_board.html` alone (shared with the board's own page; a refusal there is a 403/404, never a redirect, which htmx would follow and swap the whole event page into the panel). The board's Times choice is radios, not a select: in the tab a select cut its text short at the largest text size. Signups opens by default, but a viewer who cannot see the signups (`can_view_signups` false) opens on By Squad (`data-default-tab`); the `?tab=` keys (`signups`, `squads`, `category`, `races`) are unchanged, so old links still work. From 640px they are folder tabs joined to the one `.event-panels` box holding every panel; below that, a two-by-two grid above it. The look is keyed on `aria-selected` (the `.event-tab` rules in the page's `<style>`), the one state the script sets. By Category has no count: it counts squad members per squad, not signups. **By Category counts on three scales, all from the rider profile cache** (`rider_stats.category_tables`): Zwift's category (zauth's `category_open`/`category_women`, Zwift's own then ZwiftPower's), vELO 1's tier and vELO 2's. Every rider is counted once by their mixed category and every woman once more by her women's, shown as "mixed / women's" in each cell (`events/_category_count.html`), with average Racing Score, vELO 1 rating and vELO 2 rating beside them; guarded by `apps/events/test_category_tab.py`. Squad eligibility still checks ZwiftPower and the zwiftracing table, so a rider whose zauth category differs can be counted in one column here and judged by another there. Every other panel is rendered and the script hides all but one, so without JS they stack. Guarded by `apps/events/test_event_detail_tabs.py`
- **The event page builds only what it shows** (a 400-signup, 56-squad event was 8.6 MB and seconds of render; now 3.4 MB). **By Squad is fetched the first time it is shown** (`#squads-panel`, `intersect once`; `event_squads_panel_view` answers `HX-Target: squads-panel` with `events/_squads_panel.html` and its scripts, and sends anything else to `?tab=squads`), unless the page opens on it — `?tab=squads`, or a viewer who cannot see the signups — when `event_detail_view` builds it in place; that is also the way in without JS (the placeholder's link). Both go through `_squads_panel_context`. The panel's scripts live in the partial and run whenever it arrives; a failed fetch says so (`data-lazy-panel`, `templates/shared/_lazy_panel_script.html`, shared with Series board). By Category still needs `_attach_squad_members`, so the members are read either way. **The signups table's Squad cell is read-only** (`_squad_cell.html` with `readonly=True`): squads are assigned on Assign Riders, and the per-row picker the page used to build and hide repeated every squad in every row. `render_markdown_inline` is cached (`_render_site_markdown`), since every Answers cell repeats its question's label, and the rider card's Discord logo is one `<symbol id="icon-discord">` in `base.html`. Guarded by `apps/events/test_event_page_weight.py`
- **Manage Squads builds each squad's Riders section when it is opened** (a 17-squad event was 2.2 MB and about 3 s; the closed sections were five sixths of it). The `<details>` fetches `squad_riders_panel_view` on `toggle once` into `#squad-panel-<pk>`; the answer is `_render_manage_squad_panel`, the same one an add, remove or captain change gets. Anything but that fetch goes to `/squads/manage/?riders=<pk>#squad-<pk>`, which builds that one squad's section in place, open: the way in without JS, and the "Show the riders" link to try again after a failure. So **nothing the panel alone needs (signups, eligibility, the add-rider groups) belongs in `squad_manage_view`**. Its failure message is `templates/shared/_lazy_panel_script.html` (`data-lazy-panel`), shared with the event page. Tests open a section with the `open_riders` fixture. Guarded by `apps/events/test_squad_riders_panel.py`
- **By Squad offers the signups list's rider columns.** Both tables render a rider's cells from `events/_rider_cells.html` and `_rider_cells_more.html` (keys prefixed `sq_` on the squad tables, which keep their own menu and storage), so a column added to one reaches the other; each table puts its own cell between the two (Squad on the signups table, Has Role on a squad). The columns only the full signup table shows — ZWID, timezone, squad gender, zFTP, zMAP, Zauth, event role, notes, answers, and the 53 `STAT_GROUPS` extras, which one `addStatColumns` builds for both tables from `#signup-stat-values` — go only to `can_view_signup_table`, through each member's `signup_entry` (set in `_squads_panel_context`); new squad columns start hidden (their defaults are in `events/_squads_panel.html`). Guarded by `apps/events/test_squad_rider_columns.py`

#### Site text is Markdown only (`apps/accounts/markdown_safe.py`)

Text the organisers write — site pages (body, hero, cards, accordions), event descriptions and signup instructions, signup questions, the announcement/banner/form-message settings — is **Markdown with no HTML**: a typed tag shows as text. Links may be web, `mailto:` or same-site; links to other hosts open in a new tab (`ALLOWED_HOSTS` decides which are ours). Two layers:

- **Shown**: `render_markdown` / `render_markdown_inline` / `render_page_markdown` (page bodies: adds code blocks, footnotes, heading anchors) all go through `render_site_markdown`, which ends in an allowlist sanitiser. This is the guard. Never call `markdown.markdown()` elsewhere, never put its output in a page with `|safe`, and never render Markdown in the browser — previews post to `markdown_preview` via `templates/shared/_markdown_preview_script.html`. An address from a card or setting goes through `|site_url` or `|http_url` before it reaches an `href`. Don't add the `extra`, `attr_list` or `md_in_html` extensions: they let attributes and HTML back in.
- **Saved**: `validate_site_markdown` / `validate_page_markdown` / `apps/cms/validators.py` sit on the **model fields**, so the Django admin has them too; settings are checked in `config_section_update` against `SITE_MARKDOWN_SETTINGS`. They explain the refusal to the author and are not the protection.

Text a rider can type uses `render_markdown_untrusted` instead (no images, `nofollow`). Guarded by `apps/accounts/test_site_markdown.py` and `test_markdown_sanitizing.py`.

#### Custom Signup Questions (`apps/events/signup_questions.py`)

Admins add per-event questions (`SignupQuestion`: `question_type` = text/single/multi/boolean, `options`, `required`, `order`) at `/events/<id>/signup-questions/` (gated `is_event_admin or is_superuser`, same as event edit; linked from the event edit page). Riders answer on the signup + edit-signup modals in `event_detail.html` (fields named `custom_q_<id>`, rendered by the `_signup_question_fields.html` partial inside `_signup_form.html`); answers are editable after signup and shown in the admin signup table's toggleable **Answers** column. They reach Discord only when the event's signup message includes them (see Signup message). There is **no** Sheets export of answers.

The question `label` + `help_text` are admin-authored and render **inline markdown** via the `render_markdown_inline` filter (in `accounts_tags.py` — same rules as event descriptions, see Site text below; it renders markdown then unwraps a lone top-level `<p>` so it sits inline in a form label / table cell). Rider-authored content (choice `options`, answer values) stays auto-escaped — never render those as markdown.

Answers live on `EventSignup.custom_answers` (JSON `{str(question_id): answer}`; text→str, single→str, multi→list, boolean→bool). Load-bearing rules enforced by `signup_questions.py`:
- **Only real answers are stored** — a blank/unchecked answer never writes a key (and clears one on edit). So `SignupQuestion.has_answers` (a `custom_answers__has_key` test) truthfully means "answered", which is what freezes `question_type` (`SignupQuestionForm.clean_question_type`). Don't reintroduce writing empty keys.
- `parse_custom_answers(event, post, existing=...)` **merges** onto the existing dict (orphaned answers to since-deleted questions survive, harmless, just not displayed) and enforces `required` only at submit time. A rider's prior single/multi choice is **grandfathered** (kept selectable + accepted) so an admin removing an in-use option can't make an unrelated signup edit unsaveable. It returns `(answers, missing)` with **every** unanswered required question, not the first.

**A refused signup keeps its dialog and its answers** (`apps/events/signup_form.py`): signing up and editing share one form, `_signup_form.html`, sent with htmx. Anything that can't be saved answers with that form again — every problem marked beside its question and listed at the top, the rider's answers still in it — swapped into the open dialog; success answers with `HX-Redirect` to the event page. A new check on the signup form belongs in `read_answers` as a `SignupProblem`, and a refusal that isn't about an answer goes through `_signup_refused(error=...)`: a bare `redirect` there would be swapped into the dialog. No `required` attributes on the inputs (the browser would stop at the first gap and name only that). `_signup_form_script.html` clears each mark as it is answered and, when the request fails or comes back as some other page (the login page), leaves the form alone and says so.

### Authentication (django-allauth)

- Discord OAuth is the rider login; `/admin/` also accepts username/password (`ModelBackend`) for staff such as the `ensuresuperuser` account
- **Signing in returns the rider to the page they asked for**: the login page's Discord button is `{% provider_login_url 'discord' process='login' %}`, which carries the page's `?next=` on to Discord, so a rider sent to sign in from a link posted in Discord (an availability sheet) lands back on it, not on `/`. allauth keeps `next` only when it is one of our own URLs. A bare `{% url 'discord_login' %}` drops it. With no page to return to, an incomplete profile lands on Edit Profile and a complete one on `/` (`NoLocalSignupAccountAdapter.get_login_redirect_url`, and `get_signup_redirect_url` for a first login; allauth asks the account adapter, never the social one, which is where this rule used to sit unused). Guarded by `apps/accounts/test_login_next.py`
- **allauth's own signup is closed** (`NoLocalSignupAccountAdapter.is_open_for_signup` → False, wired as `ACCOUNT_ADAPTER`), so an account can only come from a Discord login, where the block-list / guild / verified-email checks live. `DiscordSocialAccountAdapter.is_open_for_signup` returns True to keep Discord signup open — allauth's social adapter delegates to the account adapter, so removing it shuts new riders out. Guarded by `apps/accounts/test_local_signup_closed.py`
- **Guild membership required**: Users must be a member of the configured Discord server (`GUILD_ID`) to sign up or log
  in. The check is live, with the rider's own token, and fails closed: **`GUILD_ID=0` refuses every Discord login** (`logfire.error`) rather than skipping the check, and a Discord error, timeout or 429 (JSON body or not) refuses without a 500. Guarded by `apps/accounts/test_guild_membership_check.py`, which mocks Discord only at the HTTP boundary (fixtures in `apps/accounts/conftest.py`, including `discord_login`, a full callback run)
- **Leaving the server ends access on the next request** — `apps/accounts/middleware.py:DepartedMemberLogoutMiddleware` (after `MessageMiddleware`) logs out a signed-in user the guild sync has marked as departed, adds a warning, and lets the request carry on as anonymous (an HTMX request gets an `HX-Redirect` to login instead). The rule is `apps/accounts/membership.py:is_departed_member`: a `GuildMember` row **for the user's current `discord_id`** (not the `GuildMember.user` link, which can point at an old account) with `date_left` set. The stamp usually lands within seconds: the Discord bot reports a member leaving as it happens (`POST /api/dbot/member_left/{discord_id}`, see Guild Member Sync). The scheduled guild sync is the backstop — if the bot is down or misses the event, the lag is up to `SCHEDULER_SYNC_GUILD_MEMBERS_HOURS`. **Exempt: staff and superusers.** **Allowed: users with no `GuildMember` row** — local accounts (no `discord_id`) always; a Discord-linked account only until the next scheduled guild sync, which writes a departed row for every one its member list leaves out, within its own limit (see Guild Member Sync; the bot's push never does this), so somebody who signs in and leaves before a sync saw them is still caught. A Discord login that passes the live check clears a stale `date_left` (`clear_departure`), or a rejoined rider would be signed straight back out until the next sync. One indexed query per signed-in request, nothing cached. Guarded by `apps/accounts/test_departed_member_logout.py`
- **User API keys follow the same rule** — `apps/user_api/services.py:user_can_use_api` (checked on every bearer request and by the key page) refuses a departed non-staff user. Needed separately because the role syncs skip departed riders, so their stored `team_member` role never goes away. Guarded by `apps/user_api/test_api_key_auth.py`
- **The email- and password-based allauth routes are closed.** With `ACCOUNT_LOGIN_METHODS={"email"}` and no password field, a POST of a bare email to `/accounts/login/` started allauth's login-by-code flow (a code emailed, `/accounts/login/code/confirm/` signed the holder in), and password reset/set would give a Discord account a password — every one of them a way in with no block list or guild check. `gotta_bike_platform/urls.py` shadows `accounts/login/code/`, `accounts/password/`, `accounts/email/` and `accounts/confirm-email/` (every sub-path) with `closed_account_route` (404), and `accounts/login/` with `discord_only_login` (GET/HEAD go to allauth's page; anything else is redirected back to it). allauth's URL names still reverse, so allauth's own layout would link to the 404s: `templates/allauth/layouts/base.html` is a copy of it without Change Email / Change Password (re-diff it on an allauth upgrade), and `templates/mfa/reauthenticate.html` (the TOTP re-check a Discord rider meets before disabling TOTP) is site-styled. Defence in depth: `NoLocalSignupAccountAdapter.pre_login` refuses any allauth login whose `signal_kwargs` lacks a Discord `SocialLogin` — it is not re-run when a login resumes after the TOTP step. `SOCIALACCOUNT_ONLY` would drop these routes itself, but allauth refuses it alongside `allauth.mfa`. Guarded by `apps/accounts/test_email_login_routes_closed.py` (TOTP setup, the TOTP step after Discord, and `/admin/` login included)
- **Deliberately outside the guild rule, by owner decision:** the `/admin/` username/password login (Django's own `LoginView` + `ModelBackend`, not allauth)
- **The admin's address is `settings.ADMIN_PATH`** (`gotta_bike_platform/admin_path.py`, env var `ADMIN_PATH`, default `admin`); once it is set, `/admin/` is a 404. Build links with `reverse("admin:...")`, never a literal `/admin/`, never show one to anybody who is not already in the admin, and never print or log the value. "`/admin/`" elsewhere in these docs means that address
- **The Compliance tools refuse a superuser's account**, whoever asks (`apps/accounts/views.py:_refuse_superuser_target`, used by delete and block): app admins can use those tools, and a superuser outranks them
- **Refused admin logins are logged** (`gotta_bike_platform/admin_login.py:LoggedAdminAuthenticationForm`) with the visitor's IP address and never the username, because people type their password into that box by mistake
- Custom User model fields: `discord_id`, `discord_username`, `discord_nickname`, `zwid`,
  social fields (`strava_url`, `youtube_channel`, `youtube_channel_id`, `twitch_channel`, `instagram_url`,
  `facebook_url`, `twitter_url`, `tiktok_url`, `bluesky_url`, `mastodon_url`, `garmin_url`, `tpv_profile_url`),
  equipment fields (`trainer`, `powermeter`, `dual_recording`, `heartrate_monitor`)
- TOTP two-factor authentication via `allauth.mfa`
- Custom adapter at `apps/accounts/adapters.py` verifies guild membership and syncs Discord profile data. **A refused sign-in lands on `/accounts/login/help/` (`login_help`)**, which says which Discord account the browser used (display name, handle, last four digits of the id — never the email) and each check's outcome: server membership (with how many servers Discord listed, and a "Join the server" link only when `DISCORD_URL` is http(s)), or "couldn't check" for a Discord error, a 429 or an unset `GUILD_ID`; and email verified. Both checks run, so every problem shows from one attempt. Errors from Discord's own step (`on_authentication_error`) land there too — a Cancel is called a Cancel, not an unverified email. The outcome lives in the refused person's **own session** for `login_help.TTL` (15 min), is never looked up by Discord id, and is cleared by a sign-in that passes (`apps/accounts/login_help.py`). **A blocked account is the exception**: still refused first and silently, back on `account_login` with the generic toast and no diagnosis. Guarded by `apps/accounts/test_login_help.py`; who gets in at all stays in `test_guild_membership_check.py`. See "Discord OAuth Adapter" below for the load-bearing gotchas
- OAuth scopes: `identify`, `email`, `guilds`
- URLs at `/accounts/` (login, logout, 2fa management)

#### Discord OAuth Adapter (`apps/accounts/adapters.py`)

**Critical gotchas:**

- `pre_social_login` runs every check — block list, live guild check, verified email — **before it writes anything**; keep new checks ahead of the writes. `_guild_membership` returns a `GuildCheck` and `_email_verified` a bool rather than raising, and the refusal is decided in one place: only `GuildStatus.MEMBER` with a verified email gets through, so a new status must still fail closed there
- The block list refuses the incoming Discord id **and** the account allauth already resolved (`sociallogin.user`, which email authentication can match by address alone), so a blocked person's second Discord account cannot reach their old account
- `pre_social_login` reconnects existing users by `discord_id` if SocialAccount was lost — prevents profile data loss. `connect()` is what makes `sociallogin.is_existing` True (it is a read-only property; assigning it raises). Refused if more than one `User` holds the id (`User.discord_id` is not unique); skipped for a `connect` from the connections page
- `pre_social_login` only updates Discord fields, **never** profile fields (`first_name`, `last_name`, `birth_year`, etc.)
- `save_user` is only called for NEW users; `populate_user` runs on **every** Discord callback (on a throwaway `new_user()`, before `lookup()`), so keep it side-effect free
- **Always use `update_fields`** when saving User in adapter code: `user.save(update_fields=['discord_id', ...])` — bare `user.save()` overwrites profile data

### Profile Completion

Users are encouraged to complete their profile but are **not blocked** from accessing the app (events can require it to sign up — see Signup requirements). A login with no page to return to lands on Edit Profile until the profile is complete (see Authentication).

#### Profile Fields

Required fields for profile completion:

- `first_name`, `last_name` - User's real name
- `birth_year` - Year of birth (validated: 1900 to current_year - 13)
- `gender` - Gender (male/female/other)
- `timezone` - User's timezone (e.g., "America/New_York")
- `country` - Country of residence (uses `django-countries` CountryField with ISO 2-letter codes, rendered as dropdown)
- `trainer` - Smart trainer type (required for racing)
- `heartrate_monitor` - Heart rate monitor type (required for racing)
- `zwid_verified` - Zwift verification, counted via `User.has_accepted_zwid_verification` (equals `zwid_verified` until Constance `ZAUTH_VERIFICATION_REQUIRED` is on; then only zauth verifications count). Gate or display on that property (`.values()` rows: `apps/team/services.py:verification_accepted`); read the raw field only where the stored fact itself is wanted

Properties: `user.is_profile_complete` (bool), `user.profile_completion_status` (dict of field→bool).
Incomplete profiles show a red warning banner in `base.html` (not blocking, just a warning).

### Public User Profiles

Public profiles at `/user/profile/<user_id>/` (requires `team_member` permission). Your own renders as teammates see it, with an Edit banner (`is_own_profile`) — no redirect.

**Cards, two to a row** (Vincent's call): Rider (gender, equipment — only what the member enters) and Verification, then the rider data cards — Ratings, Power, Rider type, Race record — and the full-width Elsewhere strip (source links, the member's own links from `_social_links.html`, each source's data date, Update). The rider data cards are one partial, `templates/accounts/partials/rider_data_cards.html`, shared with the edit page; its wrapper `#rider-profile-card` is `display: contents`, so its cards sit in the page's grid while it stays the Update button's `outerHTML` swap target. A card with nothing to show is left out. Club and country come from `RiderProfile`, so they sit in Race record, inside the refreshed region. Every swap replaces the strip, so its links and the button (`#rider-data-update`) carry stable ids, which htmx uses to put focus back through the re-checks — a new control there needs one; after a press, `_rider_data_update_script.html` (once per page, outside the cards, as the TTT Optimize script is) returns focus to the new button and the answer is read from `#rider-data-announcer`, which the POST fills out of band. Guarded by `apps/accounts/test_profile_card_layout.py` and `test_rider_data_refresh.py`.

**Privacy**: Never expose `birth_year`, `email`, or emergency contact fields on public profiles. See `public_profile_view` in `apps/accounts/views.py`.

User names link to public profiles in the roster tables.

### Discord Role-Based Permissions (`apps/accounts/models.py`)

Permissions are granted via Discord roles configured in Constance. The system checks permissions in this order:

1. **Superusers** always have all permissions
2. **Manual overrides** in `User.permission_overrides` (explicit grant/revoke)
3. **Discord roles** matched against Constance permission settings
4. **Legacy app roles** in `User.roles` (backward compatibility)

#### Available Permissions

- `app_admin` - Full application admin
- `team_captain` - Team captain role
- `vice_captain` - Vice captain role
- `link_admin` - Can create, edit and delete team links
- `membership_admin` - Membership management
- `racing_admin` - Racing management
- `team_member` - Required for most pages; without it users can only see index and their profile
- `race_ready` - Race ready status
- `approve_verification` - Can approve/reject verification records
- `performance_verification_team` - `/team/performance-review/`. With `approve_verification` (needed to open `/team/verification/<pk>/` at all) it can also view media on reviewed records, change the status of and delete records of any status, and edit weights; the same-gender rule still applies
- `data_connection` - Access to Google Sheets data exports
- `pages_admin` - Can create and manage CMS pages; a page's editor roles let others edit just that page's title and content
- `event_admin` - Create, edit, and manage events, squads, and signups
- `ticket_admin` - See and edit **every** ticket at `/tickets/`; without it a member sees only the tickets they submitted or are assigned (system-generated tickets have no submitter, so they are admin-only)
- `assign_roles` - Manage Discord role setup and assign/unassign Discord roles on events; event Head Captain Role and coordinator-role holders also get this ability per-event

#### Constance Permission Settings

Configure in Django admin at `/admin/constance/config/` under "Permission Mappings":

- `PERM_APP_ADMIN_ROLES` - JSON array of Discord role IDs, e.g., `["1234567890123456789"]`
- `PERM_TEAM_CAPTAIN_ROLES`, `PERM_VICE_CAPTAIN_ROLES`, `PERM_LINK_ADMIN_ROLES`, etc.
- `PERM_APPROVE_VERIFICATION_ROLES` - Role IDs that can approve/reject verification records
- `PERM_PERFORMANCE_VERIFICATION_TEAM_ROLES` - Role IDs for performance verification team
- `PERM_DATA_CONNECTION_ROLES` - Role IDs that can access data exports
- `PERM_PAGES_ADMIN_ROLES` - Role IDs that can manage CMS pages
- `PERM_EVENT_ADMIN_ROLES` - Role IDs that can manage events, squads, and signups
- `PERM_ASSIGN_ROLES` - Role IDs that can manage Discord role setup and assign/unassign roles on events
- `PERM_TICKET_ADMIN_ROLES` - Role IDs that can see and edit every ticket

#### Usage in Views

- Decorator: `@discord_permission_required("team_captain")` — an authenticated user without it always gets 403 (no redirect — prevents loops); anonymous users always redirect to login. `raise_exception` is accepted but ignored
- Multiple permissions (OR logic): `@discord_permission_required(["team_captain", "vice_captain"])`
- Direct check: `request.user.has_permission("team_captain")` or `request.user.is_team_captain`
- Shortcut for the common "must be a team_member" case: `@team_member_required()` (from `apps.accounts.decorators`) — wraps `discord_permission_required("team_member")` and is what most app views use (tickets, zwiftpower, user_api, events, etc.)

#### Manual Permission Overrides

Set in Django admin User edit page under "Permissions" fieldset:

```json
{"team_captain": true}   // Grant without Discord role
{"team_captain": false}  // Revoke despite Discord role
```

#### Keeping Roles in Sync

Discord roles are synced via `/api/dbot/sync_user_roles/{discord_id}` endpoint called by the Discord bot.
User's `discord_roles` field stores `{role_id: role_name}` mapping from Discord.

#### Updating Permission Registry

When adding a view with `@discord_permission_required` or `@team_member_required`, also add it to `PERMISSION_REGISTRY` in `apps/accounts/permission_registry.py` (format: `"/path/ - Description"` in the `views` list). This powers the help icons on `/site/config/`, which resolve by stripping `PERM_`/`_ROLES` off the Constance key (`get_permission_help`) — so a permission's key must be exactly `PERM_<NAME>_ROLES`, with a registry entry named `<name>`.

### Background Tasks

Uses Django's built-in tasks API (`from django.tasks import task`) with `django_tasks_db.DatabaseBackend` from the `django-tasks-db` package, which also provides `db_worker` and `prune_db_task_results`. Define with `@task`, enqueue with `.enqueue()`.
**Gotcha**: `run_after` must be a `datetime`, not `timedelta` — use `my_task.using(run_after=timezone.now() + timedelta(seconds=60)).enqueue()`.

### Scheduler (in-process APScheduler)

`gotta_bike_platform/management/commands/scheduler.py` runs a `BlockingScheduler` (in-memory job store, one `IntervalTrigger` per job; an interval ≤ 0 skips the job; starts anchored to midnight UTC, so a job slower than daily re-anchors on every deploy). It is its own process but **not its own service**: in production `entrypoint.sh` backgrounds it and `db_worker` inside the web container. `keep_running` there starts either again if it fails (`db_worker` exits when the database is briefly unreachable), and `_enqueue_task` re-checks its database connection before each job, because no web request does it for this process. Don't add a separate scheduler service — jobs would enqueue twice (each web replica already runs one). Jobs enqueue Django tasks; `db_worker` executes them.

- **Task registry** — `gotta_bike_platform/task_registry.py:TASK_REGISTRY` is the single source of truth for scheduled and manually-triggerable tasks. The scheduler calls `get_scheduled_tasks()` (filters `scheduled=True`, resolves each `hours_setting` Constance value). The admin "Run Now" UI at `/site/config/background_tasks/` reads the same dict via `_get_task_registry()` in `apps/accounts/views.py`.
- **UI** — `/site/config/scheduler/` (driven by the `Scheduler` group in `CONSTANCE_CONFIG_FIELDSETS`) lets admins adjust the cadences. Interval changes require a scheduler restart, i.e. redeploying the web service.
- **When adding a new scheduled task**: import the task in `task_registry.py`, add an entry with `scheduled=True` and a `hours_setting` pointing at a new `SCHEDULER_*_HOURS` Constance setting, then add that key to the `Scheduler` fieldset. For a task needing finer granularity, declare `minutes_setting` with a `SCHEDULER_*_MINUTES` setting instead — an entry uses exactly one of the two, and `resolve_interval_minutes()` converts hours entries so the scheduler always consumes minutes. For a manual-trigger-only task (no schedule), omit `scheduled` (or set to `False`); no Constance setting needed.

### External API Clients

- `apps/zwiftpower/zp_client.py` - ZwiftPower session-based client using httpx (logs in with the team account's Zwift credentials — see the `zwiftpower` app bullet; unrelated to zauth)
- `apps/zwiftracing/zr_client.py` - Zwift Racing API client using httpx
    - All methods return `(status_code, response_json)` tuple
    - 429 rate limit errors return the response without raising (contains `retryAfter` seconds)
    - Non-success status codes (except 429) raise `httpx.HTTPStatusError`
- `apps/club_strava/strava_client.py` - Strava API client using httpx
    - `refresh_access_token()` - OAuth token refresh, auto-updates Constance config
    - `get_club_activities()` - Fetch activities with automatic token refresh on 401
    - `sync_club_activities()` - Bulk fetch and database sync with transaction support
    - Returns `(status_code, response)` tuple; handles 429 rate limits gracefully
- `apps/accounts/discord_service.py` - Direct Discord REST client (httpx, sync). Bot token from `config.DISCORD_BOT_TOKEN`. Functions: `send_discord_dm`, `send_discord_channel_message` (supports `allowed_user_ids` for proper @-mention notifications), `send_verification_notification`, `add_discord_role`, `remove_discord_role`, `sync_user_discord_roles`, `create_discord_thread` (returns `(thread_id, error)`). The Discord bot has no HTTP server, so the platform calls Discord itself — mostly through this module, but `sync_discord_channels`/`sync_discord_roles` (`apps/team/tasks.py`) and `fetch_guild_members_from_discord` make their own bot-token calls.
    - **DM opt-out and departed members:** `send_discord_dm` is the only DM gate. For a member with `User.discord_dm_opt_out`, or a Discord id the guild sync has marked as departed (`apps/accounts/membership.py:discord_id_has_left_guild` — no staff exemption, unlike access; no `GuildMember` row means no verdict, so the DM goes), it sends nothing and returns **True** (so retry and 'already warned' logic treat it as done) — code that counts or reports sends must check both itself, as `warn_expiring_verifications` does (`skipped_opted_out`, `skipped_departed`, departures read once with `departed_discord_ids`). Never open a DM channel outside this function. Guarded by `apps/accounts/test_dm_opt_out.py` and `test_dm_departed.py`

### Discord Bot API (`apps/dbot_api`)

REST API using Django Ninja for Discord bot integration:

- Auth: `X-API-Key` header (matches constance `DBOT_AUTH_KEY`) + `X-Guild-Id` header (must match constance `GUILD_ID`) +
  `X-Discord-User-Id` header
- Key endpoints:
    - `GET /api/dbot/bot_config` - Bot configuration (constance values the bot needs on startup / hourly refresh)
    - `GET /api/dbot/recent_videos` - 5 most recent team-feed YouTube videos + team-feed URL
    - `GET /api/dbot/zwiftpower_profile/{zwid}` - ZwiftPower rider data
    - `GET /api/dbot/my_profile` - Combined profile for requesting Discord user
    - `GET /api/dbot/teammate_profile/{zwid}` - Combined profile for any teammate
    - `GET /api/dbot/search_teammates?q=` - Search active team riders by **any** name they are known by (ZwiftPower name, Zwift Racing name, Discord username/nickname, real name); returns `alias` naming the match when it was not the ZwiftPower name
    - `POST /api/dbot/availability`, `POST /api/dbot/availability/confirm` - The `/availability` post and its button (see Race series availability)
    - `GET /api/dbot/lets_race?channel_id=&parent_channel_id=&voice_channel_id=` - The message `/lets_race` posts (`apps/events/lets_race.py`). **Two versions, picked by where it was run.** A thread linked to a scheduled race (`thread_link`; several: the one on now or next) gets the race: start, course link, voice channel. The channel of a race-series squad, or any thread there, gets the stage the squad races now or next (Vincent's pick, 2026-12-29: no lineup), with its format and the course the squad races in words plus its route page; it needs no scheduled race, skips draft sheets but not closed ones, and prefers the caller's own squad when several share the channel. A series race's own thread shows that race's stage. `parent_channel_id` is sent for a thread only; without it a finished race gives way to the next stage. **The bot posts it itself**, as its public reply, so nothing is stored and the site's token is not used. The squad's `audio_channel_id` wins over `voice_channel_id`, the bot's match by name. Guarded by `apps/events/test_lets_race.py`
    - `POST /api/dbot/sync_guild_roles` - Sync all Discord roles
    - `POST /api/dbot/sync_guild_channels` - Sync all Discord channels
    - `POST /api/dbot/sync_guild_members` - Bot-driven sync fallback; upserts members and clears departures but **never marks anyone as left** (`departures_evaluated: false`); the platform's scheduled sync decides departures from lists. Optional top-level `observed_at` (ISO-8601 UTC, when the bot read the list): a stamp at or after it is not cleared (`rejoin_deferred`). See Guild Member Sync
    - `POST /api/dbot/member_left/{discord_id}` - The bot's member-remove event: stamps that one departure at once (`record_member_departure`). `X-Discord-User-Id` is the bot's own id. `discord_id` must be 1-20 ASCII digits (else 400); body `{}` or any of `username`/`display_name`/`avatar_hash`/`is_bot` (only used to create a missing row; a missing or non-JSON body 400, wrong types 422). Returns `{status: departed|already_departed, created, ticket_created}`
    - `POST /api/dbot/sync_user_roles/{discord_id}` - Sync a user's roles
    - `POST /api/dbot/roster_filter` - Create filtered roster link from Discord channel members
    - `POST /api/dbot/membership_application` - Create new membership registration from Discord
    - `GET /api/dbot/membership_application/{discord_id}` - Get membership registration by Discord ID
    - `POST /api/dbot/update_zp_team` - Trigger ZwiftPower team update task
    - `POST /api/dbot/update_zp_results` - Trigger ZwiftPower results update task

### URL Routes (`gotta_bike_platform/urls.py`)

Mount points — read each app's `urls.py` for the full pattern list:

- `/`, `/about/` — `gotta_bike_platform.views` (home — see Home Page Logic)
- `/admin/`, `/accounts/`, `/site/config/` — Django admin, allauth, Constance UI
- `/user/`, `/user/api-keys/` — `apps.accounts.urls`, `apps.user_api.urls`
- `/team/`, `/events/`, `/tickets/`, `/page/<slug>/` — feature apps (`tickets` is **internal only**, sidebar link disabled)
- `/strava/`, `/zp/`, `/analytics/`, `/data-connections/` — feature apps
- `/api/dbot/`, `/api/user/`, `/api/analytics/` — Django Ninja APIs
- `/m/` — single-use magic login links (see Apps section)
- `/ttt/`, `/ladder/`, `/routes/` — TTT planner, ladder planner, routes reference (see Routes Reference Page)
- `/user/zauth/` — `apps.zwift.urls` (Zwift OAuth connect/disconnect)
- `/healthz` — public JSON status/version probe. Railway's deploy health check: a new version only takes over once this answers 200, and Railway keeps asking afterwards, restarting the app if it stops answering. Keep it free of database and network calls
- `/status/` — `apps.site_status.urls`, any signed-in user (see Status Page)

Non-obvious gates / behavior not visible from the URL pattern alone:

- `/team/roster/f/<uuid>/` — filtered roster, **5-min expiration**
- `/team/apply/<uuid>/` — public (no auth) membership registration form
- `/events/<id>/squads/add/` and `/<sid>/delete/` — `_can_manage_event_squads` (event admin / superuser / head captain or coordinator role). `/squads/manage/` — `_can_view_squad_manage` (those plus any squad's captain/vice-captain/`discord_captain_role` holder; per-squad controls are re-gated). `/<sid>/edit/` — `_can_manage_squad_availability`
- `/events/<id>/squads/<sid>/availability/...` — `_can_manage_squad_availability` (above + squad captain/vice-captain + `discord_captain_role` holders)
- `/events/<id>/role-setup/` — event admins read-only; `assign_roles`, head captain or a coordinator role can edit
- `/events/<id>/discord-roles/` — `assign_roles`, event head captain, or an event coordinator role
- `/events/<id>/signups/export/` — signup CSV; **narrower than the signup table**: event head captain or coordinator role only (plus superusers). Not `event_admin`. Columns are chosen in the event page's download dialog and sent as `?cols=` (repeated or comma-separated); no `cols` gives the defaults. `apps/events/signup_export.py` is the one column list for both the dialog and the file: file order is its order, unknown keys are ignored, Name is always included. The `email` column exists only when the event's `signup_export_emails` is on; asking for it otherwise (`cols=email` or the older `?email=1`) is refused (403), and it never widens who may download
- `/events/<id>/role-setup/signup-emails/` — POST only; turns `Event.signup_export_emails` on/off (default off). `event_admin` only — deliberately not the head captain or coordinators, who edit the rest of Role Setup and do the downloading. Emails are never shown on the event page
- `/analytics/` — `app_admin` only
- `/robots.txt` — dynamic (rendered by `gotta_bike_platform/views.py`)
- `/accounts/3rdparty/signup/` — shadowed by `block_social_signup` (redirects to login), ahead of the allauth include
- `/accounts/login/code/`, `/accounts/password/`, `/accounts/email/`, `/accounts/confirm-email/` (all sub-paths) — 404 by `closed_account_route`; `/accounts/login/` accepts GET only (`discord_only_login`). See Authentication

### Frontend

- `theme/` - django-tailwind app with Tailwind CSS 4.x + DaisyUI 5.x
- `theme/templates/` - Base templates (base.html, sidebar.html, footer.html)
    - `base.html` includes site announcement banner (yellow) when `config.SITE_ANNOUNCEMENT` is set (supports Markdown)
    - `base.html` includes profile incomplete warning (red) for users with incomplete profiles
    - `base.html` has sticky header with logo/team name and user menu (avatar, dropdown)
    - `base.html` hides sidebar and hamburger menu for non-authenticated users (full-width layout)
    - **The page has one scroller, `.drawer-content`, at every width; the document itself never scrolls**, so `position: sticky; bottom: …` works everywhere. It is `relative`, or an absolutely positioned element with no positioned ancestor in the page (any `sr-only` span) is placed against `.drawer`, outside the scroller, and stretches the document. From `lg` the open sidebar carries `lg:h-full`: daisyUI gives it `height: 100dvh`, which made the drawer's row, and the scroller beside it, a whole window tall under the header. Guarded by `apps/accounts/test_drawer_layout.py`
    - `sidebar.html` contains navigation menu with conditional sections based on user permissions
- `templates/index.html` - Home page with hero section (supports background image via `site_settings.hero_image`)
- `templates/account/` - Auth templates (login, logout) with DaisyUI styling
- `templates/mfa/` - MFA templates (TOTP setup, recovery codes)
- Uses HTMX for interactivity (`django-htmx` middleware enabled)
- **Datastar is loaded on every page too** (`base.html`, `datastar-py`) but used only by the event slot DS picker (`apps/events/views.py` `slot_ds_*`). New interactivity uses HTMX: it is on 30+ templates, and the Datastar build loaded here (open-source 1.0.2) has no URL/history attributes (`data-replace-url` / `data-query-string` are Datastar Pro), which a shareable, Back-able page needs
- **Card roster live search and "Show more"** (`/team/roster/`, `rosterv2_view`): the view answers by `HX-Target` — `roster-results` gets `team/partials/_roster_results.html` (the search form fires on `input changed delay:300ms`, `hx-sync` drops overtaken answers, and the view sets a cleaned `HX-Replace-Url`); `roster-more` gets `_roster_more.html` (the next page appended out of band into `#roster-list`; a page that no longer exists gets an empty 200, which removes the button); anything else, **including `HX-History-Restore-Request`**, gets the whole page. `Vary: HX-Request` on all of them. The page carries `hx-history="false"` so htmx never keeps riders' names in localStorage. "Show more riders" is a real link (works without JS), auto-loads with `intersect once` for the first `ROSTER_AUTO_LOAD_PAGES` (5) pages — `revealed` never fires here, because the page scroller is `.drawer-content`, not the window — and moves focus to an off-screen `#roster-from-N` marker only when pressed. That choice is made in `hx-on::before-request`: htmx strips a removed element's `hx-on` listeners before `after-request` runs. Screen readers hear results from `#roster-announcer`, outside the swapped region. The search form carries the filters in force as hidden inputs, so a search narrows within them. **The index is shared per process for `ROSTER_INDEX_TTL_SECONDS` (60)** (`rosterv2.shared_roster_index`, built with no reader; a build takes most of a second at ~2,000 riders), and `roster_index_for` lays the reader's own event chips over it fresh — so new stats and other riders' signups can lag a minute, your own never do. Tests: the autouse `_fresh_roster_index` fixture in the top-level `conftest.py` resets it; guarded by `apps/team/test_rosterv2_live.py`
- **The card roster search also finds squads** (`rosterv2.matching_squads`, card mode only — the `?link=` worklists never look them up): a squad whose name contains the query, in a **visible** event running today (`start_date` ≤ `timezone.localdate()` ≤ `end_date`, so UTC; upcoming and finished events are out), adds its `MEMBER`s (not pending or rejected) with `matched: squad <name>, <event>`, on top of the usual name and exact-Zwift-ID matches. Above the cards, `squad_summaries` lists each matched squad with its event link, its member count and, when they differ, how many of them have a card — a member with no Zwift ID or no stats cannot be shown, and a squad of six showing four cards would otherwise look like a broken search. Two queries per search and nothing cached, so squad changes show at once while the cards keep the shared index's minute. Guarded by `apps/team/test_rosterv2_squads.py`
- Google Analytics (GA4) tracking when `GOOGLE_ANALYTICS_ID` is configured (in `base.html`)
- Client-side analytics tracking JS sends page visit data to `/api/analytics/track/`
- **Responsive tables (mobile)**: `theme/static/css/responsive-tables.css` (loaded once in `base.html`, plain CSS — no Tailwind rebuild) holds the shared mobile-table patterns. **Pattern A** — wide *matrix* tables (toggle grids like Discord Roles, availability grids): add `table-pin-col` to a `<table>` inside an `overflow-x-auto` wrapper to pin the first column while the rest scrolls horizontally (override `--pin-col-bg` if the table doesn't sit on `base-200`). First live use: `templates/events/discord_roles.html`. Add `table-pin-col-2` alongside it to pin a **second** column as well — the second column's left offset is the first column's rendered width, which CSS cannot know, so the template must measure it and set `--pin-col-2-left` on the `<table>` (see the script in `discord_roles.html`). **Pattern B** — wide *data* tables: add `table-cards` to the `<table>` and `data-label="Column"` to every body `<td>` except the first (the card title); below `md` each row renders as a card. Helpers: `mobile-hide`, `cell-title`, `cell-block`, `cell-actions`. Used by the roster and about eleven more; the event signup tables use Pattern A
- **Accessibility base**: `theme/static/css/a11y.css` (loaded after the bundle) forces the focus ring, honours reduced motion, holds the text-size steps and raises unchecked radio and checkbox borders to 3:1; `base.html` has the skip link and the `theme`/`textSize` localStorage keys

#### Mobile & Accessibility Review (standing rule)

**Always, unasked**, after any change that renders UI — templates and partials (HTMX responses too), `theme/static/` or app static CSS/JS, Python that emits markup; not `templates/admin/` — review the affected pages for mobile and accessibility. Depth scales with the change: a label tweak gets a glance, a new page or component the full pass. Target WCAG 2.2 AA; the known-issue backlog is `docs/accessibility.md` (verify an entry before citing it — its checkboxes lag the code).

Check at 375px (320 for reflow), 768 and ≥1024, in **both** themes:
- **Width** — the page scroller is `.drawer-content`, not `body`; nothing may overflow it except inside `overflow-x-auto`. Wide tables use Pattern A/B above; nothing may hide under the fixed bottom tab bar (<640px).
- **Touch & hover** — targets ≥24px (`btn-xs` is exactly that — never shrink it). Phones have no hover: nothing essential only in `title`, `data-tip` or `dropdown-hover`; copy the rider card's click popover (`templates/shared/_user_tooltip_script.html`).
- **Keyboard & focus** — Tab reaches everything, Enter/Space operates it; no `onclick` on `td`/`th`/`div`; never `outline-none`. An HTMX swap that removes the focused control must move focus or announce the result (`role="status"`).
- **Dialogs** — `<dialog class="modal">` + `showModal()` (never the `modal-open` class), `aria-labelledby` its heading, Escape closes, focus returns. Model: `kit-add-dialog` in `templates/accounts/partials/config_team_kit.html`.
- **Names** — icon-only controls need `aria-label`; inputs need a real `<label>` or `for`/`id` (a sibling `label-text` span labels nothing).
- **Contrast** — 4.5:1 text, 3:1 UI, never colour alone. Colour-as-text on a base surface fails: `text-{error,warning,success,info}` and `badge-outline`/`badge-soft` in LIGHT, `text-primary`/`link-primary` in DARK, `text-base-content/50` and fainter. Solid badges/buttons with their `*-content` pass, except `badge-secondary` (both themes) and `btn-primary`/`badge-primary` in dark.
- **Preferences** — at the largest text size nothing clips at 375px; JS smooth-scrolling must respect `prefers-reduced-motion`.

**How** — Browser pane: `preview_start` `dev` (port 8010); sign in locally by making a session, `uv run python manage.py shell -c "from django.test import Client; from apps.accounts.models import User; c = Client(); c.force_login(User.objects.get(username='NAME')); print(c.cookies['sessionid'].value)"`, then setting `document.cookie = 'sessionid=VALUE; path=/'` with `javascript_tool` and reloading. `resize_window` `mobile`/`tablet` (reset to `desktop` after); switch themes with `javascript_tool` `setTheme('dark')` — a saved theme overrides `colorScheme` emulation. `read_page` `filter: "interactive"` finds unnamed controls; Tab plus `document.activeElement` walks focus order. Run `manage.py tailwind build` before judging visuals: the committed `theme/static/css/dist/styles.css` is stale (a class missing from it proves nothing), and the build rewrites that tracked file — restore it unless a rebuild is intended. Static guards: `uv run pytest apps/accounts -k "a11y or text_size or skip_link"`.

**Report** — end with a short "Mobile/a11y" note: the widths, themes and checks covered, and what couldn't be checked. Fix what your own change introduced; for anything else, **alert the user** with file:line, who it affects, the WCAG criterion and a concrete fix (cite `docs/accessibility.md` when it's already listed). Never silently restyle outside the task.

#### daisyUI Blueprint MCP

DaisyUI Blueprint MCP is configured. Use its tools (`generate_page`, `generate_section`, `generate_component`) when creating/modifying DaisyUI templates. Adapt generated code to Django template tags and follow patterns in `theme/templates/`.

### Admin Customization

Custom admin buttons are added via:

1. Override `get_urls()` to add custom URL path
2. Add view method that enqueues task and redirects
3. Create template extending `admin/change_list.html` with button in `object-tools-items` block

### Dynamic Settings (django-constance)

Runtime-configurable settings stored in database, editable via Django admin at `/admin/constance/config/`.

Groups are the `CONSTANCE_CONFIG_FIELDSETS` keys; each is a page at `/site/config/<name lowercased, spaces→_>/` — 20 in all, e.g. Site Settings, Discord Guild (guild/channel/role IDs, bot token, `DBOT_AUTH_KEY`, `EVENT_ROLE_PREFIXES`, new-arrival messages with `{member}`/`{server}`), Zwift Credentials, Permission Mappings (`PERM_*_ROLES` — JSON arrays of Discord role IDs), Verification Settings (`CATEGORY_REQUIREMENTS`, `*_DAYS`, `VERIFICATION_FORM_MESSAGE`, `MAX_MEDIA_UPLOAD_MB` — default 150, read at call time), Events, Strava, Scheduler, Compliance. A new key goes in `CONSTANCE_CONFIG` **and in exactly one fieldset** — in none it never renders (and trips `constance.E001`), in two it fails `test_no_setting_appears_in_two_fieldsets`. Compliance holds the policy URLs and the retention windows (`ANALYTICS_ANONYMISE_DAYS`, `ANALYTICS_DELETE_DAYS`, `RIDER_PROFILE_MAX_DAYS`); a new window belongs there and must be added to `MOVED` in `apps/accounts/test_config_compliance_settings.py`. Two older windows were never moved: `STRAVA_ACTIVITY_MAX_DAYS` (Strava) and `VERIFICATION_MEDIA_MAX_DAYS` (Verification Settings).

**Note**: the `Compliance` fieldset has no page of its own — `/site/config/compliance/` is special-cased in `config_section_page`, and its settings form is rendered by `templates/accounts/partials/config_compliance.html` below the erasure and blocked-login tools, so the retention windows sit with the tools acting on the same data.

**Keys and passwords** (type `password_field`; `apps/accounts/secret_settings.py`): never sent to a browser, superusers included — pages say Set / Not set, and blank keeps the saved value. Only a superuser changes one, or a setting in `SECRET_DESTINATIONS` (an address a key is sent to: add any new one, or whoever edits it can collect the key). A setting named `*_KEY`, `*TOKEN`, `*SECRET` or `*PASSWORD` must have the type (guarded in `test_secret_settings.py`).

Usage: `from constance import config; config.SETTING_NAME`. Add new settings in `settings.py` under `CONSTANCE_CONFIG`.

### Site Image Settings

`SiteSettings` singleton model (`gotta_bike_platform/models.py`) stores `site_logo`, `favicon`, `hero_image`, `not_verified_emoji`, `verified_emoji`, `extra_verified_emoji` (separate from Constance because they're file uploads). Access via `SiteSettings.get_settings()` or `site_settings` template context variable.

`LOGO_DISPLAY_MODE` Constance setting: `name_only` (default), `logo_only`, `logo_and_name`. Falls back to team name if no logo uploaded. The mode is edited under Site Settings; the images under "Site Images".

## Home Page Logic

Home page (`gotta_bike_platform/views.py: home()`): logged-in users get `HOME_PAGE_SLUG_AUTHENTICATED`, or `HOME_PAGE_SLUG` if that is blank; anonymous users get `HOME_PAGE_SLUG`. An empty slug or a missing/unpublished page falls back to `templates/index.html`.

## Routes Reference Page (`/routes/`)

Served by `apps.ttt_planner` views but driven by the canonical `zwift_data` dataset (see the `zwift_data` app bullet). Mounted via `apps/ttt_planner/routes_urls.py` (namespace `routes:`).

- **Tabs**: Routes / Worlds / Segments come from `ZwiftRoute` / `ZwiftWorld` / `ZwiftSegment`; Power-ups stays `ttt_planner.PowerUp` (locally curated).
- **Detail pages use stable keys** so links survive a re-sync: routes at `routes:detail` keyed by `name_hash` (`/routes/r/<name_hash>/`), segments at `routes:segment_detail` keyed by the signed 64-bit `segment_id` (`/routes/segments/s/<segment_id>/`).
- **Charts** are framework-free inline SVG (no chart library), ported from Zwift Speed Lab: `apps/zwift_data/static/zwift_data/profile_chart.js` renders the grade-coloured elevation profile (+ segment bands, lead-in shading, hover crosshair) and the VeloViewer-style route map; `route_detail.js` fetches the data and draws it; `chart.css` scopes a fixed-dark palette under `.zsl-chart` (hardcoded SVG colours; not yet legible in every theme — see `docs/accessibility.md`). Chart data is lazy-fetched from `routes:profile_json` / `routes:route_segments_json` (both `team_member`-gated JSON endpoints).
- **Route detail** renders the vELO2 factor bars directly from `ZwiftRoute.velo_factor_bars()` when weights have been imported.
- **Admin buttons** (both `racing_admin`): "Check for updates" (`routes:check_updates`) enqueues the `sync_zwift_data` task (guarded by `ZwiftDataset.syncing`); "Load vELO weights" (`routes:load_velo`) imports the bundled ZwiftRacing JSON onto `ZwiftRoute` by `name_hash`.
- **GPX upload was removed** — the canonical dataset supplies profiles, so the old `RouteGpx` model, `services/gpx.py`, the `gpxpy` dependency, and the upload/delete views/URLs are gone (migration `ttt_planner/0021_delete_routegpx`).

## Analytics

Client-side JS in `base.html` sends page data to `/api/analytics/track/` (Django Ninja). `PageVisit` model stores combined server+client data. Dashboard at `/analytics/` (requires `app_admin`). Key files in `apps/analytics/`.

## Status Page

`/status/` (`apps/site_status`; layout A, Vincent's call 2026-12-22): one plain Working / Late / Stopped line per part of the site, the viewer's own data times with an Update button, and a note app admins post on the page itself (`StatusNote`, one row, carries its time).

- **Judge a source by the age of its data, never by whether our copy succeeded.** In December 2026 zauth stopped fetching for ten days while `sync_rider_profiles` kept finishing cleanly. `checks.source_ages()` therefore reads `RiderProfile.sources[…].fetched_at` (when zauth read the source), and takes the **middle** rider, because Update moves one rider's time. Zwift, ZwiftPower and Zwift Racing each get a line; Zwift's covers only riders who linked their account. The profile cards show the same dates (`RiderProfile.source_dates`), not `fetched_at`, which is only when we copied the document.
- **A task recorded SUCCESSFUL may have fetched nothing** (rate limited, empty answer, no key): `checks._did_its_job` reads the return value. A new sync on the page needs its empty result recognised there.
- **`changed` in a sync's result counts riders whose watched numbers moved** (`gotta_bike_platform/change_counts.py`, both sides read from the database); `updated` is only the roster size. The page adds `changed` up over 24 hours.
- **Rides** and **Zwift data service** come from zauth's own counts (`zwift.client.get_service_status`, `GET /api/service/status`), and every member sees them, failed tasks included (Vincent's call 2026-12-24). A ride waiting over 2 hours, or 12 hours without a new one, is Late; the service is Failing when it does not answer, or when 3 or more tasks failed in the last hour and they outnumber the ones that worked. Deploy zauth first when that answer changes.
- **Sign-ins** are counted in `SignInEvent` (`sign_ins.py`): a time and an outcome, no user, swept by `clear_expired_sessions` after `SIGN_IN_EVENT_MAX_DAYS`. Turned away is not failed. A Cancel, a blocked account, an `/admin/` login and a callback without `state` are not counted. A failed write never costs anybody their sign-in. The public login help page gets one word from it (`public_sign_in_state`), no numbers.
- The checks are cached for a minute per process (`checks.CACHE_KEY`); clear it in tests. Guarded by `apps/site_status/tests.py`.

## Notification Badges

Sidebar/avatar badges are driven by context processors with short per-user caches. Source files: `apps/team/context_processors.py`, `apps/events/context_processors.py`. Both are registered in `TEMPLATES["OPTIONS"]["context_processors"]` in `gotta_bike_platform/settings.py`.

- `pending_verification_count` (team) — count of `RaceReadyRecord.status=PENDING` the current user can review (mirrors same-gender gate from `verification_records_view`). Sidebar badge on "Verification Records". **60 s** cache.
- `pending_availability_count` (events) — published `AvailabilityGrid`s in squads where the user is an active `MEMBER`, unanswered and not yet ended (`end_date` ≥ the user's local today, as on My Events). Drives the warning dot on the avatar and the count next to "My Events" in the user-menu dropdown. **60 s** cache.
- `expiring_verifications` (team) — the rider's OWN reminder (`templates/team/partials/_expiring_verification_banner.html`): a record about to expire, or a verification **their category needs** that expired in the last 30 days (`services.lapsed_requirements`, `EXPIRED_NOTICE_DAYS`; judged per requirement, so either weight answers for the other; the expired one leads, and the expiry DM still leaves lapsed records alone). `base.html` leaves it off the verification page, where it links. **A type whose renewal is awaiting review does not warn** (`services.renewal_pending_types`, shared with the expiry DM): a pending record answers its own type and, where the category accepts either weight, both weight types — but only when, verified, it would cover today and longer than the record covering that type now, so a forgotten duplicate never silences a warning. **360 s** cache, keyed by the rider's session stamp too (`note_own_records_changed`, set when they submit or delete their own record): the cache is per web worker and the session is not, so the next page reads afresh whichever worker serves it. A reviewer's decision reaches the banner within the cache window.
- `squad_expiring_verifications` (team) — for a captain or vice-captain of an opted-in squad, how many squad-mates cannot race or soon will not be able to. Gated on `team_member` as well, matching the modal behind it. The count is `squad_expiring_summary`'s `rider_count`, judged against each rider's REQUIRED verifications (see The Coverage Rule), so it agrees with Race Verified. **360 s** cache, and the modal is NOT cached — a captain can open it moments after the last rider renewed, which is why the partial has an `{% empty %}` line.
- **Closing a reminder for the day** (`apps/team/reminder_banners.py`, `team:hide_reminder`): both reminders are one slim line (44 px) with an X, because they sit above the page's scroller and never scroll away. Closing hides that one until the rider's next day in their own timezone, or until it has something new to say: the session keeps what it was about (`items`: verify types and expired requirements, or squad-mates' ids) and hides only a banner about nothing more. Session-scoped, so per browser. `own_reminder` / `squad_reminder` answer closed or not; the context processors apply the closing, after the cache.

All four gate on permission/auth before any DB call, then cache the count per user. New badges should follow this pattern (skip the query when the user can't act on it; cache short). Counts are never invalidated on write (TTL only); bump the key's `:vN` when a value's meaning changes. **Tests:** the default cache is a process-wide `LocMemCache` that pytest-django doesn't reset, and SQLite reuses rolled-back PKs, so a cached per-user value leaks into the next test's user — `cache.clear()` in a fixture (see `apps/team/test_expiring_verifications_context.py`).

## Strava Integration

`apps/club_strava/` - Strava club activity sync. Token refresh is automatic on 401 (tokens saved to Constance). Activity list at `/strava/`, manual sync at `/strava/sync/`. Constance settings: `STRAVA_CLUB_ID`, `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_ACCESS_TOKEN`, `STRAVA_REFRESH_TOKEN` (tokens auto-updated).

## Testing

Tests use **pytest + pytest-django**. Config lives in `[tool.pytest.ini_options]` in `pyproject.toml`; shared fixtures in the top-level `conftest.py`.

- Discovery: `tests.py`, `test_*.py`, `*_tests.py` under `apps/` and `gotta_bike_platform/`.
- Test DB is built from current model state via `--no-migrations` (migrations are **not** replayed). `--reuse-db` only matters on a Postgres `DATABASE_URL` (pass `--create-db` after a model change); the default SQLite test DB is in-memory and rebuilt every run.
- Why `--no-migrations`: it began as a workaround for `accounts/0013`/`0014` importing the live `User` model, fixed in `d5c3653` (`uv run pytest --migrations` now passes). It now only saves the replay time — and means the suite never runs migrations, hence the gotcha below. (The `pyproject.toml` comment and the TODO.md P0 item are stale.)
- **Gotcha — a green test run does not mean your local dev DB is migrated.** Because tests build their schema from model state (`--no-migrations`), a new migration you just created can pass every test while the running dev server still errors with `OperationalError: no such column ...`. After `makemigrations`, always run `uv run python manage.py migrate` before hitting the app locally. (Production/Railway applies migrations on deploy, so this is a local-only trap.)

### Shared fixtures (`conftest.py`)

All user fixtures depend on `db` and grant permissions via `User.permission_overrides`, so tests don't depend on Constance or Discord roles.

- `user_model` — the active User class
- `user` — plain user, no permissions
- `team_member` — `team_member` permission
- `app_admin` — `app_admin` + `team_member`
- `event_admin` — `event_admin` + `team_member`
- `superuser` — `is_superuser=True` (bypasses all checks)
- `membership_admin` — `membership_admin` + `team_member`
- `zp_team_rider_factory(zwid=, div=20, divw=0)` — a `ZPTeamRiders` row, for ZP-category variants
- `verification_factory(user, verify_type, status=, days_ago=, ...)` — a `RaceReadyRecord`
- `complete_profile` — a function, `complete_profile(user)`, filling every field `User.is_profile_complete` needs (zauth-verified, so it holds under the cutover flag). Events require a complete profile to sign up by default, so signup tests use it
- `auth_client` — `pytest-django`'s `client` force-logged-in as `team_member`
- `admin_authed_client` — `client` force-logged-in as `app_admin`

Add new permission fixtures in `conftest.py` following the same pattern (`_make_user(..., permissions={...})`). Use feature-local `conftest.py` files for app-specific fixtures (e.g. `healthy_sync` in `apps/rider_data/conftest.py`).

### Writing tests

- Tag DB-touching tests with `@pytest.mark.django_db` (built-in `db` fixture also works).
- Per-file ruff ignores: `**/tests.py` / `**/test_*.py` allow `assert`, missing module/function docstrings and naive datetimes, but **not** `DOC201`; `conftest.py` allows the docstring rules and `DOC201` but **not** `assert` (use `pytest.fail()`).
- For new tests, prefer the shared fixtures over rolling your own User in each test. If you need a variant (different gender, ZP category, etc.) build it from a fixture rather than calling `create_user` directly.
- Avoid making real HTTP calls — patch `httpx` clients (`apps/zwiftpower/zp_client.py`, `apps/zwiftracing/zr_client.py`, `apps/accounts/discord_service.py`, etc.) at the client boundary.
- One test needs `node` (already needed for the Tailwind build): `apps/team/test_evidence_photos.py` runs the verification form's inline script through `apps/team/test_data/picker_check.js`, and skips when `node` is not on the PATH.

### Running

```bash
uv run pytest                               # full suite
uv run pytest apps/events                   # one app
uv run pytest apps/accounts/tests.py::test_app_admin_has_app_admin_permission
uv run pytest -k permission                 # by keyword
uv run pytest --create-db                   # rebuild a Postgres test DB (SQLite's is in-memory)
```

## Code Style

Ruff configuration in `ruff.toml`:

- Python 3.14 target, pinned in `.python-version` (production's `python3.14-alpine` image takes each new 3.14 patch on deploy). **3.15 waits on pi-heif**, which has no 3.15 wheel yet (1.4.0): uv would build it from source, which needs libheif, and HEIC evidence photos depend on it. Everything else passed the suite on 3.15.2 (2026-11-07). uv 0.13+ defaults to 3.15 when it creates an environment, so the pin matters. To move: a pi-heif release with cp315 wheels, then the pin, the Dockerfile tag, `requires-python` and ruff's `target-version`
- Line length: 120
- Enforces: Django (DJ), security (S), docstrings (D), isort (I), bugbear (B), and more
- Docstrings required (Google style, D212 format)

New Django apps should be created in `apps/` with config name `apps.<appname>`. Every model needs a retention policy — see Personal Data & GDPR.

When handling API responses that may contain `None` values for string fields, use `value or ""` pattern (not
`.get("key", "")` which returns `None` if key exists with `None` value).

## Personal Data & GDPR

The repo is **public** — never commit real rider data, much of which concerns people who never signed up (ZwiftPower/ZwiftRacing rows and their `Historical*` shadows, `RiderProfile`). Sensitive here: heart rate, verification media, birth year, emergency contacts. Weight, height, power and gender are not sensitive: a Zwift racing team runs on them (Vincent's call, 2026-11-11).

- **Every new model declares `retention = RetentionPolicy.keep|cascade|strip|delete("<why, over 30 chars>")`** (`gotta_bike_platform/retention.py`; `strip`/`delete` also take `anchor=` and a Constance `setting=`). `gotta_bike_platform/test_retention_policy.py` fails otherwise — it lives outside `apps/`, so `pytest apps/<app>` won't catch it — and its `UNCLASSIFIED` list may only shrink. A timed policy's task must be `scheduled=True` in `task_registry.py` (nothing tests that).
- **Retention windows** are Constance `*_DAYS` settings in the `Compliance` fieldset (see Dynamic Settings).
- **New personal data must be erasable**: `CASCADE` from `User`, handled in `apps/accounts/services.py:delete_user_account` (anything keyed by `discord_id`/`zwid`, or behind `SET_NULL`), or listed as kept in `_deletion_effects.html`.
- **Minimise what leaves the database.** Logfire gets ids (`user_id`, `discord_id`, `zwid`) — never names, email, birth year or free text. Discord posts and task kwargs carry ids, labels and links, not values. No new third-party script, pixel or CDN in `base.html` without consent handling.
- **Exports**: gate no wider than the page showing those rows, log `user_id` and the row count, and pass rider-chosen text through `gotta_bike_platform/csv_utils.csv_safe`; a new personal column re-opens the question of who may export. Public profiles: see Public User Profiles.
- **Standing instruction:** whenever you touch personal data, look for GDPR improvements — retention, erasure gaps, over-logging, over-broad exports, third-party sharing, consent, transparency, subject access. **Report** each to the user with file:line evidence and a suggested fix rather than silently implementing it: deletions and sweeps are one-way, and several are open policy decisions. (TODO.md "Privacy & Data Protection" tracks some, but is partly stale.)

## Observability (Logfire)

The application uses [Logfire](https://logfire.pydantic.dev/) for observability, logging, and monitoring.

Configured in `settings.py` (top: `logfire.configure()`, end: `instrument_django()`/`instrument_httpx()`).
Env vars: `LOGFIRE_TOKEN` (optional), `LOGFIRE_ENVIRONMENT`. Usage: `import logfire` then `logfire.info/warning/error("msg", key=val)`.

### Logging Requirements

Add logfire logging for: API calls, error handlers, auth/permission checks, background tasks, data operations, form submissions. Never silently catch exceptions — always `logfire.error("msg", error=str(e))`. Use `logfire.span()` for multi-step operations. Include context: `user_id`, `discord_id`, `zwid` — ids only, never names, email, birth year or free text (see Personal Data & GDPR).

Levels: `error` (failures/exceptions), `warning` (rate limits/fallbacks), `info` (operations/actions), `debug` (counts/diagnostics).

**Two ways a URL leaks past the kwargs.** `instrument_httpx()` records every request URL as a span attribute, so fetching a page whose URL is itself personal data (a rider's YouTube channel) leaks it through tracing even when no kwarg carries it — wrap that one request in `logfire.suppress_instrumentation()`. And httpx quotes the failing URL in its own exception message, so the usual `error=str(e)` on an `httpx.HTTPError` re-leaks it — log `status_code` (off `HTTPStatusError.response`) or `type(e).__name__` instead. `apps/accounts/utils.py:extract_youtube_channel_id` does both, logging `apps/accounts/utils.py:youtube_url_form` (`handle` / `channel` / `c` / `user` / `non_youtube` / `other`) so a failure is still triageable; guarded by `apps/accounts/test_youtube_logging_privacy.py`.

## Guild Member Sync

Syncs Discord guild members with Django to track membership status.

`GuildMember` model (`apps/accounts/models.py`) stores Discord member data with OneToOne link to User (matched by `discord_id`).

**Sync drivers** (both go through `apps/accounts/services.py:apply_guild_member_sync`, which owns the upsert/depart logic):

- **Primary, and the only one that decides who has left**: `sync_guild_members` background task (`apps/accounts/tasks.py`) calls Discord's REST API directly via `apps/accounts/services.py:fetch_guild_members_from_discord` (paginated, 429-aware; raises rather than return a list cut short by a page without a cursor) and passes `authoritative=True`. Scheduled by the in-process APScheduler — cadence is `SCHEDULER_SYNC_GUILD_MEMBERS_HOURS` Constance setting (default 6h). Also triggerable manually from `/site/config/background_tasks/`.
- **Fallback**: `POST /api/dbot/sync_guild_members` — Discord-bot push, same normalized payload, `authoritative=False`. It only upserts the members it lists (clearing the stamp of any who are back); it **never** stamps a departure or records an unseen account, because it is built from the bot's gateway cache, which can be missing member chunks after a restart. Its response keeps its old keys (`left` is always 0, `departures_refused` always empty) and adds `departures_evaluated: false` and `rejoin_deferred`. It reads an optional top-level `observed_at` (when the bot read the list): missing or unreadable means now, a future value is clamped to now.

**Leave report (not a sync; how most departures now land)**: the bot's member-remove event calls `POST /api/dbot/member_left/{discord_id}` → `apps/accounts/services.py:record_member_departure`, one member at a time, so no mass-departure check applies. An active row is stamped with a conditional update (`date_left` null) and gets the member-left ticket. A departed row stays departed (`already_departed`, no ticket) but its stamp is **moved up to now** (`date_left < now`, tried before the null update): a member who left, came back without signing in and left again would otherwise lose the second departure to a sync whose list was read in between, and a "never seen" row the bot saw leave becomes a real departure. With no row, one is created from the body (blank when absent) and stamped with `date_left` **strictly after** `date_created`, so it is never labelled "never seen" (the bot watched them leave); it gets a ticket only when some `User` holds the `discord_id` (join-and-leave churn would flood the queue otherwise). The created row is linked to a user only when exactly one `User` holds the `discord_id` and that user has no `GuildMember` row yet (the unseen-account rule). Logfire gets ids only. Guarded by `apps/accounts/test_member_leave_hook.py`

**A list older than a stamp never clears it.** In `apply_guild_member_sync`, a listed row that is departed is only cleared ("rejoined") when `date_left < observed_at`; otherwise the stamp stays and is counted in `rejoin_deferred` — the bot saw them leave after the list was read. The REST task passes the `observed_at` it took before the fetch; the bot push passes its own. The upsert saves with `update_fields` that never include `date_left`, and the clear is a conditional update, so a report landing mid-sync is not overwritten either. `clear_departure` (a Discord login that passes the live check) still clears unconditionally.

When a previously-active member is missing from an authoritative list, `date_left` is stamped and `apps/tickets/services.py:create_member_left_ticket` files a low-priority Membership ticket (idempotent while a non-closed ticket exists for that member). See the `tickets` app section. The stamp also ends that rider's session on their next request and disables their API keys (see Authentication); a later Discord login that passes the live guild check clears it again (`clear_departure`, which also stamps `date_modified`). A row whose `date_modified` is at or after `observed_at` (taken before the fetch) is not stamped — that rider rejoined and signed in while the list was read — and is counted in `departures_deferred` for the next run.

Because a stamp now cuts access, `apply_guild_member_sync` does not trust a short list:

- **An empty list never stamps departures**, and neither does one that would stamp more than `MASS_DEPARTURE_FLOOR` (10) rows **and** `MASS_DEPARTURE_SHARE` (5%) of the active ones at once — a broken page, a Discord hiccup. It still upserts what it received, logs `logfire.error`, and returns `departures_refused` (`empty_member_list` / `mass_departure`) with `departures_skipped`. A real purge is confirmed by running `sync_guild_members` from `/site/config/background_tasks/` with **Accept a mass departure** ticked (`allow_mass_departure`; never applies to an empty list).
- **A list that passes also records every Discord-linked account it has never included** (`_record_unseen_accounts`): a departed row with no ticket, linked to the user only if they have no other row and nobody else shares the `discord_id`. Accounts created or signed in at or after `observed_at` are skipped — their login's live guild check is newer. **This sweep has its own limit**: the same floor/share, measured against the number of Discord-linked accounts (a sparse `GuildMember` table — fresh or restored DB, rows deleted in the admin — would make the active count meaningless), refused on an empty list, and lifted by the same confirmation. A refusal returns `unseen_refused` / `unseen_skipped`. The first run after this shipped records every such existing account, so if there are more than the limit it is refused and needs the confirmation.
- **A refusal is visible.** Either refusal opens one high-priority Membership ticket titled "Guild member sync is holding back sign-outs" (`open_sync_refusal_ticket`; refreshed with the latest counts while it is open, a new one once it is closed) that states the counts and the Run Now step, and the task raises `GuildSyncRefusedError` *after* the upserts are committed (the worker runs tasks outside a transaction), so the run shows **Failed** on the Run Now page. Until someone acts, nobody who leaves is signed out.
- **Unseen rows are not departures.** `_record_unseen_accounts` creates them with `date_left` copied from `date_created`; `services.never_seen_in_guild()` / `annotate_never_seen()` match that marker (a real departure is always stamped later than the row was created, and a never-seen row that is later listed and then leaves becomes a real departure). Discord Review, its CSV and the admin comparison view (`/admin/accounts/guildmember/comparison/`) label them **Never seen in the server**; the comparison view matches departed rows to accounts by `discord_id`, as the access rule does, so unlinked rows (shared id, account already linked to an older row) are still listed. Guarded by `apps/accounts/test_guild_sync_safety.py`

**Sync health** (`guild_member_sync_status` task): `last_sync` / `hours_since_sync` come from the last `sync_guild_members` run that finished `SUCCESSFUL` with `status: ok` (`DBTaskResult`), **not** from `GuildMember.date_modified`. Leave reports and Discord logins bump that column on their own, so it would look fresh while the backstop sync had stopped; it is reported separately as `last_member_change`.

**Important**: Only affects Discord OAuth users — regular Django accounts without `discord_id` are not modified.

### Discord Review Page

Admin page at `/team/discord-review/` (requires `membership_admin`). Lists GuildMember records with search, role filters (include/exclude), date range, sortable columns, and a status filter (Active / Left / Never seen in the server — "Left" excludes never-seen rows). See `discord_review_view` in `apps/team/views.py`; the CSV export shares `_get_filtered_guild_members`.

## Race Ready Verification

Users can achieve "Race Ready" status by completing verification requirements. This status gates participation in
official team races.

### Terminology

"Race Verified" and "Race Ready" have the same meaning and are used interchangeably. The UI/UX uses "Race Verified"
while the backend code uses "Race Ready" (e.g., `is_race_ready`, `RaceReadyRecord`, `RACE_READY_ROLE_ID`).

### Requirements

`User.is_race_ready` is a **cached BooleanField** (not a property). The live calculation lives in
`User.calculate_race_ready()` and uses `CATEGORY_REQUIREMENTS`. The cache is updated by:
- `User.refresh_race_ready()` — call after any change that affects a user's verification state
- `refresh_all_race_ready` scheduled task — periodic full sweep, also handles expiration

There is no Django signal — code paths that mutate `RaceReadyRecord` must call `refresh_race_ready()` themselves.
It returns `(is_race_ready, is_extra_verified)` — unpack it, as `apps/team/services.py:delete_verification_records` does.

### Category-Based Verification Types

The verification types **required** for race ready depend on the user's ZwiftPower category (`div` for male, `divw` for
female). Configured via `CATEGORY_REQUIREMENTS` Constance setting:

```json
{"5": ["weight_full", "height", "power"], "10": ["weight_full", "height"], ...}
```

| ZP Div | Category | Required Types                 |
|--------|----------|--------------------------------|
| 5      | A+       | weight_full, height, power     |
| 10-30  | A-C      | weight_full, height            |
| 40-50  | D-E      | weight_full **or** weight_light, height |
| (none) | -        | weight_light, height (default) |

When a category lists both weight types, either satisfies; every other listed type is required (`User.calculate_race_ready()`).
Constance serves a stored row over a changed default, so read `config.CATEGORY_REQUIREMENTS`, not settings.py, for the effective rule.

`get_user_required_verification_types(user)` (`apps/team/services.py`) returns the required types — used by `User.calculate_race_ready()`
and the `/user/verification/` summary. It is a one-user wrapper around `required_types_bulk(users)`, which resolves a whole batch in
at most two queries (one `ZPTeamRiders` lookup on the riders' zwids, one `CATEGORY_REQUIREMENTS` read, both skipped when nothing
needs them). Every "we do not know" case falls back to `DEFAULT_VERIFICATION_TYPES`: no zwid, no `ZPTeamRiders` row, a falsy
category (`div`/`divw` both default to `0`, so a row with no division is indistinguishable from no row — in particular a female
rider with `divw=0` gets the default, not her `div`), a category the config omits, an empty list, or a config that cannot be read
(logged, never raised — a config that is valid JSON but not an object degrades to the default rather than 500ing every page).
`get_user_verification_types(user)` is the wider list a rider may submit (required types, `power` always, and `weight_light` once a
`weight_full` is verified) — it fills the submission form.

### The Coverage Rule (every expiring / lapsed / missing warning)

**One helper owns "is this rider covered, when does it lapse, and which requirement binds": `apps/team/services.py:verification_coverage_bulk(users)`.**
It is the race-ready rule applied to an expiry question: `VerificationCoverage.covered_now` is `User.calculate_race_ready()`
recomputed from batched data, and the tests assert that equality per case (`apps/team/test_verification_coverage_rule.py`). Note it
agrees with that **live** rule, not with the **badge** — the badge renders the cached `User.is_race_ready`, so a warning can still
contradict it for up to `SCHEDULER_REFRESH_ALL_RACE_READY_HOURS` after a record lapses on its own (closing that means refreshing the
cache on expiry, not on a sweep). The rule:

- Required types are **category-derived** (above). `requirements_for(types)` turns them into **requirements** — a requirement is a
  *set* of verify_types satisfied by ANY member. The weight OR rule lives there and nowhere else: both weight types listed (40/50)
  collapse into one requirement labelled "Weight"; one listed means that one is demanded.
- A type's coverage is its **longest-lived** verified record. `days == None` means **never expires** (validity `0`, or a verified
  record with no `record_date`) and ranks **above every finite value** — never "unknown", never "expired". A never-expiring
  requirement does not bound the days.
- Three states, worst first: **missing** (`"none"` — no record of any type in a requirement, which subsumes "holds nothing at all";
  `holds_any` tells them apart), **lapsed** (the requirement's best record is past expiry), **expiring** (inside
  `max(EXPIRE_WARNING_DAYS)`); otherwise `"ok"`. A record of a type the rider's category does not require is **not** a state.
- Cost is constant per call: the records query, at most one `ZPTeamRiders` query, and every Constance read hoisted above the loop.
  Measured for the captain banner: **8 queries when no member has a zwid, 10 when they do, flat in both the number of riders and
  the number of squads.** Never call `get_user_required_verification_types` per rider in a loop, and never let
  `RaceReadyRecord.days_remaining` run inside one — it reads all four `*_DAYS` windows on **every** access and Constance has no
  cache backend here, so each is a real SELECT. Read the windows once with `verify_type_validity_days()` and turn a record into
  days with `record_days_left(record, windows, today)`; both are public for exactly that.
- Only the four columns the rule needs are selected (`.only("id", "user_id", "verify_type", "record_date", "status")`) — the rest
  of the row is other riders' weight, height, FTP, evidence path and reviewer notes, and this runs on a captain's every render.

Consumers: `squad_expiring_summary` (the captain banner and its modal) goes through it wholesale. The rider's own banner
(`expiring_verifications`) and the DM task (`warn_expiring_verifications`) warn per verify_type and take only the cross-type half,
`superseded_weight_types` — a weight record whose either-weight requirement the *other* weight covers for longer stops warning,
exactly as `covering_records_by_type` already suppresses a renewed record of the same type. Both also leave out a type
whose renewal is awaiting review (`renewal_pending_types`; the rule is under Notification Badges), and the DM task does not
stamp the warning it skipped, so it catches up after a rejection. The captain's list does not: a rider still waiting cannot
race once the old record lapses. They deliberately still warn about a
type the category does not require (a `power` record, a `weight_full` held by a rider with no category): it is evidence the rider
chose to hold, it feeds Extra Verified, and silencing it is a policy change, not a fix. `verification_days_bulk` (the events
Eligibility table) shares only the required-types lookup — its docstring lists the three ways it still diverges, and fixing those
changes what that table's columns mean.

### Verification Form

The `/user/verification/` page displays a Markdown message from `VERIFICATION_FORM_MESSAGE` (Constance setting) below the card title, rendered via `render_markdown` template filter.

### Evidence Files

`RaceReadyRecordForm.clean_media_file` hands every upload to `apps/team/evidence_media.py` (the only way a file reaches a record):

- **The file kind must match the evidence type** — enforced by the form (`FILE_KIND_BY_MEDIA_TYPE`): Photo takes an image, Video a video, Link either. Other takes no file, which is `RaceReadyRecord.clean()`'s rule. The page narrows the picker's `accept` per kind and checks a chosen file before upload; the kind and RAW messages come from `data-*` attributes filled with the validator's own strings, while its size and not-allowed texts are the script's own. The script's `extensionOf` copies `evidence_media.extension()` (`PurePath.suffix`, leading dots ignored). Guarded by a node stub-DOM test (`apps/team/test_data/picker_check.js`), skipped where `node` is missing
- **Every photo is decoded by its content and written out again** before it is stored: HEIC/HEIF becomes JPEG; JPEG (own quantisation tables and subsampling), PNG (gamma/chromaticity chunks carried when there is no ICC) and GIF/APNG keep their format, whatever the name says. Animations are rebuilt frame by frame (timing and looping kept, repeated frames folded with capped delays, an APNG's fallback image dropped, GIF frames clipped to the declared screen as browsers do, GIF disposal chosen per frame so one see-through pixel does not make every frame be written in full). Only an EXIF allowlist survives — camera make/model, capture times, orientation (JPEG/PNG only; HEIC arrives upright), colour space — read from the file's real EXIF block, never from what Pillow infers out of XMP. The ICC profile keeps only its colour tags (`_clean_icc`): the declared length, header and tag table survive, everything else — dropped tags (Apple's `mmod` carries a display serial, and macOS tags screenshots with it), gaps, trailing bytes, reserved header bytes — is cut or zeroed; a kept `desc` still says whatever its maker wrote, and an unparseable profile is dropped. GPS, XMP, comments, thumbnails, maker notes and an MPO's second image (iPhone HDR gain map) are dropped; the form tells riders so. Existing files were never reprocessed
- **Decoding happens in the request, so it is bounded before anything is decoded**: `EVIDENCE_MAX_PIXELS` (65 MP) for JPEG/PNG, `HEIF_MAX_PIXELS` (50 MP; HEIC takes ~10 MB/MP to decode against JPEG's ~4) and `COSTLY_DECODE_MAX_PIXELS` (24 MP) for what costs 2-3x and phones do not write — HEIC with transparency or high-bit grey, progressive JPEG. Animations have `MAX_ANIMATION_PIXELS` (24 MP across all frames) and `MAX_ANIMATION_FRAMES` (1000); a GIF's frames are measured by walking its bytes (`_gif_canvas_sizes`) **before Pillow opens it**, because Pillow grows the canvas and allocates while seeking — a 100-byte GIF asked for gigabytes. The rebuilt file must fit `MAX_MEDIA_UPLOAD_MB` too (the form passes it as `max_bytes`, so a settings error is never reported as a bad photo). No `warnings.catch_warnings()` — it swaps process-wide state that concurrent requests trample. Measured peaks per request thread: ~250 MB for the largest JPEG/PNG, ~480 MB for a 48 MP iPhone HEIC (libheif's own decode), ~340 MB for the largest animation
- **HEIC is read with `pi-heif`** (decode-only; no GPL x265), called directly and **deliberately not registered as a Pillow plugin**: registered, every `ImageField` (logos, kit icons) would accept HEIC that Chrome/Firefox/Edge cannot draw. Its buffer is wrapped with `Image.frombuffer` rather than `to_pillow()` (which copies twice). **That buffer is a memoryview with no owner, freed with the `HeifFile`**: Pillow maps RGBA, L and 16-bit grey straight onto it, so the file object must outlive every image reading it — it is dropped early only when Pillow copied (`image.readonly` false). Guarded by `test_the_decoded_heic_outlives_every_picture_that_reads_it`. pi-heif cannot write HEIC, so the test fixtures in `apps/team/test_data/evidence/` are committed synthetic files (regeneration recipe in its README)
- **Videos are stored as sent**, but with the Content-Type their extension implies (`VIDEO_CONTENT_TYPES`) — django-storages otherwise stores the browser's claim. Their own location metadata is **not** removed
- **`.dng` (iPhone ProRAW) is refused with advice**, before any upload finishes. Browsers cannot show it and the Alpine image has no raw decoder
- A refused file or link does not also get `RaceReadyRecord.clean()`'s "provide a file or a URL" error: the form's `_post_clean` drops that one (`NO_EVIDENCE_CODE`) when `media_file` or `url` already has its own
- iOS sends Photos-library picks as JPEG whatever `accept` says (WebKit's picker runs in Compatible mode); HEIC or DNG arrives when a rider picks Options → Format → Current, or uses Files or a desktop browser. On this path Logfire gets file extensions, formats, sizes, whether GPS was present and error *codes* — `submit_race_ready` logs `form_errors` as codes because a message can quote the file name

### Verification Emojis

Custom emoji/icon images for verification status are stored on `SiteSettings` (not Constance, since they're file uploads):

- `not_verified_emoji` - Shown for not-verified status
- `verified_emoji` - Shown for verified status
- `extra_verified_emoji` - Shown for extra-verified status

Managed via `/site/config/` "Site Images" section or Django admin. Accessible in templates via `site_settings.not_verified_emoji` etc.

When uploaded, these emojis replace the default colored badges/SVGs for race verified status across all templates:
- `base.html` - Header status text and user dropdown menu
- `accounts/verification.html` - Verification page title icon
- `accounts/public_profile.html` - Public profile Race Verified row
- `team/roster.html` - Roster Race Verified column
- `events/event_detail.html` - Signup list and squad member list
- `events/event_form.html` - Event edit signup list

Falls back to original badges/SVGs when no emoji image is uploaded.

### Verification Flow

1. User submits a `RaceReadyRecord` (weight, height, or power photo) via the web app
2. Record includes `record_date` (date of the evidence) and optional `same_gender` flag (requires same-gender reviewer)
3. Record starts in `pending` status
4. Users with `approve_verification` permission review and verify/reject records; reviewers can edit `record_date` before acting. **A record submitted as Other ("Admin review") is opened, and decided, only by a reviewer who is also `app_admin`, or a superuser**: everyone else sees its row marked "Admins only", with no link, and is turned back from its page. One rule in `apps/team/services.py` (`ADMIN_REVIEW`, `blocks_opening=True`, beside same-gender; Power blocks only the decision), read by the list, the review page, the media endpoint and the badge. Guarded by `apps/team/test_verification_review_requirements.py`
5. Users with `performance_verification_team` or `app_admin` permission can change the status of or delete any verification record (any status)
6. Verified records expire based on `record_date` (not submission date) and Constance settings:
   - `WEIGHT_FULL_DAYS` (default: 120 days)
   - `WEIGHT_LIGHT_DAYS` (default: 30 days)
   - `HEIGHT_VERIFICATION_DAYS` (default: 0 = never expires)
   - `POWER_VERIFICATION_DAYS` (default: 365 days)
   - `EXPIRE_WARNING_DAYS` (JSON list, default `[15, 7, 3, 1]`) — `warn_expiring_verifications` (`apps/team/tasks.py`; registered in `task_registry.py` with `days=None` so it reads this setting) DMs the most urgent threshold a record has crossed but not yet been warned about: `last_warned_threshold` makes a missed run catch up, `last_warned_at` caps it at one DM per record per day. Only each type's covering record counts, and `discord_dm_opt_out` riders are skipped. A record whose renewal is awaiting review is skipped too (`skipped_renewal_pending`, the banner's `renewal_pending_types` rule) without being stamped as warned, so a rejection lets the next run catch up. Also manually triggerable from `/site/config/background_tasks/`.
7. `RaceReadyRecord.days_remaining` property returns days until expiration (or None)

### Race Ready Role Assignment

The platform sets the `RACE_READY_ROLE_ID` role itself through `discord_service`: `sync_race_ready_roles` (`apps/accounts/tasks.py`, every `SCHEDULER_SYNC_RACE_READY_ROLES_HOURS`, default 6h) adds or removes it for every Discord-linked user from the cached `is_race_ready`, judged against the stored `User.discord_roles`; `notify_race_ready_change` (`apps/team/tasks.py`) does it right after a review or a rider's self-delete. The bot also adds or removes it from `/my_profile` and `/sync_user_roles` responses. `RACE_READY_ROLE_ID=0` disables all of these. Roster at `/team/roster/` shows race ready status.

## Membership Registration

New member registration workflow integrated with Discord.

### Terminology

The codebase uses "Application" in model/URL names (e.g., `MembershipApplication`, `/team/applications/`) but the
user-facing terminology should be "Registration" or "Membership Registration". This applies to:
- UI labels and headings
- Documentation
- User communications

### Workflow

1. User submits modal in Discord (`join_the_coalition` cog)
2. Bot POSTs to API, creates `MembershipApplication` record
3. User receives DM with UUID link to complete registration
4. User fills out required fields (name, agreements, profile info)
5. Membership admin reviews and approves/rejects
6. Approval does **not** gate login — any member of the `GUILD_ID` server with a verified Discord email who isn't blocked can sign in. Approval locks the registration against edits, posts a status notification, and lets the rider import it onto their profile (`/user/profile/import/<uuid>/` — blank fields only, plus the registration's Zwift link, see the `zwift` app bullet); page access still comes from the `team_member` Discord role

### MembershipApplication Model (`apps/team/models.py`)

**Status Choices:**

| Status | Description |
|--------|-------------|
| `pending` | Awaiting review |
| `in_progress` | Admin is reviewing |
| `approved` | Registration approved |
| `rejected` | Registration rejected |

**Key Fields:**

- `id` - UUID primary key for secure, unguessable URLs
- `discord_id` - Discord user ID (unique)
- `discord_username`, `server_nickname` - Discord names
- `first_name`, `last_name` - Registrant's name
- `agree_privacy`, `agree_tos` - Agreement flags
- `zwift_id`, `country`, `timezone`, `birth_year`, `gender` - Profile fields
- `trainer`, `power_meter`, `dual_recording` - Equipment fields
- `admin_notes`, `status`, `modified_by` - Admin fields

**Properties:**

- `is_complete` - True if required fields are filled
- `is_editable` - True if registrant can still edit (not approved/rejected)
- `is_actionable` - True if admin can approve/reject

### API Endpoints

- `POST /api/dbot/membership_application` - Create registration (returns existing if discord_id exists)
- `GET /api/dbot/membership_application/{discord_id}` - Get registration by Discord ID

### Permissions

Users with `membership_admin` permission can:
- View all registrations at `/team/applications/`
- Review and update registration status
- Add admin notes

Configure `PERM_MEMBERSHIP_ADMIN_ROLES` in Constance with Discord role IDs.

### Discord Notifications

Registration updates posted to `REGISTRATION_UPDATES_CHANNEL_ID` (set to `0` to disable). Events: applicant update (only if a field changed), status change, admin notes (only if the status didn't also change). New registrations are deliberately **not** announced. Background task `notify_application_update()` in `apps/team/tasks.py` — enqueued async, skips gracefully if not configured.
