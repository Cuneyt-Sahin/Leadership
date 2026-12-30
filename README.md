# LEAD OR FOLD

A real-time multiplayer classroom game for a 15-minute leadership mini-lesson.
Students play on their phones; the host shows the projector dashboard.

- **Player view:** `/` (students scan the QR code)
- **Host view:** `/host?pin=1234` (or open `/host` and type the PIN)

Built with FastAPI and native WebSockets. Game state lives in memory. The frontend uses plain HTML, Tailwind from a CDN, and vanilla JS, so there is no build step.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/host?pin=1234`. If you open the host view on `localhost`, the QR code points to your machine's LAN IP, so phones on the same Wi-Fi can join. Campus Wi-Fi often blocks device-to-device traffic, so deploy the app for real classes.

**Test alone:** in the lobby, click **Demo / Test Mode**. It adds 4 bots that answer every question (sometimes too late, to show the penalty).

## Deploy (Render / Railway)

1. Push this folder to a GitHub repo.
2. Create a new **Web Service** and point it at the repo.
3. Build command: `pip install -r requirements.txt`
4. Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT` (the `Procfile` sets the same command)
5. Optional: set `HOST_PIN` to your own PIN.

Run **only one instance or worker**, because the game state lives in memory. On Render's free tier the service sleeps when idle, so open the site a minute before class.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `HOST_PIN` | `1234` | PIN for the host dashboard |
| `READING_SECONDS` | `4` | Read-only time before voting opens (buttons locked) |
| `QUESTION_SECONDS` | `18` | Voting time per scenario |
| `DEFAULT_LANG` | `en` | Starting language: `en` or `tr` |
| `PUBLIC_URL` | (auto) | Force the URL shown in the QR code, e.g. `https://lead-or-fold.onrender.com` |
| `SCENARIOS_FILE` | `scenarios.json` | Path to the scenarios file |

## Game flow (host)

Lobby → **Start Game** → Reading (4 s, buttons locked) → Voting (18 s timer) → Vote distribution + discussion prompt → **Show the Answer** (scores update, top 5 leaderboard with 🔥 streaks) → **Next Scenario** … → Final podium and class stats → **Start Final Reflection** (live poll on habits, bots vote too) → Play again.

- **Language:** the **EN / TR** switch in the host header changes the language for everyone, phones included. It works at any time, even mid-game. The default is English.
- `Space`, `Enter` or `→` triggers the main button, so a presentation clicker works. Press `M` to mute.
- Voting closes early when everyone has answered. **Close voting** ends it by hand.
- Click a player's name in the lobby to remove them (for example, a rude nickname).
- **Reset Game** keeps connected students, sets every score back to 100, removes bots, and reloads `scenarios.json`.

## Scoring

Everyone starts with 100 Trust Points. Nobody is eliminated.

| Answer | Points |
|---|---|
| Transformative (strong) option | +20, plus up to +5 for answering fast (counted from when voting opens, not from the reading phase) |
| Reactive option | −10 |
| No answer in time | −5 (indecision penalty) |

**Streaks:** each strong answer in a row adds 1 to a player's 🔥 streak. A reactive answer or no answer resets it to 0. Streaks of 2 or more show on the host's Top 5 and on the player's phone. Streaks don't add points.

## Editing scenarios

Edit `scenarios.json`. It holds `"scenarios"` (the list) and `"reflection"` (the final poll: a `question` and 2–6 `options`). Each scenario needs exactly one option with `"strong": true`:

```json
{
  "title":   { "en": "The Hero Trap", "tr": "Kahraman Tuzağı" },
  "dilemma": { "en": "A teammate is struggling…", "tr": "Bir takım arkadaşın zorlanıyor…" },
  "left":  { "text": { "en": "Take over…", "tr": "İşi devral…" }, "strong": false, "tag": "over_helping" },
  "right": { "text": { "en": "Spend 20 minutes pairing…", "tr": "20 dakika onunla çalış…" }, "strong": true, "tag": "coaching" },
  "insight": { "en": "Doing their work saves today…", "tr": "Onun işini yapmak bugünü kurtarır…" },
  "discussion": { "en": "(optional) custom discussion prompt", "tr": "(isteğe bağlı) özel tartışma sorusu" }
}
```

The optional `discussion` text replaces the automatic host prompt when the class is split. With no votes or a unanimous vote, the automatic message always shows.

Every text can be `{"en": ..., "tr": ...}` or a plain string. If the Turkish text is missing, the English one is shown. On-screen interface text lives in the `I18N` table at the top of the script in `static/host.html` and `static/player.html`.

Changes load on server restart or when you click **Reset Game**. If the file has an error, the dashboard shows it and keeps the old scenarios.

**Tags and archetypes.** Each player's archetype comes from the tags of the options they chose:

| Tags | Archetype |
|---|---|
| `coaching`, `realistic_optimism` (also `empathy`, `inclusive`, `collaborative`) | Empathetic Strategist |
| `challenger`, `culture` (also `accountability`) | Courageous Challenger |
| `decisive`, `boundary_setter` | Decisive Navigator |
| `groupthink`, `people_pleaser`, `toxic_positivity` | Harmony Keeper |
| `over_helping` (also `command`) | Command & Control |
| `cautious`, `passive` | Cautious Analyst |

A player who picks the strong option at least 80% of the time (5 of 6) becomes a **Transformational Catalyst**. A player who never answers becomes a **Silent Observer**. To change these, edit `TAG_GROUPS` and `ARCHETYPES` in `main.py`.

## Reconnection

Each phone stores its player ID and nickname in `localStorage`. After a refresh, a screen lock, a network change or even a server restart, the phone reconnects to the same player. When the phone wakes up, it checks the socket and quickly replaces it if the connection has died. Scores survive as long as the server process keeps running.
