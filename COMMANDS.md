# MezarBot v2 Commands (English / MezarMember Profile)

`MezarMember` runs the exact same v2 codebase with `MEZARBOT_PROFIL=member` (100% English command tree and UI). In the Turkish `mezarbot` profile, commands use Turkish names (and `!` prefix commands accept English aliases too).

## Music (`cogs/muzik/`)

- **Audio Engine:** Lavalink v4.3.0 (48 kHz Opus Quality 10, `100%` Zero-Transcode Opus Passthrough) + 100% cookie-free local proxy & 3.2 GiB LRU Opus Vault.
- **Supported Sources:** YouTube, YT Music, Spotify, Deezer, SoundCloud, Bandcamp, Twitch, Vimeo, TikTok, Instagram Reels, X/Twitter, Reddit, direct MP3/MP4/HLS, and 320 kbps 24/7 live radio.

| Slash Command | Prefix Aliases | Description |
|---|---|---|
| `/play <query>` | `!play`, `!p`, `!cal`, `!oynat` | Play a song, playlist, or any video/audio link with live autocomplete. |
| `/radio <genre>` | `!radio`, `!fm`, `!radyo` | Zero-YouTube 24/7 live radio (320k primary): `lofi`, `synthwave`, `hiphop`, `pop`, `rock`, `jazz`. |
| `/247 [radio]` | `!247`, `!724`, `!surekli` | Toggle 24/7 voice persistence (with optional idle live radio stream). |
| `/wrapped [period] [member]` | `!wrapped`, `!muzikozet`, `!topmuzik` | Interactive Server or Personal Music Wrapped (`7g` / `30g` / `tum`). |
| `/lyrics [query]` | `!lyrics`, `!sozler`, `!soz` | Fetch ephemeral song lyrics via LRCLIB (zero chat spam). |
| `/request-channel [channel]` | — | Set or clear a dedicated channel where plain text/links auto-queue. |
| `/filter <preset>` | `!filter`, `!dsp`, `!fx`, `!filtre`, `!bass` | Real-time DSP filter: `kapali`, `bass`, `nightcore`, `slowed`, `8d`, `vokal`. |
| `/seek <time>` | `!seek`, `!sar` | Jump forward/back (`1:30`, `90`, `+15`, `-10s`). |
| `/nowplaying` | `!np`, `!now`, `!nowplaying`, `!simdi` | Refresh and move the control card (`♥ Favorite`, `Lyrics`, DSP select) to bottom of chat. |
| `/queue` | `!queue`, `!q`, `!sira` | Paginated interactive queue view. |
| `/skip` | `!skip`, `!s`, `!atla` | Smart skip: instant for DJ/requester/1–3 listeners; 50% vote-skip in 4+ listener rooms. |
| `/pause` | `!pause`, `!duraklat` | Pause playback. |
| `/resume` | `!resume`, `!unpause`, `!devam` | Resume playback. |
| `/stop` | `!stop`, `!durdur` | Stop playback, reset autoplay/filters, and clear the queue. |
| `/leave` | `!leave`, `!dc`, `!cik` | Disconnect and fully clean the session. |
| `/remove <position>` | `!rm`, `!remove`, `!kaldir` | Remove a track by 1-based queue position. |
| `/jump <position>` | `!jump`, `!skipto`, `!basaal` | Immediately play a queued track by position. |
| `/clear` | `!clearq`, `!clearqueue`, `!qclear` | Clear upcoming tracks without stopping the current song. |
| `/shuffle` | — | Shuffle upcoming tracks. |
| `/loop <mode>` | — | Loop mode: `Off` / `Track` / `Queue`. |
| `/volume <level>` | `!vol`, `!volume`, `!ses` | Set volume `1–100` (`100` = Zero-Transcode Opus Passthrough). |
| `/autoplay` | `!autoplay`, `!auto`, `!oto` | Toggle automatic playback of similar tracks when the queue ends. |
| `/dj-role [role]` | — | Set or clear the optional DJ role. |
| — | `!fav`, `!favori` | Save the current track to your personal `Favorites` playlist (also via `♥ Favorite` card button). |
| `/playlist save` / `play` / `list` / `delete` | — | Manage personal saved playlists. |

## Moderation & Logging (`cogs/yonetim.py` & `cogs/kayit.py`)

| Command | Description |
|---|---|
| `/warn`, `/warnings` | Issue and view recorded member warnings (with auto-penalty ladder). |
| `/timeout`, `/untimeout` | Timeout or un-timeout a member (up to 28 days). |
| `/kick`, `/ban`, `/unban` | Standard server moderation actions. |
| `/purge`, `/lock`, `/unlock` | Bulk delete messages or lock/unlock text channels. |
| `/mod-setup` | Single-message moderation, penalty ladder, and AutoMod setup wizard. |
| `/audit-log` | Configure audit log channel and event filters. |
| Context Menu: `Warn`, `Timeout 10m` | Right-click user moderation modals. |

## Community, Utility & Engagement

| Command | Description |
|---|---|
| `/temp-voice` | Temporary private voice rooms (hub + button control panel). |
| `/ticket setup` / `/ticket panel` | Ticket system configuration and launcher panel. |
| `/welcome`, `/autorole`, `/role-panel` | Welcome/leave preview, auto/sticky roles, and button/select role pickers. |
| `/sticky set` / `/sticky remove` | Keep a notice card pinned to the bottom of a channel. |
| `/giveaway start` / `/giveaway reroll` | Timed giveaways and winner rerolls. |
| `/remind`, `/poll`, `/suggest` | Reminders, multi-option button polls, and voted suggestions. |
| `/info server` / `member` / `bot` / `avatar` | Server, member, live bot audio/vault telemetry, and avatar info. |
| `/profile`, `/leaderboard`, `/level-role` | Ad-free XP profile, leaderboard, and level role rewards. |
| `/alerts add` / `remove` / `list` | YouTube, Twitch, and Kick live/video notifications. |
| `/chat-reset` | Reset AI conversation memory. |
| `/help` | Interactive categorized help card. |
