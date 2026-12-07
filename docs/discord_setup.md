# Discord setup for the personal tracker

Task 3 was validated offline. No live guild configuration, command synchronization, bot invitation
or deployment has been performed. Follow these steps yourself after approving live setup.

## Channels and IDs

Create three ordinary server text channels named `sde2-india`, `sde2-london-dublin` and `sde2-remote`.
Names are labels for people; the bot routes by configured IDs. Optionally create a private control
channel for administration and a status channel for operational notices. They must be separate
from the three regional destinations; control and status may share one operational channel.

In Discord desktop settings, enable Developer Mode under Advanced (or the Developer section if
your client labels it there). Right-click your server, each channel and your user to copy their IDs.
Discord documents the current ID-copying flow in its [official support guide](https://support.discord.com/hc/en-us/articles/206346498-Where-can-I-find-my-User-Server-Message-ID).

Copy `.env.example` to the ignored local `.env` and fill these entries without committing secrets:

```text
DISCORD_TOKEN=<bot token, kept private>
DATABASE_URL=<dedicated jobbot PostgreSQL connection, kept private>
DISCORD_GUILD_ID=<your server ID>
DISCORD_INDIA_CHANNEL_ID=<India text-channel ID>
DISCORD_LONDON_DUBLIN_CHANNEL_ID=<London/Dublin text-channel ID>
DISCORD_REMOTE_CHANNEL_ID=<remote India text-channel ID>
DISCORD_CONTROL_CHANNEL_ID=<optional control text-channel ID>
DISCORD_STATUS_CHANNEL_ID=<optional operational text-channel ID>
DISCORD_ADMIN_USER_IDS=<your user ID, optionally other explicitly trusted user IDs>
POLL_INTERVAL_MINUTES=60
SYNC_COMMANDS=0
```

IDs are positive numbers. Do not paste names or invite links into ID settings. Duplicate regional
IDs or overlap with operational channels are rejected. Production startup reports missing guild or
regional IDs and fails instead of choosing an arbitrary destination. Explicit disposable memory
development (`ALLOW_MEMORY_BACKEND=1`) permits incomplete routing; company administration still
denies access without a configured guild. Development memory is lost on exit; use PostgreSQL for
persistent runtime management. Keep the dedicated jobbot development/test database separate from
production and every unrelated application.

## Bot invitation and permissions

Use the existing application in the [Discord Developer Portal](https://discord.com/developers/applications).
For a server installation, enable the `bot` and `applications.commands` scopes. Discord's
[official installation tutorial](https://docs.discord.com/developers/quick-start/getting-started)
describes these scopes. Grant the bot View Channel, Send Messages, Embed Links and Attach Files
for its job/control/status text channels; Attach Files supports JSON exports. Grant people who use
the commands access to the relevant channels and application commands. Channel-specific permission
overwrites can further restrict visibility, as described in Discord's
[permissions reference](https://docs.discord.com/developers/topics/permissions).

The bot does not need Administrator, Manage Channels, Manage Roles, privileged member/message
intents or Mention Everyone. Existing explicitly configured watch-role pings require the selected
role to be mentionable (or the pre-existing Mention Everyone permission if you choose to grant it).
Unintended user/everyone/here mentions remain disabled. These instructions apply to ordinary text
channels; thread-specific permissions/setup are outside this task.

## Synchronization requires an explicit live action

`SYNC_COMMANDS=0` remains the default. No tests call real command synchronization. After you approve
live synchronization, set `SYNC_COMMANDS=1` for one start. For guild-only development registration,
set the existing `DEV_GUILD_ID` to the same server ID as `DISCORD_GUILD_ID`. The current registration
flow copies commands to that development guild and syncs once. Without `DEV_GUILD_ID`, the existing
flow syncs globally; runtime guild checks still deny company administration outside the configured
server. Return `SYNC_COMMANDS=0` after the approved sync. Do not leave it enabled on every restart.

## Startup and managed watches

On successful startup, the bot adds or reconciles one managed watch per configured region:

| Region | Discovery location | Workplace | Experience query |
| --- | --- | --- | --- |
| INDIA | India | onsite/hybrid/unknown mode accepted by policy | 2–6 |
| LONDON_DUBLIN | London and Dublin | any, with country-qualified city evidence | 2–6 |
| REMOTE_INDIA | India | fully remote with explicit India eligibility | 2–6 |

The canonical role query is software engineer; Task 2 supplies the mandatory supported-family policy.
The new nullable `managed_region` column and a unique guild/region index distinguish these rows
from existing user watches. Initialization is idempotent. Channel edits in `.env` take effect at
restart and update the same managed row, retaining its ID, pause state and history. Missing/stale
managed destinations do not publish. Configuration changes do not silently resume paused watches.

`/watch list` marks managed rows. Use `/watch pause` and `/watch resume` with their watch IDs;
`/watch remove` refuses to delete managed rows, explaining that configuration controls them. User
watches are preserved. In the configured guild, legacy user watches outside the three regional
channels retain their explicit destinations; user watches in a regional channel must satisfy that
channel's region. Watches from other guilds are not polled. A job qualifying for multiple regions
can be delivered to each eligible destination; existing channel-specific seen records prevent
repeats within each channel. Bengaluru ranks first among otherwise comparable India results.

## Company administration and operational use

If `DISCORD_ADMIN_USER_IDS` is nonempty, only those users may add/remove/pause/resume companies,
change priority, import, export and confirm actions. Even the server owner/Administrator must be
listed. With an empty allowlist, only the configured server owner or a member with Administrator
permission may administer companies; Manage Server alone is insufficient. No configured guild
means no secure mutation/export authorization. All actions must occur in that guild and, when set,
the control channel. Confirmations also require the same initiating user and channel, expire after
120 seconds, are single-use and reject stale registry revisions. Read-only company commands are
available to members of the configured guild. Administrative responses and exports are ephemeral.

Use `/companies list`, `/companies add`, `/companies pause`, `/companies resume`, `/companies priority`,
`/companies status`, `/companies coverage`, `/companies import` and `/companies export` as described
in the [command reference](discord_command_reference.md). A submitted careers URL remains unverified;
new board claims in attachments remain disabled and pending. Imported priorities remain separate
from current user priorities. Company updates use PostgreSQL and the existing runtime cache, so
they need no Docker rebuild, GitHub push or application restart. They do not synchronize back to
Excel or rewrite the bootstrap JSON.

Use `/jobs region:India`, `/jobs region:London/Dublin`, `/jobs region:Remote India`, or
`/jobs company:Microsoft`. Optional classification and priority filters narrow results. Use
`/companies coverage` and `/botstatus` for runtime coverage and cached source health. Verified
ownership/integration is point-in-time evidence, not per-board health. A failed source is not proof
that a company has no openings. Operational outage notices go to `DISCORD_STATUS_CHANNEL_ID` if set;
otherwise existing watch-channel notices remain the fallback.

## Offline checks and examples

```bash
python -m pytest -q
PYTHONPATH=src python scripts/demo_discord_interface.py
```

The demonstration uses actual handlers and publisher with mocks and saves
[representative sanitized payloads](task3_mock_discord.json). It never starts the Discord client,
contacts job sites, sends messages or syncs commands. PostgreSQL tests require an explicit dedicated
`JOBBOT_TEST_DATABASE_URL` ending in `_test` and create disposable per-test schemas.
