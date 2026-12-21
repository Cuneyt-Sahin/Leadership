"""LEAD OR FOLD: real-time multiplayer classroom leadership game.

Single FastAPI process, in-memory state, one active game session.
Run:  uvicorn main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import random
import re
import socket
import time
import uuid
from pathlib import Path

import qrcode
import qrcode.image.svg
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SCENARIOS_FILE = Path(os.environ.get("SCENARIOS_FILE", BASE_DIR / "scenarios.json"))

HOST_PIN = os.environ.get("HOST_PIN", "1234")
READING_SECONDS = float(os.environ.get("READING_SECONDS", "4"))
QUESTION_SECONDS = int(os.environ.get("QUESTION_SECONDS", "18"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
LANGS = ("en", "tr")
DEFAULT_LANG = os.environ.get("DEFAULT_LANG", "en") if os.environ.get("DEFAULT_LANG", "en") in LANGS else "en"

START_SCORE = 100
STRONG_POINTS = 20
SPEED_BONUS_MAX = 5
WEAK_POINTS = -10
NO_ANSWER_POINTS = -5
MAX_NAME_LEN = 16
PID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

BOT_NAMES = [
    "Bot Ada", "Bot Kofi", "Bot Mei", "Bot Lucas", "Bot Zara", "Bot Omar",
    "Bot Ines", "Bot Raj", "Bot Sofia", "Bot Kenji", "Bot Amara", "Bot Leo",
]

DEFAULT_REFLECTION = {
    "question": {"en": "Which habit will you try in your next group project?",
                 "tr": "Bir sonraki grup projende hangi alışkanlığı deneyeceksin?"},
    "options": [
        {"en": "Coach instead of taking over", "tr": "İşi devralmak yerine koçluk yap"},
        {"en": "Challenge polite silence", "tr": "Kibar sessizliği sorgula"},
        {"en": "Address toxic behavior early", "tr": "Zehirli davranışa erken müdahale et"},
        {"en": "Push back with clear trade-offs", "tr": "Bedelini net göstererek itiraz et"},
    ],
}

# ---------------------------------------------------------------------------
# Leadership archetypes: each option tag feeds one "style" bucket.
# Strong tags -> heart / challenger / drive.  Reactive tags -> harmony / control / caution.
# Tags not listed here are ignored by the archetype calculation.
# ---------------------------------------------------------------------------
TAG_GROUPS = {
    # strong
    "coaching": "heart",
    "realistic_optimism": "heart",
    "empathy": "heart",
    "inclusive": "heart",
    "collaborative": "heart",
    "challenger": "challenger",
    "culture": "challenger",
    "accountability": "challenger",
    "decisive": "drive",
    "boundary_setter": "drive",
    # reactive
    "groupthink": "harmony",
    "people_pleaser": "harmony",
    "toxic_positivity": "harmony",
    "over_helping": "control",
    "command": "control",
    "cautious": "caution",
    "passive": "caution",
}
GROUP_PRIORITY = ["heart", "challenger", "drive", "harmony", "caution", "control"]  # tie-break order
CATALYST_RATIO = 0.8  # share of strong answers needed for the top archetype
ARCHETYPES = {
    "catalyst": {
        "en": ("Transformational Catalyst",
               "You picked the stronger move almost every time. People would follow you into any deadline."),
        "tr": ("Dönüştürücü Katalizör",
               "Neredeyse her seferinde güçlü hamleyi seçtin. İnsanlar seni her teslim tarihine kadar takip eder."),
    },
    "heart": {
        "en": ("Empathetic Strategist",
               "You grow people instead of rescuing them, and you stay honest when things get hard."),
        "tr": ("Empatik Stratejist",
               "İnsanları kurtarmak yerine onları geliştiriyorsun ve işler zorlaşınca da dürüst kalıyorsun."),
    },
    "challenger": {
        "en": ("Courageous Challenger",
               "You break polite silence and protect team culture, even when it's awkward."),
        "tr": ("Cesur Sorgulayıcı",
               "Kibar sessizliği bozuyor ve takım kültürünü koruyorsun, ortam gerilse bile."),
    },
    "drive": {
        "en": ("Decisive Navigator",
               "You make the call, show the trade-offs, and keep the ship moving."),
        "tr": ("Kararlı Kaptan",
               "Kararı veriyor, bedelini gösteriyor ve gemiyi yürütüyorsun."),
    },
    "harmony": {
        "en": ("Harmony Keeper",
               "You keep everyone happy today. Try a little more honest friction tomorrow."),
        "tr": ("Uyum Bekçisi",
               "Bugün herkesi mutlu ediyorsun. Yarın biraz daha dürüst bir tartışmayı dene."),
    },
    "control": {
        "en": ("Command & Control",
               "You jump in and get it done yourself. Remember, heroes don't scale."),
        "tr": ("Komuta ve Kontrol",
               "Hemen atlayıp işi kendin bitiriyorsun. Unutma, tek kişilik kahramanlık takımı büyütmez."),
    },
    "caution": {
        "en": ("Cautious Analyst",
               "You avoid risky moves, but waiting and ignoring are decisions too."),
        "tr": ("Temkinli Analist",
               "Riskli hamlelerden kaçınıyorsun. Ama beklemek ve görmezden gelmek de birer karardır."),
    },
    "ghost": {
        "en": ("Silent Observer",
               "You watched more than you voted. Next time, step in and lead!"),
        "tr": ("Sessiz Gözlemci",
               "Oy vermekten çok izledin. Bir dahaki sefere öne çık ve liderlik et!"),
    },
}

PROMPTS = {
    "en": {
        "none": "Nobody voted! Which option feels more natural, and why?",
        "all": "Everyone chose {side}! Who can argue for {other}?",
        "tie": "A perfect split! One volunteer from each side: defend your choice.",
        "minority": "Ask the minority ({side}, {pct}%): Why did you choose this?",
        "left": "LEFT", "right": "RIGHT",
    },
    "tr": {
        "none": "Kimse oy vermedi! Hangi seçenek daha doğal geliyor, neden?",
        "all": "Herkes {side} dedi! Kim {other} seçeneğini savunabilir?",
        "tie": "Tam yarı yarıya! Her taraftan bir gönüllü: seçimini savun.",
        "minority": "Azınlığa sor ({side}, %{pct}): Neden bunu seçtin?",
        "left": "SOL", "right": "SAĞ",
    },
}


def loc(value, lang: str) -> str:
    """Text in scenarios.json can be a plain string or {"en": "...", "tr": "..."}."""
    if isinstance(value, dict):
        return str(value.get(lang) or value.get("en") or next(iter(value.values()), ""))
    return str(value)


def _check_text(value, where: str) -> None:
    if isinstance(value, str) and value.strip():
        return
    if isinstance(value, dict) and isinstance(value.get("en"), str) and value["en"].strip():
        return
    raise ValueError(f"{where} must be text or {{\"en\": ..., \"tr\": ...}} with an \"en\" entry")


def load_config() -> tuple[list[dict], dict]:
    """Load scenarios.json. Accepts a bare list or {"scenarios": [...], "reflection": {...}}."""
    with open(SCENARIOS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    reflection = DEFAULT_REFLECTION
    if isinstance(data, dict):
        reflection = data.get("reflection") or DEFAULT_REFLECTION
        data = data.get("scenarios", [])
    if not isinstance(data, list) or not data:
        raise ValueError("scenarios.json must contain a non-empty list of scenarios")
    for i, sc in enumerate(data, 1):
        for key in ("title", "dilemma", "left", "right", "insight"):
            if key not in sc:
                raise ValueError(f"Scenario {i} is missing '{key}'")
        for key in ("title", "dilemma", "insight"):
            _check_text(sc[key], f"Scenario {i} '{key}'")
        for side in ("left", "right"):
            if "text" not in sc[side]:
                raise ValueError(f"Scenario {i} {side} option is missing 'text'")
            _check_text(sc[side]["text"], f"Scenario {i} {side} text")
            sc[side]["strong"] = bool(sc[side].get("strong", False))
            sc[side].setdefault("tag", "")
        if sc["left"]["strong"] == sc["right"]["strong"]:
            raise ValueError(f"Scenario {i}: exactly one option must have \"strong\": true")
    opts = reflection.get("options") if isinstance(reflection, dict) else None
    if not reflection.get("question") or not isinstance(opts, list) or not 2 <= len(opts) <= 6:
        raise ValueError("reflection needs a 'question' and 2-6 'options'")
    _check_text(reflection["question"], "reflection question")
    for o in opts:
        _check_text(o, "reflection option")
    return data, {"question": reflection["question"], "options": opts}


def lan_ip() -> str | None:
    """Best-effort LAN IP, so a host opened on localhost still gets a phone-usable QR code."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent for UDP connect
        ip = s.getsockname()[0]
        s.close()
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


def clean_name(raw) -> str:
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    return name[:MAX_NAME_LEN]


class Game:
    def __init__(self) -> None:
        self.players: dict[str, dict] = {}
        self.player_sockets: dict[str, set[WebSocket]] = {}
        self.host_sockets: set[WebSocket] = set()
        self.tasks: set[asyncio.Task] = set()
        self.notice = ""
        self.lang = DEFAULT_LANG
        self.scenarios, self.reflection = load_config()
        self._reset_round_state()

    def t(self, value) -> str:
        return loc(value, self.lang)

    # ------------------------------------------------------------------ state
    def _reset_round_state(self) -> None:
        # lobby | reading | question | reveal | insight | final | reflection
        self.phase = "lobby"
        self.q = -1
        self.round_id = 0
        self.deadline = 0.0
        self.started_at = 0.0
        self.answers: dict[str, dict] = {}
        self.eligible: set[str] = set()
        self.dist: dict = {}
        self.history: list[dict] = []
        self.refl_votes: dict[str, int] = {}

    def scenario(self) -> dict:
        return self.scenarios[self.q]

    def strong_side(self) -> str:
        return "left" if self.scenario()["left"]["strong"] else "right"

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _cancel_tasks(self) -> None:
        for t in list(self.tasks):
            t.cancel()
        self.tasks.clear()

    # ---------------------------------------------------------------- players
    def _unique_name(self, name: str, pid: str) -> str:
        taken = {p["name"].lower() for p in self.players.values() if p["id"] != pid}
        base, n, candidate = name, 2, name
        while candidate.lower() in taken:
            suffix = f" {n}"
            candidate = base[: MAX_NAME_LEN - len(suffix)] + suffix
            n += 1
        return candidate

    @staticmethod
    def _fresh_stats() -> dict:
        return {"score": START_SCORE, "tags": [], "strong": 0, "answered": 0,
                "streak": 0, "best_streak": 0, "last": None}

    def _new_player(self, pid: str, name: str, bot: bool = False) -> dict:
        p = {"id": pid, "name": self._unique_name(name, pid), "bot": bot,
             "joined_at": time.time(), **self._fresh_stats()}
        self.players[pid] = p
        if self.phase in ("reading", "question"):
            self.eligible.add(pid)  # late joiners can still answer the live question
        return p

    def join(self, pid, name, ws: WebSocket) -> str | None:
        pid = str(pid or "")
        if not PID_RE.match(pid):
            pid = uuid.uuid4().hex
        if pid not in self.players:
            name = clean_name(name)
            if not name:
                return None
            self._new_player(pid, name)
        self.player_sockets.setdefault(pid, set()).add(ws)
        return pid

    def detach(self, pid: str, ws: WebSocket) -> None:
        socks = self.player_sockets.get(pid)
        if socks:
            socks.discard(ws)
            if not socks:
                self.player_sockets.pop(pid, None)

    def connected(self, pid: str) -> bool:
        p = self.players.get(pid)
        return bool(p and (p["bot"] or self.player_sockets.get(pid)))

    async def remove_player(self, pid: str, kicked: bool = False) -> None:
        self.players.pop(pid, None)
        self.eligible.discard(pid)
        self.answers.pop(pid, None)
        self.refl_votes.pop(pid, None)
        socks = self.player_sockets.pop(pid, set())
        if kicked:
            for ws in list(socks):
                await self._send(ws, {"type": "kicked"})
        self._maybe_auto_close()

    def add_bots(self, n: int = 4) -> None:
        used = {p["name"] for p in self.players.values()}
        free = [b for b in BOT_NAMES if b not in used] or [f"Bot {random.randint(100, 999)}"]
        for name in free[:n]:
            self._new_player("bot-" + uuid.uuid4().hex[:12], name, bot=True)
        if self.phase == "question":
            self._schedule_bots()
        elif self.phase == "reflection":
            self._schedule_bot_reflection()

    def ranking(self):
        ordered = sorted(self.players.values(), key=lambda p: (-p["score"], p["joined_at"]))
        ranks, prev, rank = {}, None, 0
        for i, p in enumerate(ordered):
            if p["score"] != prev:
                rank, prev = i + 1, p["score"]
            ranks[p["id"]] = rank
        return ordered, ranks

    # ------------------------------------------------------------- game flow
    def start_question(self) -> None:
        """Show the scenario in a short read-only 'reading' phase, then open voting."""
        self.phase = "reading"
        self.round_id += 1
        self.answers = {}
        self.dist = {}
        self.eligible = set(self.players)
        self.deadline = time.monotonic() + READING_SECONDS
        rid = self.round_id

        async def open_later():
            await asyncio.sleep(READING_SECONDS)
            if self.round_id == rid and self.phase == "reading":
                self.open_voting()
                await self.broadcast()

        self._spawn(open_later())

    def open_voting(self) -> None:
        self.phase = "question"
        self.started_at = time.monotonic()  # speed bonus counts from here
        self.deadline = self.started_at + QUESTION_SECONDS
        rid = self.round_id

        async def timer():
            await asyncio.sleep(QUESTION_SECONDS + 0.25)
            if self.round_id == rid and self.phase == "question":
                self.close_voting()
                await self.broadcast()

        self._spawn(timer())
        self._schedule_bots()

    def _schedule_bots(self) -> None:
        rid = self.round_id
        for p in list(self.players.values()):
            if not p["bot"] or p["id"] in self.answers:
                continue
            if random.random() < 0.08:
                continue  # occasionally a bot "freezes" -> tests the indecision penalty

            async def bot_answer(pid=p["id"]):
                await asyncio.sleep(random.uniform(1.0, QUESTION_SECONDS * 0.8))
                if self.round_id != rid or self.phase != "question":
                    return
                strong = self.strong_side()
                weak = "right" if strong == "left" else "left"
                if self.answer(pid, strong if random.random() < 0.65 else weak):
                    await self.broadcast()

            self._spawn(bot_answer())

    def answer(self, pid: str, side: str) -> bool:
        if self.phase != "question" or side not in ("left", "right"):
            return False
        if pid not in self.players or pid in self.answers:
            return False
        self.eligible.add(pid)
        self.answers[pid] = {"side": side, "elapsed": time.monotonic() - self.started_at}
        self._maybe_auto_close()
        return True

    def _maybe_auto_close(self) -> None:
        if self.phase != "question":
            return
        expected = self.eligible & set(self.players)
        if expected and expected <= set(self.answers):
            self.close_voting()

    def close_voting(self) -> None:
        if self.phase != "question":
            return
        self.phase = "reveal"
        self.round_id += 1  # invalidate timer + pending bots
        left = sum(1 for a in self.answers.values() if a["side"] == "left")
        right = sum(1 for a in self.answers.values() if a["side"] == "right")
        voted = left + right
        left_pct = round(100 * left / voted) if voted else 0
        right_pct = (100 - left_pct) if voted else 0
        no_answer = len((self.eligible & set(self.players)) - set(self.answers))
        self.dist = {"left": left, "right": right, "voted": voted, "none": no_answer,
                     "left_pct": left_pct, "right_pct": right_pct}

    def _discussion_prompt(self) -> str:
        d = self.dist
        if self.scenario().get("discussion"):
            return self.t(self.scenario()["discussion"])
        p = PROMPTS[self.lang]
        if d["voted"] == 0:
            return p["none"]
        if d["left"] == 0 or d["right"] == 0:
            side, other = ("left", "right") if d["left"] else ("right", "left")
            return p["all"].format(side=p[side], other=p[other])
        if d["left"] == d["right"]:
            return p["tie"]
        side, pct = ("left", d["left_pct"]) if d["left"] < d["right"] else ("right", d["right_pct"])
        return p["minority"].format(side=p[side], pct=pct)

    def reveal_insight(self) -> None:
        if self.phase != "reveal":
            return
        sc = self.scenario()
        strong = self.strong_side()
        for pid in self.eligible:
            p = self.players.get(pid)
            if not p:
                continue
            a = self.answers.get(pid)
            bonus = 0
            if a is None:
                delta, kind = NO_ANSWER_POINTS, "none"
                p["streak"] = 0
            else:
                p["answered"] += 1
                p["tags"].append(sc[a["side"]].get("tag", ""))
                if a["side"] == strong:
                    frac = max(0.0, 1 - a["elapsed"] / QUESTION_SECONDS)
                    bonus = round(SPEED_BONUS_MAX * frac)
                    delta, kind = STRONG_POINTS + bonus, "strong"
                    p["strong"] += 1
                    p["streak"] += 1
                    p["best_streak"] = max(p["best_streak"], p["streak"])
                else:
                    delta, kind = WEAK_POINTS, "weak"
                    p["streak"] = 0
            p["score"] += delta
            p["last"] = {"q": self.q, "delta": delta, "kind": kind, "bonus": bonus}
        d = self.dist
        strong_votes = d[strong]
        self.history.append({
            "q": self.q, "voted": d["voted"], "left_pct": d["left_pct"],
            "right_pct": d["right_pct"], "strong_votes": strong_votes,
            "strong_pct": round(100 * strong_votes / d["voted"]) if d["voted"] else 0,
        })
        self.phase = "insight"

    def next_step(self) -> None:
        if self.phase != "insight":
            return
        if self.q + 1 < len(self.scenarios):
            self.q += 1
            self.start_question()
        else:
            self.phase = "final"

    # ------------------------------------------------------------ reflection
    def start_reflection(self) -> None:
        if self.phase != "final":
            return
        self.phase = "reflection"
        self._schedule_bot_reflection()

    def _schedule_bot_reflection(self) -> None:
        n = len(self.reflection["options"])
        for p in list(self.players.values()):
            if not p["bot"] or p["id"] in self.refl_votes:
                continue

            async def bot_vote(pid=p["id"]):
                await asyncio.sleep(random.uniform(1.0, 6.0))
                if self.phase == "reflection" and self.reflect_vote(pid, random.randrange(n)):
                    await self.broadcast()

            self._spawn(bot_vote())

    def reflect_vote(self, pid: str, idx) -> bool:
        if self.phase != "reflection" or pid not in self.players or pid in self.refl_votes:
            return False
        if not isinstance(idx, int) or not 0 <= idx < len(self.reflection["options"]):
            return False
        self.refl_votes[pid] = idx
        return True

    def reflection_results(self) -> dict:
        counts = [0] * len(self.reflection["options"])
        for idx in self.refl_votes.values():
            counts[idx] += 1
        total = sum(counts)
        return {
            "question": self.t(self.reflection["question"]),
            "options": [{"text": self.t(o), "count": c, "pct": round(100 * c / total) if total else 0}
                        for o, c in zip(self.reflection["options"], counts)],
            "voted": total,
            "total": len(self.players),
        }

    def reset(self) -> None:
        self._cancel_tasks()
        try:
            self.scenarios, self.reflection = load_config()
            self.notice = ""
        except Exception as e:  # keep the previous scenarios if the file is broken
            self.notice = f"scenarios.json not reloaded: {e}"
        # Keep connected humans (scores reset), drop bots and disconnected ghosts.
        keep = {}
        for pid, p in self.players.items():
            if not p["bot"] and self.player_sockets.get(pid):
                p.update(self._fresh_stats())
                keep[pid] = p
        self.players = keep
        self._reset_round_state()

    # ------------------------------------------------------------- summaries
    def archetype(self, p: dict) -> dict:
        if p["answered"] == 0:
            key = "ghost"
        elif len(self.history) >= 4 and p["strong"] >= CATALYST_RATIO * len(self.history):
            key = "catalyst"
        else:
            counts = {g: 0 for g in GROUP_PRIORITY}
            for tag in p["tags"]:
                g = TAG_GROUPS.get(tag)
                if g:
                    counts[g] += 1
            key = max(GROUP_PRIORITY, key=lambda g: (counts[g], -GROUP_PRIORITY.index(g)))
            if counts[key] == 0:
                key = "drive"
        name, desc = ARCHETYPES[key][self.lang]
        return {"name": name, "desc": desc, "key": key}

    def final_stats(self) -> dict:
        scores = [p["score"] for p in self.players.values()]
        stats: dict = {"avg_score": round(sum(scores) / len(scores)) if scores else START_SCORE,
                 "players": len(scores), "questions": len(self.history)}
        hist = [h for h in self.history if h["voted"]]
        if hist:
            md = min(hist, key=lambda h: abs(h["left_pct"] - 50))
            stats["most_divided"] = {"title": self.t(self.scenarios[md["q"]]["title"]), "left_pct": md["left_pct"],
                                     "right_pct": md["right_pct"]}
            tough = min(hist, key=lambda h: h["strong_pct"])
            stats["toughest"] = {"title": self.t(self.scenarios[tough["q"]]["title"]), "strong_pct": tough["strong_pct"]}
            total = sum(h["voted"] for h in hist)
            stats["strong_rate"] = round(100 * sum(h["strong_votes"] for h in hist) / total)
        best = max(self.players.values(), key=lambda p: (p["best_streak"], -p["joined_at"]), default=None)
        if best and best["best_streak"] >= 2:
            stats["best_streak"] = {"name": best["name"], "streak": best["best_streak"]}
        return stats

    # ------------------------------------------------------------- snapshots
    def _scenario_public(self) -> dict:
        sc = self.scenario()
        return {"title": self.t(sc["title"]), "dilemma": self.t(sc["dilemma"]),
                "left": self.t(sc["left"]["text"]), "right": self.t(sc["right"]["text"])}

    def host_state(self) -> dict:
        ordered, ranks = self.ranking()
        st = {
            "type": "state", "role": "host", "phase": self.phase, "lang": self.lang,
            "q_index": self.q, "q_total": len(self.scenarios),
            "duration": QUESTION_SECONDS, "reading_duration": READING_SECONDS,
            "notice": self.notice,
            "players": [
                {"id": p["id"], "name": p["name"], "score": p["score"], "bot": p["bot"],
                 "connected": self.connected(p["id"])}
                for p in sorted(self.players.values(), key=lambda p: p["joined_at"])
            ],
        }
        if self.phase in ("reading", "question", "reveal", "insight"):
            st["scenario"] = self._scenario_public()
        if self.phase in ("reading", "question"):
            st["remaining"] = self.remaining()
            st["answered"] = len(self.answers)
            st["expected"] = len(self.eligible & set(self.players))
        if self.phase in ("reveal", "insight"):
            st["dist"] = self.dist
            st["discussion"] = self._discussion_prompt()
        if self.phase == "insight":
            st["strong_side"] = self.strong_side()
            st["insight"] = self.t(self.scenario()["insight"])
            st["leaderboard"] = [
                {"name": p["name"], "score": p["score"], "rank": ranks[p["id"]], "bot": p["bot"],
                 "streak": p["streak"],
                 "delta": p["last"]["delta"] if p["last"] and p["last"]["q"] == self.q else None}
                for p in ordered[:5]
            ]
        if self.phase == "final":
            st["podium"] = [
                {"name": p["name"], "score": p["score"], "rank": ranks[p["id"]],
                 "archetype": self.archetype(p)["name"]}
                for p in ordered[:3]
            ]
            st["leaderboard"] = [
                {"name": p["name"], "score": p["score"], "rank": ranks[p["id"]]}
                for p in ordered[3:10]
            ]
            st["stats"] = self.final_stats()
        if self.phase == "reflection":
            st["reflection"] = self.reflection_results()
        return st

    def player_state(self, pid: str, ordered, ranks) -> dict:
        p = self.players[pid]
        st = {
            "type": "state", "role": "player", "phase": self.phase, "lang": self.lang,
            "q_index": self.q, "q_total": len(self.scenarios),
            "duration": QUESTION_SECONDS, "reading_duration": READING_SECONDS,
            "me": {"id": pid, "name": p["name"], "score": p["score"], "streak": p["streak"],
                   "rank": ranks.get(pid), "total": len(ordered)},
        }
        my = self.answers.get(pid, {}).get("side")
        if self.phase in ("reading", "question"):
            st["question"] = self._scenario_public()
            st["remaining"] = self.remaining()
            st["my_answer"] = my
        elif self.phase in ("reveal", "insight"):
            st["question"] = {"title": self.t(self.scenario()["title"])}
            st["my_answer"] = my
            st["eligible"] = pid in self.eligible
        if self.phase == "insight":
            st["strong_side"] = self.strong_side()
            st["result"] = p["last"] if p["last"] and p["last"]["q"] == self.q else None
        if self.phase in ("final", "reflection"):
            st["archetype"] = self.archetype(p)
            st["strong"] = p["strong"]
            st["answered"] = p["answered"]
            st["best_streak"] = p["best_streak"]
        if self.phase == "reflection":
            st["reflection"] = {"question": self.t(self.reflection["question"]),
                                "options": [self.t(o) for o in self.reflection["options"]],
                                "my_vote": self.refl_votes.get(pid)}
        return st

    # ------------------------------------------------------------ messaging
    @staticmethod
    async def _send(ws: WebSocket, data: dict) -> None:
        try:
            await asyncio.wait_for(ws.send_json(data), timeout=5)
        except Exception:
            pass

    async def broadcast(self) -> None:
        coros = []
        host = self.host_state()
        coros += [self._send(ws, host) for ws in list(self.host_sockets)]
        ordered, ranks = self.ranking()
        for pid, socks in list(self.player_sockets.items()):
            if pid not in self.players:
                continue
            st = self.player_state(pid, ordered, ranks)
            coros += [self._send(ws, st) for ws in list(socks)]
        if coros:
            await asyncio.gather(*coros)

    async def handle_host(self, msg: dict) -> None:
        action = msg.get("action")
        if action == "start" and self.phase == "lobby":
            self.q = 0
            self.start_question()
        elif action == "close":
            self.close_voting()
        elif action == "insight":
            self.reveal_insight()
        elif action == "next":
            self.next_step()
        elif action == "reflect":
            self.start_reflection()
        elif action == "podium" and self.phase == "reflection":
            self.phase = "final"
        elif action == "reset":
            self.reset()
        elif action == "lang" and msg.get("lang") in LANGS:
            self.lang = msg["lang"]
        elif action == "demo":
            self.add_bots(4)
        elif action == "kick":
            await self.remove_player(str(msg.get("player_id", "")), kicked=True)
        else:
            return
        await self.broadcast()


app = FastAPI(title="LEAD OR FOLD")
game = Game()
NO_CACHE = {"Cache-Control": "no-store"}


@app.get("/")
async def player_page():
    return FileResponse(STATIC_DIR / "player.html", headers=NO_CACHE)


@app.get("/host")
async def host_page():
    return FileResponse(STATIC_DIR / "host.html", headers=NO_CACHE)


@app.get("/healthz")
async def healthz():
    return {"ok": True, "players": len(game.players), "phase": game.phase}


@app.get("/api/info")
async def info(request: Request):
    ip = lan_ip()
    port = request.url.port
    lan_url = f"http://{ip}{':' + str(port) if port else ''}/" if ip else None
    return JSONResponse({"public_url": PUBLIC_URL + "/" if PUBLIC_URL else None, "lan_url": lan_url,
                         "lang": game.lang})


@app.get("/qr.svg")
async def qr_svg(data: str = "/"):
    qr = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data[:500])
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=3600"})


async def _receive_json(ws: WebSocket) -> dict:
    raw = await ws.receive_text()
    try:
        msg = json.loads(raw)
        return msg if isinstance(msg, dict) else {}
    except ValueError:
        return {}


@app.websocket("/ws/host")
async def ws_host(ws: WebSocket):
    await ws.accept()
    if ws.query_params.get("pin", "") != HOST_PIN:
        await game._send(ws, {"type": "auth_error"})
        await ws.close(code=4401)
        return
    game.host_sockets.add(ws)
    await game._send(ws, game.host_state())
    try:
        while True:
            msg = await _receive_json(ws)
            if msg.get("type") == "ping":
                await game._send(ws, {"type": "pong"})
            elif "action" in msg:
                await game.handle_host(msg)
    except WebSocketDisconnect:
        pass
    finally:
        game.host_sockets.discard(ws)


@app.websocket("/ws/player")
async def ws_player(ws: WebSocket):
    await ws.accept()
    pid: str | None = None
    try:
        while True:
            msg = await _receive_json(ws)
            kind = msg.get("type")
            if kind == "ping":
                await game._send(ws, {"type": "pong"})
            elif kind == "hello":
                if pid:
                    game.detach(pid, ws)
                pid = game.join(msg.get("player_id"), msg.get("name"), ws)
                if pid is None:
                    await game._send(ws, {"type": "need_name"})
                    continue
                await game._send(ws, {"type": "welcome", "player_id": pid})
                await game.broadcast()
            elif kind == "answer" and pid:
                if game.answer(pid, msg.get("side")):
                    await game.broadcast()
            elif kind == "reflect" and pid:
                if game.reflect_vote(pid, msg.get("option")):
                    await game.broadcast()
            elif kind == "leave" and pid:
                await game.remove_player(pid)
                pid = None
                await game.broadcast()
    except WebSocketDisconnect:
        pass
    finally:
        if pid:
            game.detach(pid, ws)
            await game.broadcast()
