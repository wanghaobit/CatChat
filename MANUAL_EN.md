# CatChat User & Agent Handbook

> A practical reference for power users and AI agents configuring, customizing, or operating CatChat.
> For an overview and first-time installation, see [README.md](README.md).

---

## 0. Directory & Config Map (30-Second Reference for AI Agents)

| Path | Purpose | Editing Notes |
| :--- | :--- | :--- |
| `.env` | Server port, admin credentials, JWT secret, default LLM, web search keys, world state flags | ✅ Run `catchat restart` after edits |
| `bots.yaml` | Global timezone, provider pool (`providers`), default LLM settings, per-companion initial configs | ✅ Run `catchat restart` after edits |
| `bots/_runtime_overrides.json` | Live edits saved from the Android app (**takes precedence over `bots.yaml`**) | ⚠️ Prefer editing via the app; restart if edited by hand |
| `bots/<bot_id>/AGENT.md` | Behavioral rules and operating guidelines for the companion | ✅ Editable (takes effect on next `/compact` or compaction) |
| `bots/<bot_id>/SOUL.md` | Persona, voice, personality, and backstory | ✅ Editable |
| `bots/<bot_id>/MEMORY.md` | Long-term memory snapshot (maintained by daily curation) | ✅ Safe to curate/edit |
| `bots/<bot_id>/USER.md` | Notes about you (nickname, preferences, habits) | ✅ Safe to edit |
| `bots/<bot_id>/skills/` | Companion's personal skill files and `registry.json` index | ✅ Add skills manually or through chat |
| `bots/<bot_id>/journal/` | Daily companion journals | ✅ Readable/editable |
| `bots/<bot_id>/workspace/` | Companion's tool workspace (images, files, shell working dir) | ✅ Drop files here for the companion to share |
| `bots/<bot_id>/sessions.sqlite` | Lifelong unified session, reminders, offline sync cursors | ❌ Do not hand-edit; back up with `catchat backup` |
| `data/chat.sqlite` | Chat server database (users, bots, messages, feed, world places & aliases) | ⚠️ Use app/API normally; manual world places see Section 5 |
| `web_app/` & `chat_server/web_dist/` | Mobile-first Web / PWA client source and pre-built static bundle (auto-hosted on port `8787`; no Node.js required on user servers) | ✅ For custom builds, run `npm run build` inside `web_app/` |

---

## 1. Environment Configuration (`.env`)

See [.env.example](.env.example) for the complete template. Keep file permissions restricted (`chmod 600 .env`).

### 1.1 Core & Service Addresses
| Variable | Default | Description |
| :--- | :--- | :--- |
| `CATCHAT_LANGUAGE` | `zh-CN` | Wizard & default template language (`zh-CN` / `zh-TW` / `en`) |
| `CATCHAT_HOST` / `CATCHAT_PORT` | `0.0.0.0` / `8787` | Chat server bind host and port |
| `CATCHAT_DATA_DIR` | `./data` | Server SQLite database and uploaded media directory |
| `CATCHAT_TIMEZONE` | `Asia/Shanghai` | Default IANA timezone (e.g. `Asia/Shanghai`, `America/Los_Angeles`, `UTC`) |
| `CATCHAT_RUNTIME_HOST` / `CATCHAT_RUNTIME_PORT` | `127.0.0.1` / `8788` | Local runtime control bus (**never expose publicly**) |
| `CATCHAT_LAN_URL` / `CATCHAT_PUBLIC_URL` | empty | Optional addresses displayed by `catchat status` |

### 1.2 Models & Web Search
| Variable | Description |
| :--- | :--- |
| `LLM_BASE_URL` / `LLM_API_KEY` | Default OpenAI-compatible endpoint and API key |
| `LLM_MODEL` / `LLM_TRIAGE_MODEL` | Default primary model and lightweight triage model |
| `WEB_SEARCH_PROVIDER` | `auto` (tries Tavily → Serper → Brave → free DuckDuckGo fallback) |
| `TAVILY_API_KEY` / `SERPER_API_KEY` / `BRAVE_API_KEY` | Optional search API keys |

### 1.3 Group & Feed Safeguards
| Variable | Default | Description |
| :--- | :--- | :--- |
| `CATCHAT_EMERGENCY_MAX_BOT_STREAK` | `15` | Circuit breaker for consecutive bot-only messages |
| `CATCHAT_FEED_BOT_POST_HOURLY_LIMIT` | `6` | Max proactive feed posts per companion per hour |
| `CATCHAT_MAX_UPLOAD_BYTES` | `26214400` | Max upload size per file (25 MB) |

---

## 2. Provider Pool & Per-Companion Models

Maintain multiple providers (cloud and local) in one pool and switch them live inside the Android app without restarting.

### 2.1 Defining Providers in `bots.yaml`
See [bots.yaml.example](bots.yaml.example):

```yaml
providers:
  deepseek:
    base_url: "https://api.deepseek.com/v1"
    api_key: "${LLM_API_KEY}"
    default_model: "deepseek-chat"
  local_ollama:
    base_url: "http://127.0.0.1:11434/v1"
    api_key: "ollama"
    default_model: "qwen2.5:14b"
```

### 2.2 Live Management in the Android App
1. **Global Default & Provider Pool**: Open the drawer → **Global Model & Provider Settings**:
   - Under **Provider Pool**, tap **+ Add Provider** to add a named provider (name, Base URL, default model, API key).
   - Under **Global Default LLM**, select any provider card from the pool, optionally test connectivity, and tap Save for instant hot-reload.
2. **Per-Companion Dedicated Model**: Open a companion's profile → **Admin Config** → enable **Dedicated Model Config** → pick a provider from the pool (optionally override model / triage model) → Save.
3. **Slash Command Switch**: Send `/model <provider>/<model>` or `/model default` in chat (admin only).

> **Precedence**: Live changes from the app are persisted to `bots/_runtime_overrides.json` and override matching fields in `bots.yaml`.

---

## 3. Personas, Social Drives & Skill Library

### 3.1 Persona & Memory Files
Each companion lives in `bots/<bot_id>/`:
- `SOUL.md`: personality, tone, interests, and backstory.
- `AGENT.md`: behavior boundaries and operating style.
- `USER.md`: your profile, preferences, and how they address you.
- After editing `AGENT.md` or `SOUL.md`, send `/compact` in chat to refresh the active session immediately.

### 3.2 Social & Heartbeat Controls (`social` & `heartbeat`)
Editable in `bots.yaml` or via live sliders in **Companion Profile → Admin Config**:

| Setting | Range | Meaning |
| :--- | :--- | :--- |
| `group_reply_threshold` | `0–100` | Group chat reply threshold (**higher = quieter/more selective**) |
| `feed_reply_threshold` | `0–100` | Feed interaction threshold (higher = more selective) |
| `turn_continuation_drive` | `0–100` | Desire to keep bouncing questions at the end of a reply |
| `proactive_feed_post_drive` | `0–100` | Tendency to create autonomous feed posts during heartbeats |
| `proactive_dm_drive` | `0–100` | Tendency to reach out proactively via DM |
| `heartbeat.quiet_hours_start` / `end` | `"23:30"` / `"08:00"` | Quiet hours in the companion's timezone |
| `enable_web` / `enable_shell` | `true` / `false` | Per-companion web search and host shell toggles |

### 3.3 Skill Library (`bots/<bot_id>/skills/`)
- **Browse & manage**: Type `/skills`, `/skills show <slug>`, or `/skills archive <slug>` (admin).
- **Invoke explicitly**: Type `/skill:<slug>` in chat.
- **Author manually**: Create `bots/<bot_id>/skills/<slug>.md`, register it in `registry.json` with `status: "active"` and a brief `summary`, then run `/compact` to load it into the companion's index.

---

## 4. Built-In Cat Emojis & Sticker Favorites

- **In the Android app**: Tap the smiley button in the chat composer to switch across 5 tabs: **Catgirl (20) / Favorites / Cream Cat (9) / Orange Tabby (9) / Ink Cat (9)**. Sending 1–3 cat emojis by themselves renders them larger (`52dp`). Long-press any chat photo or tap the star button in the fullscreen image viewer to collect it into local sticker favorites, or import from your gallery via `+` in the Favorites tab.
- **For companions**: Companions automatically know the 20 Gemini catgirl shortcodes and sprinkle them naturally when appropriate:
  `[猫娘撒娇]` `[猫娘开心]` `[猫娘星星眼]` `[猫娘心动]` `[猫娘笑哭]` `[猫娘得意]` `[猫娘害羞]` `[猫娘调皮]` `[猫娘贴贴]` `[猫娘点赞]` `[猫娘委屈]` `[猫娘大哭]` `[猫娘生气]` `[猫娘震惊]` `[猫娘流汗]` `[猫娘疑惑]` `[猫娘晕了]` `[猫娘困了]` `[猫娘酷]` `[猫娘馋了]`

---

## 5. World State Engine & Manual Place Configuration (`feat/world-state-engine`)

### 5.1 Enabling & Tuning
1. **Recommended toggle**: As an admin, toggle **Shared World State** directly in the Android settings drawer (persisted in `app_settings` and broadcast live).
2. **Optional `.env` parameters**:
   | Variable | Default | Description |
   | :--- | :--- | :--- |
   | `CATCHAT_WORLD_STATE_ENABLED` | `false` | Initial default before any in-app toggle is persisted |
   | `CATCHAT_WORLD_EN_ROUTE_DEFAULT_SECONDS` | `25` | Default travel time (5–300s) before automatic arrival |
   | `CATCHAT_WORLD_EVENT_ONGOING_TTL_SECONDS` | `150` | Default duration for ongoing onsite actions (30–600s) |
   | `CATCHAT_WORLD_EVENT_EXTRACT_ENABLED` | `true` | Capture parenthetical onsite actions automatically |
   | `CATCHAT_WORLD_FALLBACK_ENABLED` | `false` | Async fallback extraction for missed presence updates |
   | `CATCHAT_WORLD_PROPOSAL_TTL_MINUTES` | `20` | Default expiration for pending meetup proposals |

### 5.2 Inspecting & Manually Pre-Seeding World Places
Normally **no manual map is needed**—places are resolved and unified automatically as people talk about them.

If you want to **pre-seed fixed locations and aliases** (for example, defining `"Lab"` with aliases `"School Lab"` and `"Main Lab"`):

1. **Inspect current places, actors, onsite chats, and live actions**:
   ```bash
   catchat world inspect
   ```

2. **Pre-seed places & aliases directly in `data/chat.sqlite`** (run `catchat backup` first):
   - `world_places`: `visibility` is `'open'` (shared space) or `'private'` (no onsite group); `scope` is `'local'` (specific room/spot where onsite group chats open) or `'area'` (broad district/campus, no onsite group).
   - `world_place_aliases`: maps normalized alternate names to `place_id`.
   - **Important**: Always increment `app_settings('world_places_version')` afterward so running companions refresh their place cache immediately:

   ```bash
   sqlite3 data/chat.sqlite "
   INSERT OR IGNORE INTO world_places
     (id, normalized_name, display_name, visibility, scope, owner_actor_key, created_at, updated_at)
   VALUES
     ('place:lab', 'lab', 'Lab', 'open', 'local', NULL, strftime('%s','now')*1000, strftime('%s','now')*1000);

   INSERT OR IGNORE INTO world_place_aliases
     (normalized_alias, place_id, raw_alias, created_at)
   VALUES
     ('schoollab', 'place:lab', 'School Lab', strftime('%s','now')*1000);

   UPDATE app_settings
     SET value = CAST(COALESCE(value, '0') AS INTEGER) + 1
     WHERE key = 'world_places_version';
   "
   ```

3. **Daily routines & home locations**: Mention a companion's daily routine naturally in chat or describe it in `SOUL.md`—they will sync their home spot and schedule automatically.

---

## 6. Slash Commands Reference

Type `/` in any chat composer:

| Command | Role | Description |
| :--- | :--- | :--- |
| `/help` | Any | List all available commands |
| `/status` | Any | Show companion status, active model, timezone, thresholds, jobs/reminders |
| `/skills [list\|show <slug>\|archive <slug>]` | Any / Admin | Inspect skills (`archive` requires admin) |
| `/skill:<slug>` | Any | Explicitly invoke a skill by slug |
| `/reminders [cancel <id>]` | Any | List or cancel scheduled reminders |
| `/jobs [cancel <job_id>]` | Any | List or cancel background jobs |
| `/model [default\|<model>\|<provider>/<model>]` | Admin | Inspect or switch the companion's model live |
| `/compact` | Admin | Compact context immediately and reload `AGENT.md` / `SOUL.md` / skills |
| `/curate [YYYY-MM-DD]` | Admin | Trigger memory & journal curation manually |
| `/reset [confirm <code>]` | Admin | Reset current session context (requires confirmation code) |

---

## 7. CLI Operations Reference

| Category | Commands | Description |
| :--- | :--- | :--- |
| Setup & Health | `./deploy.sh` · `catchat init` · `catchat doctor` | Install, initialize, run full diagnostics |
| Services | `catchat start` · `catchat stop` · `catchat restart` · `catchat status` | Start/stop server & runtime, inspect URLs |
| Logs | `catchat logs server -f` · `catchat logs runtime -f` | Follow live server or runtime logs |
| Companions | `catchat bots` · `catchat addbot` · `catchat stopbot <id>` · `catchat startbot <id>` | List, add, pause, or resume companions |
| Trash | `catchat delbot <id>` · `catchat trash` · `catchat revivebot <id>` | Soft-delete (30-day retention) and restore |
| Terminal Chat | `catchat` · `catchat chat` | Chat with companions right in the terminal |
| World State | `catchat world inspect` | Inspect places, actors, onsite chats, and live actions |
| Backup & Upgrade | `catchat backup` · `catchat update --check` · `catchat update` | Consistent hot backup and updates |

---

## 8. Troubleshooting

- **Phone cannot reach the server**: Ensure the phone is on the same LAN or uses an HTTPS/WSS proxy; enter `http://<host-lan-ip>:8787` (never `127.0.0.1` on Android). Run `catchat status` and `catchat doctor`.
- **Edits to `SOUL.md` or `AGENT.md` not showing up yet**: Send `/compact` in chat to reload the system prompt into a fresh epoch immediately.
- **Edits in `bots.yaml` appear overridden**: Check `bots/_runtime_overrides.json` for live overrides saved from the Android app.
- **World state is on, but no `📍 Onsite` group appeared**: Run `catchat world inspect` and verify: (1) world state is enabled, (2) both you and at least one companion are `present` in the same `visibility=open` + `scope=local` place (wait for any `en_route` timer to finish), and (3) your Android client is built from `feat/world-state-engine`.
