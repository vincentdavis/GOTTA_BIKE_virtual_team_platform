# Permissions

Permissions are granted via Discord roles configured in Django admin (Constance settings).

## Permission Check Order

The system checks permissions in this order:

1. **Superusers** - Always have all permissions
2. **Manual overrides** - Explicit grant/revoke in `User.permission_overrides`
3. **Discord roles** - Matched against Constance permission settings
4. **Legacy app roles** - Backward compatibility via `User.roles`

## Available Permissions

| Permission | Description |
|------------|-------------|
| `app_admin` | Full application admin |
| `team_captain` | Team captain role |
| `vice_captain` | Vice captain role |
| `link_admin` | Can create, edit and delete team links |
| `membership_admin` | Membership management |
| `racing_admin` | Racing management |
| `team_member` | Required for most pages; without it users can only see index and their profile |
| `race_ready` | Race ready status |
| `approve_verification` | Can approve/reject verification records |
| `performance_verification_team` | Performance verification team member; can view media on reviewed records, change status of any record, and delete any verification record |
| `data_connection` | Access to Google Sheets data exports |
| `pages_admin` | Can create and manage CMS pages |
| `event_admin` | Create, edit, and manage events, squads, and signups |
| `assign_roles` | Manage Discord role setup and assign/unassign Discord roles on events; event head captain role holders also get this ability per-event |

## Configuration

Configure permission mappings in Django admin at `/admin/constance/config/` under "Permission Mappings":

| Setting | Description |
|---------|-------------|
| `PERM_APP_ADMIN_ROLES` | Discord role IDs that grant app admin |
| `PERM_TEAM_CAPTAIN_ROLES` | Discord role IDs that grant team captain |
| `PERM_VICE_CAPTAIN_ROLES` | Discord role IDs that grant vice captain |
| `PERM_LINK_ADMIN_ROLES` | Discord role IDs that grant link admin |
| `PERM_MEMBERSHIP_ADMIN_ROLES` | Discord role IDs that grant membership admin |
| `PERM_RACING_ADMIN_ROLES` | Discord role IDs that grant racing admin |
| `PERM_TEAM_MEMBER_ROLES` | Discord role IDs for team members |
| `PERM_RACE_READY_ROLES` | Discord role IDs for race ready status |
| `PERM_APPROVE_VERIFICATION_ROLES` | Discord role IDs that can approve/reject verification records |
| `PERM_PERFORMANCE_VERIFICATION_TEAM_ROLES` | Discord role IDs for performance verification team |
| `PERM_DATA_CONNECTION_ROLES` | Discord role IDs that can access data exports |
| `PERM_PAGES_ADMIN_ROLES` | Discord role IDs that can manage CMS pages |
| `PERM_EVENT_ADMIN_ROLES` | Discord role IDs that can manage events, squads, and signups |
| `PERM_ASSIGN_ROLES` | Discord role IDs that can manage Discord role setup and assign/unassign roles on events |

**Format**: JSON array of Discord role IDs, e.g., `["1234567890123456789", "9876543210987654321"]`

## Usage in Views

### Using the Decorator

```python
from django.contrib.auth.decorators import login_required
from apps.accounts.decorators import discord_permission_required

# Single permission
@login_required
@discord_permission_required("team_captain")
def verify_record(request):
    ...

# Multiple permissions (OR logic - user needs ANY)
@login_required
@discord_permission_required(["team_captain", "vice_captain"])
def view_records(request):
    ...
```

**Note**: The decorator raises `PermissionDenied` (403) for authenticated users who lack permission, rather than redirecting to login. This prevents redirect loops. A custom `templates/403.html` provides a user-friendly error page.

### Using User Methods

```python
# Check permission directly
if request.user.has_permission("team_captain"):
    ...

# Property shortcuts
if request.user.is_team_captain:
    ...

if request.user.is_app_admin:
    ...
```

## Captain-or-Admin Pattern (per-squad / per-event)

Some features expand the gate beyond a single permission to also include squad captains, vice-captains, and Discord
captain-role holders for the relevant squad or event. These helpers live in `apps/events/views.py`:

- `_can_manage_squad_availability(user, squad)` — manage availability grids, build scheduled races, create Discord
  threads. Allows `event_admin`, superusers, the squad's captain/vice-captain, holders of `Squad.discord_captain_role`,
  and holders of the parent `Event.head_captain_role_id`. They can also add a race's Directeurs Sportifs (DS). Only
  current team members can be one (`team_member` permission, Discord linked, still in the Discord server), because a
  DS is given the squad's Discord role. The rule is `can_be_ds()` in `apps/events/ds_service.py`. A DS may hold the
  role until their race is over, so the Discord access checks don't flag them (`squad_roles.earners()`). If they are
  without it, the race card says so and offers **Give role**. The daily `remove_expired_ds_roles` task takes the role
  back after their last race.
- `_can_view_v_report(user, event)` — view the V Report for an event. Allows `event_admin`, superusers, captains/
  vice-captains of any squad in the event, and holders of `Event.head_captain_role_id`.
- `_can_manage_event_roles(user, event)` — manage Discord role setup for an event. Allows `assign_roles` permission
  holders and holders of `Event.head_captain_role_id`.

When adding a new feature scoped to a single squad/event, prefer extending or copying these helpers rather than
introducing a new global permission.

## Page Editors (per-page)

A page admin (`pages_admin`, `app_admin` or a superuser) can pick one or more Discord roles under **Editors** on a
page's form. They are stored on `Page.editor_role_ids`, and the rules live in `apps/cms/permissions.py`:

- `can_edit_page(user, page)`: page admins, and holders of any of the page's editor roles. They see an **Edit page**
  button on the page, and can open it while it is a draft or limited to team members.
- `can_manage_pages(user)`: page admins only. Creating and deleting pages, the page list, and each page's address,
  status, navigation, access and editors.

An editor's form (`PageContentForm`) has only the title, content, hero, cards and accordions, so a page setting posted
by an editor is ignored.

## Manual Permission Overrides

Set in Django admin User edit page under "Permissions" fieldset:

```json
{"team_captain": true}   // Grant without Discord role
{"team_captain": false}  // Revoke despite Discord role
```

## Keeping Roles in Sync

Discord roles are synced to the User model via:

1. **User command**: `/sync_my_roles` - User syncs their own roles
2. **Admin command**: `/sync_roles` - Admin syncs all guild roles
3. **API endpoint**: `POST /api/dbot/sync_user_roles/{discord_id}` - Called by Discord bot
4. **Automatic**: Role sync cog syncs on role changes and periodically

The user's `discord_roles` field stores `{role_id: role_name}` mapping from Discord.

## Troubleshooting

### User has the Discord role but no permission

1. Check that the role ID is in the correct `PERM_*_ROLES` setting
2. Ensure the user has synced their roles (`/sync_my_roles`)
3. Check for manual overrides that might revoke the permission

### Permission check returns 403

1. Verify the user is authenticated
2. Check they have one of the required permissions
3. For `team_member` permission, ensure they have a team member Discord role
