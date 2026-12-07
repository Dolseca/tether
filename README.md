# Tether

**Your phone and your Windows PC, in sync — with Nova, a voice AI assistant that runs your PC.** Free and open source (MIT). No account, no cloud server, no API key.

- **Nova, your AI assistant.** Talk to her from your phone or PC (or press Ctrl+Alt+N, or say "Hey Nova"). She answers out loud in a natural female voice while she's still thinking, controls the PC, sees your screen, finds your files, runs routines, keeps your lists, sets timers and reminders, remembers things about you, searches the web, starts Claude Code tasks, warns you about low battery or finished downloads, and has a full-screen HUD.
- **Shared clipboard.** Copy text, a link or an image on the PC and it's on your phone. Send your phone's clipboard, a photo or files to the PC.
- **Claude Code alerts.** Your phone buzzes when Claude **finishes a task** or **needs you** (permission, a question, waiting for input).
- **Approve Claude from your phone.** In Away mode, Claude's permission requests come to your phone with **Allow / Deny** buttons.
- **Ask Claude from your phone.** Start Claude Code in one of your project folders and watch the answer stream in.
- **Remote control.** Trackpad, keyboard, shortcut keys, media and volume keys, open a link on the PC, quick-launch buttons.
- **PC dashboard.** CPU, RAM, disk, uptime, a live view of the screen, running apps (with End), lock, screen off, sleep, restart, shut down (30 s delay, with Cancel).
- **Find my phone / Find my PC.** Make either device ring or beep.

Two real apps, both free, both **update themselves** from this repo's releases:

| | Download | What it is |
|---|---|---|
| **Windows** | [Tether-PC.zip](https://github.com/Dolseca/tether/releases/latest/download/Tether-PC.zip) | Tether.exe with its own Python inside: a window, a tray icon, starts with Windows. Nothing else to install. |
| **Android** | [Tether.apk](https://github.com/Dolseca/tether/releases/latest/download/Tether.apk) | The phone app: finds your PC on the Wi-Fi, pairs with a 6-digit code, real microphone for Nova, "Share → Send to PC" from any app, notifications. |

iPhone (or any browser) can still use Tether as a web app: scan the QR code in Settings. Push notifications when the app is closed use [ntfy](https://ntfy.sh), a free open-source notification app.

```
 Phone (Tether app + ntfy app)  <── home Wi-Fi or Tailscale ──>  PC (Tether.exe → server.py)
                                                                        ├─ Windows clipboard
                                                                        ├─ mouse / keyboard / power
 ntfy.sh  <── push alerts ──────────────────────────────────────────── ├─ Claude Code hooks
                                                                        └─ claude -p (Ask Claude)
```

---

## Meet Nova

Tap the glowing orb (or the mic) and talk, or type. On the PC, just say **"Hey Nova, …"** (turn it on once in Settings; it works with every window closed) or press **Ctrl+Alt+N** anywhere: a chime, then talk. Try:

| Say | What happens |
|---|---|
| "Volume 30" · "pause" · "next song" · "mute" | Instant, no AI needed |
| "Open Spotify" · "open rdr2" · "play Sifu" · "play lofi on YouTube" | Finds any app or **game**: Start menu, Steam, Epic, and game folders on **every drive** (cracked or portable ones too), by name, nickname or initials |
| "Launch Red Dead 2 from my crack games drive" | Drives by letter or by their name |
| "Where's my Tropico game?" · "find the folder called mods on drive D" | Searches whole drives |
| "Focus mode" · "gaming mode" · "good night" | Runs a **routine**: several steps in one go (edit them in Settings) |
| "Add milk and eggs to my shopping list" · "what's on my to-do list?" | **Lists** that sync to every device |
| "Set a timer for 10 minutes" · "remind me at 6 pm to call mom" | Spoken + phone notification when due |
| "Every weekday at 9 remind me to check email" | Repeating reminders |
| "Good morning" / "briefing" | Time, weather, PC health, what Claude finished, reminders, to-dos |
| "What's on my screen?" · "what am I working on?" | She looks at the screen and knows which app is in front |
| "Find my invoice from March and open it" | Searches your folders and opens it |
| "Find my phone" · "send me a screenshot" | Rings the phone · screenshot lands in Sync |
| "Tell Claude to fix the failing tests in my-game" | Starts **Claude Code** in that project; she announces when it's done |
| "Create a routine called movie night: volume 50, open Netflix" | She builds routines for you |
| "Remember my brother's birthday is March 3" | Saved to her memory (Settings → What she remembers) |
| "Explain how black holes form" | Hard questions automatically go to a smarter model |
| "Any new messages?" · "what did Sara say?" · "reply to Sara saying on my way" | Reads and answers your **phone's** messages from the PC (needs the phone link, below) |
| "Put my phone on silent" · "turn on do not disturb" · "what's my phone battery?" | Controls the phone from the PC |
| "Start dictation" … "new line" … "scratch that" … "stop dictation" | Types what you say into the window in front, in English or Arabic |
| "No, I said open RDR2" · "لا، قلت افتح سبوتيفاي" | She does what you meant **and learns** the word she misheard |
| "Who's calling?" · "decline the call" · "answer it" · "ارفض المكالمة" | She says who's calling your phone; decline or answer from the PC |
| "Read my notifications" · "اقرالي الاشعارات" | Reads the notifications from the phone apps you picked |
| "What did I do today?" · "how long was I on Discord?" · "عملت ايه النهارده" | Your day on the PC: time, apps and games |
| "Clip that" · "start recording" · "game screenshot" · "GPU temperature" | Gaming: Xbox Game Bar clips and screenshots, graphics card load and temperature |
| "My favourite game is Elden Ring" · "I prefer Spotify for music" | She remembers it by herself and uses it from then on |

**How she works:** simple commands run instantly on the PC (under half a second). Everything else goes to **Claude through your own Claude Code login** (no API key, nothing extra to pay), kept running in the background. Her reply **streams**: she starts speaking the first sentence while still writing the rest, and says a quick "let me look" before slow steps. With the **Auto** brain she uses the fast model for chit-chat, the smarter one for anything that needs the PC or some thought, and the smartest when you say "think hard". The brain is started in the background before you ask, so the first answer is quick too. If something isn't where she expects, she keeps trying (searches the drives, tries another name) before she asks you. Both brains share one conversation, including your instant commands. Claude gets a fixed set of Tether tools (volume, apps, screenshot, files, lists, routines, reminders, memory, clipboard, weather, power, Claude Code tasks…) through a local MCP connection and nothing else.

**She tells you things without being asked:** when Claude finishes, reminders and timers, low battery, a nearly full disk, CPU maxed out for over a minute, a download that just finished, and (if you set a time) your daily briefing. Each can be turned off in Settings.

**Her voice and personality:** free neural voices (the Microsoft Edge "read aloud" voices): Ava, Emma, Sonia (British), Jenny, Aria, plus Arabic voices Salma and Zariyah, and more, with speed, pitch and an optional "AI voice effect". Personalities: *Classic*, *Butler* (dry British wit), *Bestie*, *Sassy* and *Minimal*. She can speak on the phone, on the PC speakers, or both.

**Hands-free:**
- *Conversation mode*: after she answers she listens again, so you can talk back and forth.
- *"Hey Nova" on the PC* (Settings → *Listen for "Hey Nova" on the PC*): she listens in the background, even with every window closed, and understands you with **Whisper running on your PC** (accurate, offline, and it knows the names of your apps and games). Say it in one go ("Hey Nova, open rdr2") or say her name, wait for the chime, then talk. When she asks you something back, just answer: she keeps listening for a few seconds.
- *PC shortcut* (default Ctrl+Alt+N, change it in Settings) and the PC app's mic button: a chime, then talk; she answers through the PC speakers.
- The first time, the PC downloads the speech engine (about 110 MB) and a speech model (about 250 MB for *Accurate*). Pick *Fast* or *Most accurate* in Settings.

**She learns:** say "no, I said …" after a mistake, or tap **Fix** under something you said, and she learns which words she misheard; from then on she hears them right, by voice on the PC or the phone. Names and words she should know can be added in Settings → *What she learned*. She also notices what you ask for at different times of day and puts it first in the quick buttons. All of it stays on your PC (`learned.json`) and can be removed there.

**Arabic and English:** she tells the two apart by herself on the PC, and the Android app can send what you say to the PC's speech engine (Settings → *Hear me with the PC's speech engine*), which understands names, Arabic and mixed speech much better than the phone's own recogniser. With an **NVIDIA graphics card**, Settings offers *Use the graphics card*: the best speech model (Whisper large-v3-turbo), much better at accents and Arabic and quicker. It downloads about 2 GB once (NVIDIA's maths library from its official Python package, and the model); if the card can't run it, she goes back to the processor by herself.

**Gaming:** when a game is in front (Steam, Epic, game folders, or anything full screen from a games folder), **game mode** holds alerts and phone pop-ups until you stop (calls and your reminders still come through), frees the AI's memory for the game, and can put the phone on Do Not Disturb and switch Windows to High performance (Settings → *Gaming and speed*). When you stop, she tells you what you missed. The PC tab and the HUD show the graphics card's load and temperature (NVIDIA). Routines can start by themselves when a game or app opens ("Gaming mode" when RDR2 starts) or at a time on chosen days.

**Your day:** the PC tab's *Today* card shows how long you've been at the PC and which apps and games you used. It counts the app in front only while you're there (not when you're away), keeps app names and minutes on your PC for 14 days, and can be turned off or forgotten.

**Light:** with *Light mode* (on by default) she keeps one AI process ready instead of two (about 200 MB less) and frees the speech models after 10 quiet minutes; the orb draws 12 times a second instead of 60 while she's idle, and the phone link checks in once a minute.

**Phone link (Android):** turn on notification access for Tether once (Settings → *Phone link* in the phone app). Then pick which apps she reads (Settings → *Phone link → Apps she reads*; messaging apps until you pick): only those apps' notifications leave the phone. The PC's **Sync** tab shows your phone's battery, ringer and those notifications; you can reply, switch silent / vibrate / do not disturb, send a link, make it ring, and **decline or answer calls** (she says who's calling), and Nova can do all of it by voice. New messages can pop up on the PC or be read out (Settings → *Phone link*). Notifications are kept only in the PC's memory and are gone when Tether restarts.

**HUD:** the **HUD** button opens a full-screen sci-fi dashboard: the orb, a big clock, weather, live CPU/memory/disk/battery rings, reminders, to-dos and Claude activity. Nice on a second monitor or an old tablet.

> Voice input: the **Android app** uses the phone's own speech recogniser, so the mic works on plain home Wi-Fi. In the **PC app**, the mic (and Ctrl+Alt+N and "Hey Nova") use Whisper on the PC. In a phone *browser*, voice needs a secure page (HTTPS through Tailscale, below); otherwise use the mic key on the keyboard.

---

## Setup (about 3 minutes)

### On the PC (Windows 10/11)
1. Download **[Tether-PC.zip](https://github.com/Dolseca/tether/releases/latest/download/Tether-PC.zip)** and unzip it.
2. Double-click **Install Tether**. It installs to your user folder (no admin needed), adds Start menu and desktop shortcuts, turns on start-with-Windows and connects Claude Code's alerts. Tether opens.
3. The first time, Windows may ask whether Tether can use the network: allow **Private networks** so your phone can reach it.

Closing the window keeps Tether running in the tray (right-click the icon for *Talk to Nova*, *Start with Windows*, *Restart*, *Quit*). Your settings live in `%LOCALAPPDATA%\Tether\data`.

### On the phone (Android)
1. Download **[Tether.apk](https://github.com/Dolseca/tether/releases/latest/download/Tether.apk)** on the phone and open it (allow "install unknown apps" for your browser when asked).
2. Open Tether. It looks for your PC on the Wi-Fi and lists it.
3. On the PC: **Settings → Pair another device → Show a pairing code**. Type the 6 digits on the phone. Done.

(You can also scan the "Tether app" QR code under the pairing code with the phone camera, or type the PC's address.) If the PC's address changes, the app finds it again by itself.

**Share → Send to PC** from any app: text and links land on the PC clipboard, a photo lands on the PC clipboard as an image, other files are saved in `Downloads\Tether` on the PC.

### iPhone / any browser
Scan the browser QR code in Settings (same Wi-Fi). Optional: **Add to Home screen**.

### Run from source instead (developers)
Needs [Python 3.10+](https://www.python.org/downloads/). `git clone https://github.com/Dolseca/tether`, run `powershell -ExecutionPolicy Bypass -File setup.ps1`, then **start-tether.bat**.

### Phone notifications (free)
1. Install **ntfy** ([Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy) · [F-Droid](https://f-droid.org/packages/io.heckel.ntfy/) · [iPhone](https://apps.apple.com/app/ntfy/id1625396347)).
2. In Tether → **Settings**, copy your topic (looks like `tether-3f9a…`), then in ntfy tap **+** and subscribe to it. (Or tap **Open in ntfy app**.)
3. Tap **Send test**.

Alerts arrive anywhere, even with Tether closed and the phone on mobile data. Your topic name is random; treat it like a password, since anyone who knows it can read the alerts.

### Claude Code alerts
`setup.ps1` runs `python hooks/install_hooks.py`, which adds three hooks to `~/.claude/settings.json` (after making a backup):

| Hook | What you get |
|---|---|
| `Stop` | "Claude finished · *project*" plus the last lines of its answer |
| `Notification` | "Claude needs your permission", "is waiting for you", "has a question" |
| `PermissionRequest` | In **Away mode** only: Allow / Deny on the phone (and in the ntfy notification) |

Restart open Claude Code sessions after installing. The hooks fire in the terminal, the IDE extensions and the Claude desktop app. Remove them any time with `python hooks/install_hooks.py --remove`.

**Away mode** (chip in the top bar): when it's **off**, Claude asks on the PC as usual and the hook gets out of the way instantly. When it's **on**, permission requests wait for your phone (up to 5 minutes, then the normal prompt shows on the PC). Settings → *Send alerts* can limit pushes to Away mode only.

### Ask Claude from the phone
Add your project folders in **Settings → Claude projects**, then use the **Claude** tab. Pick a mode:
- *Ask first*: anything needing permission is refused (nobody is at the PC to approve), so it's best for questions.
- *Plan only*: reads and plans, changes nothing.
- *Allow edits*: may edit files in that folder.
- *Auto*: Claude Code's auto mode.

"Continue last run" resumes the same conversation.

### Updates (automatic)
Both apps check GitHub for a new release every few hours.

- **PC:** Settings → **Updates** shows what's new, and Nova tells you. By default it **installs itself** the next time nothing is running (no question in progress, no Claude task, no pending approval): it downloads the new Tether-PC.zip, closes, swaps the files and opens again. Your settings, pairing, memory, lists and history are kept. You can also say *"Nova, check for updates"* or *"update yourself"*, or turn automatic installs off in Settings.
- **Phone:** the app updates itself when you open it. The first time, Android asks you to allow Tether to install apps (*Allow from this source*); after that updates go through by themselves, and a notification says when it's done. Settings → *check for an app update* checks right away.
- A source copy updates its files from the release; a `git clone` uses `git pull --ff-only`, so local changes are never overwritten.

**Publishing a new version** (for the maintainer): commit nothing by hand, just run

```powershell
python tools/release.py "What's new in this version"
```

It raises the version (`--minor` / `--major` for bigger steps), builds **Tether.apk** (`build-android.ps1`: JDK + Android SDK, no Gradle) and **Tether-PC.zip** (`build-pc.ps1`: embeddable Python + the C# compiler that ships with Windows), commits, pushes and creates the GitHub release with both files, which every copy updates to. The APK signing key is kept outside the repo in `%USERPROFILE%\.tether\tether-release.keystore`: back it up, because phones only accept updates signed with the same key.

---

## Use it away from home (free): Tailscale

On home Wi-Fi Tether works out of the box. To reach your PC from anywhere, and to unlock the full clipboard features (see below), use [Tailscale](https://tailscale.com) (free for personal use):

1. Install Tailscale on the PC and the phone, and sign in with the same account on both.
2. In the Tailscale admin console → **DNS**: turn on **MagicDNS** and **HTTPS certificates**.
3. On the PC: `tailscale serve --bg 8765`. It prints an address like `https://my-pc.tail1234.ts.net`.
4. Put that address in `pc/data/config.json` as `"public_url"` and restart Tether. The pairing QR now uses it. Pair the phone again.

---

## What works where (honest limits)

| | Home Wi-Fi (http) | Tailscale (https) or PC at localhost |
|---|---|---|
| PC → phone clipboard | Shows instantly in the list; tap **Copy** | Copied **automatically** while Tether is open |
| Phone → PC clipboard | Paste in the box, or send a photo | **Send my clipboard** reads it for you; option to send on open |
| Voice input | Android app ✓ · browser: keyboard mic | ✓ |
| Phone share menu ("Share → Send to PC") | Android app ✓ | Android app ✓ |
| Install as app | Android app · iPhone: Add to Home screen | same |

- **No app can read your phone's clipboard in the background.** Android 10+ and iOS block it for every app (including KDE Connect and Microsoft Phone Link). Tether gives you the fastest legal paths: the share menu, **Send my clipboard**, and auto-send when you open the app.
- The Android app copies PC clipboard items onto the phone automatically while it's open; Android doesn't let any app read the clipboard in the background.
- iPhone: no share-menu target for web apps; everything else works.
- Copying **files** in Explorer shows them on the phone as downloads (up to 20 at a time). They aren't kept after a restart.

---

## Privacy

- Nova's AI runs on **your Claude account** (same as Claude Code). What you ask her, screenshots she takes, the title of the window you have open, and file names she finds go to Anthropic like any Claude conversation.
- Her voice is generated by Microsoft's online speech service (the text of each reply is sent there). Choose "This device's own voice (offline)" in Settings to avoid that.
- Voice input on the **PC** (Hey Nova, the shortcut, the PC app's mic) is recognised **on your PC** by Whisper; the audio never leaves it. Only the words she heard go to Claude, like typing them. The speech engine and models are downloaded once from this project's GitHub release and from Hugging Face.
- Voice input in a **browser** uses the browser's speech service (Google on Chrome/Edge, Apple on Safari); the browser page's own "Hey Nova" sends audio there the whole time it's on.
- The **phone link** sends only the notifications of the apps you picked (app, sender, text), and the list of app names on the phone so you can pick, to your PC only, over your own network; the PC keeps them in memory, never on disk. When the Android app sends your voice to the PC to be heard, the audio goes only to your PC and is not saved.
- Weather comes from wttr.in (it sees your city, or guesses it from your internet address).
- Everything else (clipboard, files, memory, reminders, history) stays on your PC in `%LOCALAPPDATA%\Tether\data` (the app) or `pc/data/` (from source).
- The Android app talks only to your PC and to GitHub (for its updates). Finding your PC means asking each address on your own Wi-Fi "are you Tether?"; nothing leaves your network.

## Security

- The pairing code in the QR gives **full control of your PC**. It lives only in `config.json` in the data folder (git-ignored) and on paired devices. The 6-digit phone code works once, for 5 minutes, and dies after 5 wrong tries. Don't share screenshots of the QR. To revoke every device: delete `"token"` from `config.json` and restart; a new one is generated.
- The firewall rule only opens the port on **private** networks.
- Only you can add **quick actions** (in `config.json`). The phone can't run arbitrary commands.
- Shutdown/restart wait 30 s and can be cancelled. Power and End-process can be turned off (`allow_power`, `allow_kill_process`).
- ntfy only ever receives notification text. The Allow/Deny buttons in notifications carry a **one-time code for that single request**, never your pairing code.

## Settings (`pc/data/config.json`)

| Key | Default | Meaning |
|---|---|---|
| `port` | `8765` | Port the server listens on |
| `public_url` | `""` | Your Tailscale (or other HTTPS) address |
| `ntfy.server` / `ntfy.topic` | `ntfy.sh` / random | Where alerts go (self-host ntfy if you like) |
| `ntfy.action_buttons` | `true` | Allow/Deny buttons in permission alerts |
| `push_when` | `always` | `always` or `away` |
| `receive_dir` | `~/Downloads/Tether` | Where files from the phone are saved |
| `clipboard_sync` | `true` | Share the PC clipboard |
| `clipboard_history` | `60` | Items kept |
| `claude_approval_timeout` | `300` | Seconds a permission request waits for the phone |
| `claude_projects` | `[]` | Folders the phone may start Claude in |
| `quick_actions` | 3 examples | `{"name": "...", "command": "..."}` buttons on the PC tab |
| `allow_power` / `allow_kill_process` | `true` | Turn those features off |
| `update.auto_check` / `auto_install` | `true` / `true` | Look for new releases; install them by itself when idle |
| `update.repo` | `Dolseca/tether` | Where updates come from |
| `assistant.name` / `user_name` | `Nova` / `""` | Her name, and what she calls you |
| `assistant.voice` / `rate` / `pitch` | Ava, `+12%`, `-2Hz` | Her voice |
| `assistant.model` | `auto` | `auto` (fast, smarter when needed), `haiku`, `sonnet` or `opus` |
| `assistant.personality` | `classic` | `classic`, `butler`, `bestie`, `sassy`, `minimal` |
| `assistant.hotkey` | `ctrl+alt+n` | Shortcut: a chime, then she listens (empty = off) |
| `assistant.listen.wake` | `false` | Listen for "Hey Nova" on the PC in the background |
| `assistant.listen.model` | `small` | PC speech recognition: `base` (fast), `small` (accurate), `medium` (most accurate) |
| `assistant.listen.follow_up` | `true` | Keep listening a few seconds after she asks you something |
| `assistant.briefing_time` | `""` | e.g. `"08:00"`: she gives your briefing by herself |
| `assistant.alerts` | all `true` | `battery`, `disk`, `cpu`, `downloads` |
| `assistant.downloads_dir` | `""` | Folder watched for finished downloads (empty = Downloads) |
| `assistant.speak_on_pc` / `announce` | `false` / `true` | Speak on PC speakers; say alerts out loud |
| `assistant.location` | `""` | City for weather (empty = automatic) |
| `assistant.idle_minutes` | `30` | After this long unused she starts a fresh conversation |

## Project layout

```
pc/            Python server (aiohttp)
  server.py    HTTP + WebSocket API, pairing, static files
  assistant.py Nova: instant commands, routines, lists, the Claude brains, reminders, alerts, briefings
  tools.py     The PC tools her AI can use
  mcp.py       The MCP endpoint that serves those tools to Claude
  updater.py   Auto-update from GitHub releases
  voice.py     Neural text-to-speech (edge-tts), PC speaker playback
  listen.py    "Hey Nova" on the PC: wake word + Whisper speech recognition (faster-whisper), dictation, GPU
  learn.py     What she learns: misheard words, names to listen for, habits for the quick buttons
  phone.py     The phone link: notifications, battery, ringer, calls, and commands for the phone
  activity.py  Your day on the PC (app in front, minutes, games) and game detection
  gpu.py       NVIDIA graphics card stats through the driver's NVML
  apps.py      Every app and game on the PC (Start menu, Steam, Epic, all drives), nicknames, drive labels
  clipboard_win.py, control.py, claude_bridge.py, push.py, config.py
web/           The app (plain HTML/CSS/JS, no build step): app.js, nova.js (voice, orb, HUD, wake word),
               android.js (bridges the Android app's mic, clipboard and notifications), PWA files
android/       The Android app (Java, no Gradle): WebView shell, pairing screen, share target, self-updater
desktop/       The Windows app: Tether.exe (C#, WebView2), installer, update swap script
build-android.ps1 / build-pc.ps1   Build dist/Tether.apk, dist/Tether-PC.zip and dist/Tether-Voice.zip
tests/         e2e_test.py: end-to-end test against a running server
hooks/         Claude Code hook script + installer
tools/         release.py: publish a new version
setup.ps1      One-time setup;  start-tether.bat  starts the server
```

## Troubleshooting

- **Phone can't connect:** same Wi-Fi? Windows network set to *Private*? A VPN on the PC can hide the right address; open `http://<PC's 192.168.x.x>:8765` directly, or use Tailscale.
- **No Claude alerts:** restart Claude Code after installing the hooks; Tether must be running.
- **Nova only answers simple commands:** Claude Code must be installed and signed in on the PC (`claude` in a terminal once).
- **No voice on the phone:** tap anything in the app once first (browsers block sound until you do), and check *Speak replies* is ticked.
- **Shortcut does nothing:** another app may own it; Settings shows "Not active". Pick another combination (e.g. `ctrl+alt+j`).
- **"Hey Nova" misses you (PC):** Settings shows what the listener is doing. Windows must allow desktop apps to use the microphone (Settings → Privacy → Microphone), and the right mic must be the Windows default. If she hears the wrong words, choose *Most accurate*.
- **"Open <game>" says it can't find it:** she rescans the drives by herself, but you can say "rescan my apps", or tell her which drive it's on ("it's on my games drive"). Next time it's instant.
- **Started twice:** don't run `start-tether.bat` (source) and the Tether app at the same time: they share port 8765, and the app would attach to the other copy.
- **Phone app can't find the PC:** both on the same Wi-Fi? Windows network *Private*, and Tether allowed through the firewall? Type the PC's address (Settings shows it) under *Type the address instead*.
- **PC app shows "Tether couldn't start":** the log is in `%LOCALAPPDATA%\Tether\server.log`; use the tray icon's *Restart Tether*.

## Ideas for later

Offline wake word that works with the app closed, fully offline voice (Piper), alerts in the Android app without ntfy (a background connection), quick-settings tile, notification mirroring from phone to PC, SMS from PC, macOS/Linux PC support, multiple PCs.

## Licence

MIT. See [LICENSE](LICENSE). Tether is not affiliated with Anthropic, ntfy or Tailscale.
