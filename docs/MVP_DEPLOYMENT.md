# MVP readiness and manual deployment

The application is prepared for deployment on `feature/personal-sde2-tracker`. All 95 approved companies and their full original priorities remain intact. The original nine source adapters, hourly scheduler, regional matching, administrator commands, PostgreSQL history/outbox and duplicate prevention are retained. **25 official integrations are enabled**, including the working SmartRecruiters adapter; one is a verified empty board. The other **70 companies remain pending official coverage**, with reasons retained in [the existing coverage report](company_coverage.md). General sources can still discover approved employers; their availability is not guaranteed.

Validation completed: **639 automated tests passed, including 13 isolated PostgreSQL tests; one Docker build, the network-disabled image smoke check, and `git diff --check` passed**. The 25-board mock workflow baselined 120 existing vacancies without alerts and produced zero known duplicate alerts.

Commit and push of the MVP feature branch are approved. Cloud deployment, live Discord synchronization and production database changes still require separate approval. The steps below are manual. Use one bot instance.

## 1. Personal server and Discord application

1. In Discord, select **Add a Server → Create My Own → For me and my friends**. Keep the server private.
2. Create five text channels: `sde2-india`, `sde2-london-dublin`, `sde2-remote`, `bot-control`, and `bot-status`. Keep control/status separate from the three regional destinations.
3. Open [Discord Developer Portal](https://discord.com/developers/applications), create an application, open **Bot**, create/reset its token and keep it private. Privileged intents are not required.
4. Configure a **Guild Install** with scopes `bot` and `applications.commands`. Grant **View Channels**, **Send Messages**, and **Embed Links**. The bot does not need Administrator. Invite it to your personal server using the generated install link. These scopes are described in [Discord's command documentation](https://docs.discord.com/developers/interactions/application-commands).
5. In each of the five channels, ensure the bot's role can view/send/embed. If `@everyone` cannot view a private channel, explicitly allow the bot there. Your own server-owner account can administer it; put only your user ID in `DISCORD_ADMIN_USER_IDS`.
6. Enable Discord **Settings → Advanced → Developer Mode**. Right-click and copy the server ID, the five channel IDs, and your own user ID. These are numeric IDs, not names.

This bot receives interactions through Discord's Gateway. Leave the application's **Interactions Endpoint URL blank**; no public webhook endpoint or inbound application port is needed.

## 2. Hosted PostgreSQL and free compute

The bot supports **Prisma Postgres direct connections** with an OCI Always Free VM; Neon Free remains an alternative. Select the actual Free/Always Free plans in their consoles, not a paid trial-only resource or paid upgrade. No service has been activated for you.

- For **Prisma Postgres**, use the Console's **direct PostgreSQL** connection string as `DATABASE_URL`: `postgres://USER:PASSWORD@db.prisma.io:5432/postgres?sslmode=require`. Keep the actual credentials private. Native `postgres://` and `postgresql://` URIs work with asyncpg; `prisma://` and `prisma+postgres://` Accelerate URLs do not. No Prisma ORM or separate `DIRECT_URL` variable is needed. Do not add Prisma ORM parameters such as `connection_limit`, `pgbouncer` or `schema` to an asyncpg connection URI. [Prisma connection setup](https://www.prisma.io/docs/postgres/database/connecting-to-your-database).
- **Connection limits checked 7 December 2026:** the application's single asyncpg pool starts with one connection and never exceeds two per process. Prisma's connection documentation lists 45 direct connections per Free database, shared with the pooler's backend connections. Keep one bot process and leave room for administrative tools. Idle connections recycle after 30 minutes, below the provider's documented 60-minute idle timeout. This confirms configuration compatibility; no live Prisma database was accessed. Verify the actual allowance in your project console. [Prisma connection limits](https://www.prisma.io/docs/postgres/database/connection-pooling). Storage/operation quotas are separate; monitor the Free plan without upgrading or enabling paid services.
- Create a **new dedicated Neon Free project** named `discord-job-alert`. Use its default database or create a dedicated `jobbot` database. Copy the **direct** PostgreSQL connection URI, with TLS. Use a URI shaped like `postgresql://ROLE:ENCODED_PASSWORD@DIRECT_HOST/DATABASE?sslmode=require`; do not include the `psql` shell command. If the copied URI includes `channel_binding=require`, remove that parameter for asyncpg compatibility. Keep the password URL-encoded.
- Neon currently lists Free allowances of 100 CU-hours/project/month, 1 GB storage/project and 5 GB public transfer/project/month, with scale-to-zero after five minutes. Check your console's limits and monitor usage; SQL statement counts are not Neon billing units. [Neon plans](https://neon.com/docs/introduction/plans).
- In OCI's home region, choose an **Always Free-eligible Ubuntu 24.04 VM**, preferably an available A1 shape with **1 OCPU and 6 GB RAM**, within the documented total free entitlement. Use only free-eligible boot/network resources and confirm the cost estimate is zero. Allow SSH from your IP. The bot needs outbound HTTPS/WebSocket and PostgreSQL access, not inbound port 8080. Do not create a paid load balancer or NAT service. If free capacity is unavailable, wait/use an existing always-on host; do not select a paid shape. [OCI Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

Free compute is best-effort: OCI can reclaim idle instances and capacity is not guaranteed. An always-running process is supported by the application; a free host does not provide a guaranteed uptime SLA. Keep PostgreSQL separate so a replaced VM does not lose history.

## 3. Obtain the approved feature branch

After the approved commit and push complete, SSH into your VM and clone the existing repository's feature branch. Authenticate with your GitHub account/read-only deploy key if the repository is private; never embed a token in the URL.

```bash
ssh -i /PATH/TO/SSH_KEY ubuntu@YOUR_VM_IP
git clone --branch feature/personal-sde2-tracker --single-branch https://github.com/aasthasingh73/discord-job-alert-bot.git ~/DiscordJobAlert
cd ~/DiscordJobAlert
git branch --show-current
git log -1 --oneline
```

Confirm the branch and commit match the reported pushed MVP commit. Do not merge into `main`. `.env` is deliberately absent from Git; create it on the deployment host in the next step.

## 4. Install Docker and configure the environment

On the Ubuntu VM, follow [Docker's official Ubuntu installation](https://docs.docker.com/engine/install/ubuntu/) to install Docker Engine and the Compose plugin. Then verify and enable the service:

```bash
sudo systemctl enable --now docker
sudo docker version
sudo docker compose version
cp .env.example .env
chmod 600 .env
nano .env
```

Set these values, replacing every placeholder with your own secret/ID:

```dotenv
DISCORD_TOKEN=YOUR_BOT_TOKEN
DATABASE_URL=postgresql://ROLE:ENCODED_PASSWORD@DIRECT_HOST/DATABASE?sslmode=require
ALLOW_MEMORY_BACKEND=0
DISCORD_GUILD_ID=YOUR_SERVER_ID
DISCORD_INDIA_CHANNEL_ID=YOUR_INDIA_CHANNEL_ID
DISCORD_LONDON_DUBLIN_CHANNEL_ID=YOUR_LONDON_DUBLIN_CHANNEL_ID
DISCORD_REMOTE_CHANNEL_ID=YOUR_REMOTE_CHANNEL_ID
DISCORD_CONTROL_CHANNEL_ID=YOUR_CONTROL_CHANNEL_ID
DISCORD_STATUS_CHANNEL_ID=YOUR_STATUS_CHANNEL_ID
DISCORD_ADMIN_USER_IDS=YOUR_USER_ID
POLL_INTERVAL_MINUTES=60
HTTP_MIN_DELAY_SECONDS=2
ENABLED_SOURCES=linkedin,instahyre,remoteok,himalayas,jobicy,weworkremotely,ashby,greenhouse,lever,smartrecruiters
TARGET_COMPANIES_FILE=/app/target_companies.json
COMPANIES_FILE=/app/companies.json
PORT=8080
LOG_LEVEL=INFO
SYNC_COMMANDS=1
DEV_GUILD_ID=YOUR_SERVER_ID
SOURCE_POLL_INTERVAL_MINUTES=
```

Use the **same server ID** for `DEV_GUILD_ID` and `DISCORD_GUILD_ID`. Keep the three regional IDs distinct. Never paste the token/URI into Discord or commit `.env`.

A fresh database initializes the 95-company registry and 25 verified mappings from the seed. An existing registry deliberately ignores the seed: do not delete its tables or import the entire seed over runtime pauses/removals. For an existing database, use a separately approved verified-mapping merge through the existing registry service.

## 5. Start once to synchronize, then turn synchronization off

After you approve live deployment/command synchronization, run on the VM:

```bash
sudo docker compose up -d --build
sudo docker compose logs --tail=100 jobbot
```

Confirm a successful bot login and guild slash-command sync. Edit `.env`, change `SYNC_COMMANDS=1` to `SYNC_COMMANDS=0`, then recreate the container **without rebuilding**:

```bash
nano .env
sudo docker compose up -d --force-recreate --no-build
sudo docker compose ps
curl -fsS http://127.0.0.1:8080/health
```

Wait until health reports `discord_ready: true`. Startup health alone is not proof of a completed poll. The three managed watches are created automatically; do not add duplicate manual watches. The first sufficiently complete scan baselines existing vacancies and should not flood the channels. Some sources can be blocked or unavailable; healthy sources continue and incomplete boards retain incomplete baselines.

## 6. One controlled live end-to-end check

Perform this only in your own server after approving live testing:

1. In `bot-control`, run `/botstatus` and `/companies coverage`. Confirm PostgreSQL mode, 95 companies, 25 verified integrations, 60-minute polling and the expected regional IDs. After the first scan, confirm a completed cycle and healthy official boards.
2. In `sde2-india`, run `/watch list`; confirm its single managed India watch. Confirm the London/Dublin and remote channels likewise have their own managed watch.
3. In `sde2-india`, run **`/jobs company:UiPath region:India since:7d private:false`** once. UiPath had recent matching India listings during validation; availability can change. Confirm the returned employer is approved, the role/location match India and the link is official. A valid empty result means select another currently matching verified employer from [the live snapshot](task5_live_matching_jobs.md), not that the bot should fabricate a vacancy.
4. In `bot-control`, run `/companies status company:UiPath`. Confirm the official board is enabled and operational health is shown. Check `/botstatus` again; manual search must not consume pending scheduled notifications or increment delivered history.
5. Leave the bot running. On the next naturally new eligible vacancy, confirm its regional alert and delivered count, restart using `sudo docker compose restart jobbot`, then confirm that vacancy is not replayed on the following cycle. Do not clear history, reset baselines or requeue the whole catalogue to force a test.

Step 3 validates live retrieval, shared matching and Discord output. Automatic delivery/restart deduplication is covered by the local PostgreSQL tests; step 5 confirms that external behavior when a new live vacancy actually appears. Manual `/jobs` intentionally can show the same existing vacancy again.

If the controlled check fails, pause the affected watch with `/watch pause` using its ID, inspect `sudo docker compose logs --tail=100 jobbot`, and correct configuration before resuming. `/companies pause` prevents future queued alerts from that employer. `sudo docker compose down` stops the bot without erasing hosted PostgreSQL history.

## Remaining scope

Restricted/custom portals and the remaining 70 official integrations are pending follow-up; general-source discovery is not guaranteed for them. Additional general portals, Gmail, further ATS research, extra audit features and cloud deployment by the assistant are deferred. Ambiguous Discord acceptance remains quarantined rather than automatically retried; external exactly-once delivery is not guaranteed.
