"""لعبة المافيا على عدة هواتف (شبكة محلية)
التشغيل:  python mafia_server.py   ثم افتح العنوان الظاهر من كل هاتف
"""
import json
import os
import random
import socket
import threading
import traceback
import time
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KILLER, DOCTOR, SNIPER, CITIZEN = "القاتل", "الدكتور", "القناص", "مواطن"
DETECTIVE, JESTER, MAYOR, GUARD, WITNESS = "المحقق", "المهرج", "العمدة", "الحارس", "الشاهد"
PORT = int(os.environ.get("PORT", 8000))
ONLINE = "PORT" in os.environ  # يعمل على منصة سحابية
PAGES = [("roles", "🎭 الأدوار"), ("rules", "📜 القواعد"), ("fun", "✨ التجربة والتسلية"),
         ("players", "👥 اللاعبون")]
TOGGLES = {
    "roles": [("killers", "عدد القتلة"), ("doctor", "الدكتور"), ("sniper", "القناص"),
              ("detective", "المحقق"), ("jester", "المهرج"), ("mayor", "العمدة"),
              ("guard", "الحارس"),
              ("witness", "الشاهد"), ("lovers", "العاشقان (ارتباط سري)")],
    "rules": [("reveal_night", "كشف دور من يخرج ليلاً"), ("reveal", "كشف دور من يخرج بالتصويت"),
              ("minutes", "دقائق النقاش"), ("events", "أحداث ليلية عشوائية"),
              ("secret_vote", "تصويت سري"), ("night_timer", "مؤقت الليل"),
              ("last_words", "كلمة أخيرة للخارج"), ("revive", "إحياء الدكتور (مرة)"),
              ("vote_count", "عدّ تنازلي بعد تصويت الجميع"), ("court", "المحكمة (دفاع ثم تصويت نهائي)")],
    "fun": [("narrator", "الراوي الصوتي (جهاز المضيف)"), ("vibrate", "الاهتزاز"),
            ("questions", "أسئلة للنقاش"), ("scoring", "النقاط والترتيب"),
            ("killer_chat", "دردشة القتلة السرية"), ("story", "صباح بقصة درامية"),
            ("effects", "مؤثرات الليل والنهار"), ("tips", "تلميحات للمبتدئين")],
}
# ===== مولّد رمز QR (وضع البايت، مستوى تصحيح M، الإصدارات 1 إلى 6) =====
QR_M = {1: (16, 10, 1), 2: (28, 16, 1), 3: (44, 26, 1), 4: (64, 18, 2), 5: (86, 24, 2), 6: (108, 16, 4)}


def _gf_tables():
    exp, log, x = [0] * 512, [0] * 256, 1
    for i in range(255):
        exp[i], log[x] = x, i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_EXP, _LOG = _gf_tables()


def _rs(data, n):
    """كلمات تصحيح الأخطاء (ريد سولومون) لقائمة بايتات."""
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, c in enumerate(gen):
            nxt[j] ^= c
            if c:
                nxt[j + 1] ^= _EXP[_LOG[c] + i]
        gen = nxt
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for j in range(n):
                if gen[j + 1]:
                    rem[j] ^= _EXP[_LOG[gen[j + 1]] + _LOG[f]]
    return rem


def _bch(value, poly, top):
    v = value << (top.bit_length() - 1)
    while v.bit_length() >= top.bit_length():
        v ^= top << (v.bit_length() - top.bit_length())
    return v


def qr_matrix(text, force=None):
    data = text.encode("utf-8")
    ver = next((v for v in QR_M if len(data) + 2 <= QR_M[v][0]), None)
    if ver is None:
        return None
    cap, ecn, blocks = QR_M[ver]
    bits = "0100" + format(len(data), "08b") + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, cap * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = [0xEC, 0x11]
    while len(words) < cap:
        words.append(pad[(len(words) - len(bits) // 8) % 2])
    size_b = cap // blocks
    chunks = [words[i * size_b:(i + 1) * size_b] for i in range(blocks)]
    ecs = [_rs(c, ecn) for c in chunks]
    final = [c[i] for i in range(size_b) for c in chunks] + [e[i] for i in range(ecn) for e in ecs]
    stream = "".join(format(w, "08b") for w in final)

    n = 17 + 4 * ver
    M = [[None] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(r, c, val):
        if 0 <= r < n and 0 <= c < n:
            M[r][c], fixed[r][c] = val, True

    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):  # علامات التحديد الثلاث
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                inside = 0 <= dr <= 6 and 0 <= dc <= 6
                ring = max(abs(dr - 3), abs(dc - 3))
                put(r0 + dr, c0 + dc, inside and ring != 2)
    for i in range(8, n - 8):  # خطوط التوقيت
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    if ver >= 2:  # نمط المحاذاة
        c = n - 7
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                put(c + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    put(n - 8, 8, True)  # الوحدة الداكنة
    reserve = [(8, i) for i in range(9)] + [(i, 8) for i in range(9)] + [(8, n - 1 - i) for i in range(8)] \
        + [(n - 1 - i, 8) for i in range(7)]  # حجز مناطق معلومات الصيغة
    for r, c in reserve:
        if not fixed[r][c]:
            fixed[r][c] = True
            M[r][c] = False

    cells, up, col = [], True, n - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if up else range(n)
        for r in rows:
            for c in (col, col - 1):
                if not fixed[r][c]:
                    cells.append((r, c))
        up, col = not up, col - 2
    masks = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
             lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
             lambda r, c: (r * c) % 2 + (r * c) % 3 == 0, lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
             lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0]

    def build(mask):
        G = [row[:] for row in M]
        for k, (r, c) in enumerate(cells):
            bit = stream[k] == "1" if k < len(stream) else False
            G[r][c] = bit != masks[mask](r, c)
        fmt = (((0b00 << 3) | mask) << 10 | _bch((0b00 << 3 | mask), 0, 0b10100110111)) ^ 0b101010000010010
        for i in range(15):
            b = bool((fmt >> i) & 1)
            if i < 8:
                G[8][n - 1 - i] = b
            else:
                G[n - 15 + i][8] = b
            if i < 6:
                G[i][8] = b
            elif i == 6:
                G[7][8] = b
            elif i == 7:
                G[8][8] = b
            elif i == 8:
                G[8][7] = b
            else:
                G[8][14 - i] = b
        return G

    def penalty(G):
        p = 0
        for g in (G, list(map(list, zip(*G)))):
            for row in g:
                run = 1
                for i in range(1, n):
                    if row[i] == row[i - 1]:
                        run += 1
                    else:
                        p += run - 2 if run >= 5 else 0
                        run = 1
                p += run - 2 if run >= 5 else 0
                s = "".join("1" if x else "0" for x in row)
                p += 40 * (s.count("10111010000") + s.count("00001011101"))
        for r in range(n - 1):
            for c in range(n - 1):
                if G[r][c] == G[r][c + 1] == G[r + 1][c] == G[r + 1][c + 1]:
                    p += 3
        dark = sum(map(sum, G)) * 100 // (n * n)
        return p + abs(dark - 50) // 5 * 10

    if force is not None:
        return build(force)
    return min((build(m) for m in range(8)), key=penalty)


def qr_svg(text):
    G = qr_matrix(text)
    if G is None:
        return ""
    n, q = len(G), 4
    d = []
    for r, row in enumerate(G):
        c = 0
        while c < n:
            if row[c]:
                e = c
                while e < n and row[e]:
                    e += 1
                d.append(f"M{c + q} {r + q}h{e - c}v1h-{e - c}z")
                c = e
            else:
                c += 1
    size = n + 2 * q
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
            f'<rect width="{size}" height="{size}" fill="#fff"/><path d="{"".join(d)}" fill="#000"/></svg>')


AV = ["🦊", "🐺", "🦁", "🐯", "🐻", "🐼", "🦉", "🦅", "🐙", "🐲", "🦄", "🐸", "🐧", "🦈", "🐢"]
PLACES = ["السوق القديم", "الجسر", "المستشفى", "الميناء", "حديقة المدينة", "محطة القطار", "المخبز"]
STORY_KILL = ["وُجد {n} في {p} عند الفجر، ولا أثر للقاتل.", "سُمع صراخ قرب {p}، وصباحاً تبيّن أن {n} لم يعد بيننا.",
              "اختفى {n} في عتمة {p}... ولم يعد.", "استيقظت المدينة على خبر مقتل {n} عند {p}."]
STORY_SAVE = ["جُرح أحدهم قرب {p}، لكن الإنقاذ وصل في اللحظة الأخيرة.",
              "حاول القاتل الليلة في {p}، لكن أحداً كان يحمي الضحية."]
STORY_QUIET = ["مرّت ليلة هادئة على غير العادة، وهذا ما يثير الريبة.", "لم يُسمع قرب {p} إلا صوت الريح."]
TIPS = {"role": "اضغط على بطاقتك لتعرف دورك، ثم اضغط «عرفت دوري».",
        "night": "كل لاعب حي يختار هدفاً. أصحاب الأدوار العادية يختارون شكلياً حتى لا ينكشف أحد.",
        "day": "ناقشوا من تشكّون فيه، ثم يبدأ المضيف التصويت.",
        "vote": "اختر من تريد إخراجه، ويمكنك تغيير صوتك قبل الإغلاق.",
        "defense": "المتهم يدافع عن نفسه ثم يصوّت الجميع على إخراجه.",
        "confirm": "صوّتوا: إخراج المتهم أم إبقاؤه.",
        "result": "هذه نتيجة التصويت، يتابع المضيف إلى الليلة التالية."}
QUESTIONS = ["من برأيك أكثر شخص هادئ أكثر من اللازم؟", "من غيّر كلامه الليلة الماضية؟",
             "من تثق به أكثر ولماذا؟", "من لم يتكلم بعد؟ اسمعوه!", "من يتهم الآخرين بسرعة؟",
             "لو كنت القاتل فمن تتجنّب قتله؟", "من كان متحمساً أكثر مما ينبغي؟",
             "من تشك فيه الآن، قل السبب في جملة واحدة"]

class Game:
    def __init__(self, names, killers, sniper, extras=(), doctor=True, lovers=False):
        roles = [KILLER] * killers + ([DOCTOR] if doctor else []) + ([SNIPER] if sniper else [])
        for extra in extras:  # يبقى مواطن واحد على الأقل
            if len(roles) < len(names) - 1:
                roles.append(extra)
        roles += [CITIZEN] * (len(names) - len(roles))
        random.shuffle(roles)
        self.roles = dict(zip(names, roles))
        self.lovers, self.love_deaths, self.witness_used, self.look = {}, [], False, None
        if lovers and len(names) >= 5:  # عاشقان سريان، إذا خرج أحدهما لحق به الآخر
            a, b = random.sample(names, 2)
            self.lovers = {a: b, b: a}
        self.alive = list(names)
        self.night = 0
        self.last_saved = None
        self.bullet = True
        self.main = random.choice(self.killers())  # القاتل المنفّذ
        self.promoted = None
        self.log = []
        self.verdicts, self.override, self.event = {}, None, None
        self.last_guard, self.revive_used, self.revived, self.chat = None, False, None, []
        self.stats = {"saves": 0, "vote_hits": {}}
        self.start_night()

    def start_night(self):
        self.night += 1
        self.kill = self.save = self.shot = self.probe = self.guard = self.revive = self.look = None
        self.silences = {}  # المُسكِت: ضحيته

    def killers(self):
        return [n for n, r in self.roles.items() if r == KILLER]

    def silencers(self):
        others = [n for n in self.alive if self.roles[n] == KILLER and n != self.main]
        return others or [self.main]

    def remove(self, names):
        for n in names:
            self.alive.remove(n)
        if self.main not in self.alive:  # انتقال ميزة القتل عشوائياً
            heirs = [n for n in self.alive if self.roles[n] == KILLER]
            if heirs:
                self.main = self.promoted = random.choice(heirs)

    def resolve_night(self):
        """يعيد (الخارجين، المُسكَتين، هل نجح العلاج)."""
        self.love_deaths = []
        self.last_saved, self.last_guard = self.save, self.guard
        if self.event == "storm":
            self.save = None
        blocked = self.kill is not None and self.kill in (self.save, self.guard)
        out = [] if self.kill is None or blocked else [self.kill]
        if self.shot:
            self.bullet = False
            out.append(self.shot)
            if self.roles[self.shot] != KILLER:
                out += [n for n in self.alive if self.roles[n] == SNIPER]
            else:
                self.stats["sniper_hit"] = True
        out = list(dict.fromkeys(out))
        saved = blocked and self.kill not in out
        self.stats["saves"] += saved
        if self.probe:
            who, target = self.probe
            bad = self.roles[target] == KILLER
            self.verdicts[who] = f"{target} {'من المافيا' if bad else 'بريء'}"
            if bad:
                self.stats["found"] = who
        if self.look:
            who, target = self.look
            self.verdicts[who] = f"{target} هو {self.roles[target]}"
            self.witness_used = True
        out = self.with_lover(out)
        self.remove(out)
        self.revived = None
        if self.revive and self.revive not in self.alive and not self.revive_used:
            self.alive.append(self.revive)
            self.revive_used = True
            self.revived = self.revive
        quiet = [n for n in self.silences.values() if n in self.alive and n != self.guard and self.event != "blackout"]
        self.log.append(f"الليلة {self.night}: خرج {'، '.join(out) or 'لا أحد'}"
                        + (" (نجح العلاج)" if saved else ""))
        return out, quiet, saved

    def with_lover(self, names):
        out = list(names)
        for n in names:
            partner = self.lovers.get(n)
            if partner and partner in self.alive and partner not in out:
                out.append(partner)
                self.love_deaths.append(f"💔 {partner} لحق بحبيبه {n}")
        return out

    def winner(self):
        if self.override:
            return self.override
        bad = sum(self.roles[n] == KILLER for n in self.alive)
        if bad == 0:
            return "فاز المواطنون!"
        if bad >= len(self.alive) - bad:
            return "فازت المافيا!"
        return None


class Room:
    def __init__(self, code=""):
        self.code, self.last = code, time.time()
        self.banned = set()  # أجهزة أخرجها المضيف
        self.seen, self.menu_phase = {}, ""
        self.online, self.alerts = {}, []
        self.avatars, self.base, self._qr = {}, "", ("", "")
        self.players = {}  # رمز الجهاز: الاسم (الأول هو المضيف)
        self.cfg = {"killers": 1, "sniper": False, "reveal": True, "reveal_night": True, "minutes": 3,
                    "detective": False, "jester": False, "mayor": False, "events": False,
                    "secret_vote": False, "night_timer": 0, "narrator": False,
                    "vibrate": True, "questions": False, "scoring": True, "doctor": True,
                    "guard": False, "last_words": False, "revive": False, "killer_chat": False,
                    "witness": False, "lovers": False, "vote_count": 0, "court": False,
                    "story": True, "effects": True, "tips": False, "password": ""}
        self.news = {"id": 0, "sounds": [], "say": ""}
        self.scores = {}
        self.reset()

    def reset(self):
        self.phase, self.game, self.done, self.votes = "lobby", None, set(), {}
        self.report, self.deadline, self.out = [], 0, None
        self.night_deadline, self.question, self.scored, self.page = 0, "", False, "main"
        self.menu = False
        self.candidate, self.pending, self.cvotes = "", "", {}
        self.vote_deadline = self.court_deadline = 0
        self.curfew = False

    def join(self, token, value, pw=""):
        """يعيد نص الخطأ، أو "" عند النجاح."""
        name = " ".join("".join(ch for ch in value if ch.isprintable()).split())[:15]
        if token in self.banned:
            return "أخرجك المضيف من هذه الغرفة"
        if token in self.players:
            return ""
        if self.cfg["password"] and pw != self.cfg["password"]:
            return "كلمة سر الغرفة غير صحيحة"
        if self.phase != "lobby":
            if name not in self.players.values():
                return "اللعبة بدأت بالفعل، انتظر الجولة القادمة"
            # عودة لاعب فقد جهازه: ينتقل مقعده إلى الجهاز الجديد
            self.rebind(token, name)
            return ""
        if not name:
            return "اكتب اسمك أولاً"
        if name in self.players.values():
            holder = next(t for t, n in self.players.items() if n == name)
            if time.time() - self.seen.get(holder, 0) >= 10:  # صاحب الاسم منقطع، يعود إلى مقعده
                self.rebind(token, name)
                return ""
            return "هذا الاسم مستخدم، اختر اسماً آخر"
        if name == "لا أحد":
            return "هذا الاسم غير مسموح"
        if len(self.players) >= 15:
            return "الغرفة ممتلئة"
        self.players[token] = name
        self.seen[token] = time.time()
        used = set(self.players.values())
        self.avatars = {n: a for n, a in self.avatars.items() if n in used}
        self.avatars.setdefault(name, next((a for a in AV if a not in self.avatars.values()), "🙂"))
        return ""

    def qr(self):
        """رمز QR يفتح الصفحة مع رقم الغرفة، ويُخزَّن لتجنب إعادة الحساب."""
        if not self.base:
            return ""
        url = f"{self.base}/?r={self.code}"
        if self._qr[0] != url:
            self._qr = (url, qr_svg(url))
        return self._qr[1]

    def timer_left(self):
        now, p, c = time.time(), self.phase, self.cfg
        if p == "night" and self.night_deadline:
            end = self.night_deadline
        elif p == "day" and c["minutes"] and not self.curfew:
            end = self.deadline
        elif p in ("vote", "confirm") and self.vote_deadline:
            end = self.vote_deadline
        elif p == "defense":
            end = self.court_deadline
        else:
            return None
        return max(0, int(end - now))

    def public_view(self):
        """ما يُعرض على الشاشة المشتركة: لا أدوار ولا أسرار."""
        g, c = self.game, self.cfg
        playing = g is not None and self.phase != "lobby"
        players = []
        for n, online in self.presence():
            item = {"name": n, "alive": (n in g.alive) if playing else True, "online": online,
                    "avatar": self.avatars.get(n, "")}
            if self.phase == "end":
                item["role"] = g.roles.get(n, "")
            players.append(item)
        lines = []
        if self.phase in ("day", "vote", "defense", "confirm", "result", "last"):
            lines = [t for t, _ in self.report]
        if self.phase == "night" and playing:
            waiting = [n for n in g.alive if n not in self.done]
            lines = ["بانتظار: " + "، ".join(waiting)] if waiting else []
        if self.phase == "vote" and playing:
            lines = lines + [f"صوّت {len(self.votes)} من {len(g.alive)}"]
        if self.phase == "defense":
            lines = lines + [f"⚖ {self.candidate} يدافع عن نفسه"]
        if self.phase == "confirm":
            lines = lines + [f"⚖ هل يُخرَج {self.candidate}؟ ({len(self.cvotes)} من {len(g.alive) - 1})"]
        return {"code": self.code, "phase": self.phase, "players": players, "lines": lines,
                "left": self.timer_left(), "qr": self.qr() if self.phase == "lobby" else "", "log": list(g.log[-6:]) if playing else [],
                "winner": g.winner() if self.phase == "end" else "",
                "scores": sorted(self.scores.items(), key=lambda x: -x[1]) if c["scoring"] and self.phase in ("lobby", "end") else []}

    def share_text(self):
        g = self.game
        rows = [f"{self.avatars.get(n, '')} {n}: {r}" + (" ✅" if n in g.alive else "") for n, r in g.roles.items()]
        return "\n".join(["🎭 مدينة المافيا", g.winner(), f"عدد الليالي: {g.night}", ""] + rows)

    def presence(self):
        """حالة اتصال كل لاعب، مع تنبيه عند الانقطاع أو العودة."""
        now, out, state = time.time(), [], {}
        for t, n in self.players.items():
            on = now - self.seen.get(t, 0) < 10
            if t in self.online and self.online[t] != on:
                self.alerts.append((now, f"🟢 {n} عاد إلى الاتصال" if on else f"🔴 {n} انقطع اتصاله"))
            state[t] = on
            out.append([n, on])
        self.online = state
        self.alerts = [(a, text) for a, text in self.alerts if now - a < 15]
        return out

    def rebind(self, token, name):
        self.players = {(token if n == name else t): n for t, n in self.players.items()}
        self.seen[token] = time.time()

    def host_absent(self):
        """المضيف لم يتصل منذ 45 ثانية."""
        return bool(self.players) and time.time() - self.seen.get(next(iter(self.players)), 0) > 45

    def sound(self, *names, say=""):
        self.news = {"id": self.news["id"] + 1, "sounds": list(names), "say": say}

    def settings_ui(self, say, btn, c, in_game):
        if self.page in ("confirm_restart", "confirm_end"):
            say("هل أنت متأكد؟ سيتأثر جميع اللاعبين", "#f4a261")
            btn("نعم، تأكيد", "restart" if self.page == "confirm_restart" else "end", "", "#e63946")
            btn("إلغاء", "page", "main", "#6c757d")
            return
        if self.page == "players":
            others = list(self.players.items())[1:]  # الأول هو المضيف
            if not others:
                say("لا يوجد لاعبون آخرون في الغرفة")
            for _, n in others:
                btn(f"🚫 إخراج {n}", "kick", n, "#c1121f")
            btn("رجوع", "page", "main", "#6c757d")
            return
        if self.page != "main":
            if in_game and self.page == "roles":
                say("تغيير الأدوار يسري على الجولة القادمة", "#f4a261")
            if self.page == "roles":
                btn("✨ توزيع مقترح لعدد اللاعبين", "preset", "", "#2a9d8f")
                n = len(self.players)
                special = sum(bool(c[k]) for k in ("doctor", "sniper", "detective", "jester", "mayor", "guard", "witness"))
                if n >= 4 and c["killers"] * 3 > n:
                    say("⚠ عدد القتلة كبير بالنسبة للاعبين، قد تفوز المافيا بسرعة", "#f4a261")
                if n >= 4 and c["killers"] + special > n - 1:
                    say("⚠ الأدوار الخاصة كثيرة على عدد اللاعبين، وسيُهمل بعضها تلقائياً", "#f4a261")
            for key, label in TOGGLES[self.page]:
                val = c[key]
                if isinstance(val, bool):
                    shown = "نعم" if val else "لا"
                else:
                    shown = (f"{val} ث" if val else "بلا") if key in ("night_timer", "vote_count") else str(val)
                btn(f"{label}: {shown}", "cfg", key)
            btn("رجوع", "page", "main", "#6c757d")
            return
        for key, label in PAGES:
            if key != "players" or not in_game:  # الطرد قبل بدء اللعبة فقط
                btn(label, "page", key, "#2a9d8f")
        if in_game:
            btn("🔄 إعادة اللعبة بأدوار جديدة", "page", "confirm_restart", "#f4a261")
            btn("⏹ إنهاء اللعبة والعودة لغرفة الانتظار", "page", "confirm_end", "#f4a261")
            btn("▶ رجوع إلى اللعبة", "menu", "close", "#e63946")
        elif len(self.players) >= 4:
            btn("ابدأ اللعبة", "start", color="#e63946")
        else:
            say("تحتاج إلى 4 لاعبين على الأقل")
        btn("🚪 خروج من الغرفة", "leave", "", "#6c757d")

    def view(self, token):
        lines, buttons, board = [], [], []
        if token in self.players:
            self.seen[token] = time.time()
        if self.menu and self.phase != self.menu_phase:
            self.menu = False  # تُغلق القائمة عند انتقال اللعبة إلى مرحلة جديدة
        v = {"phase": self.phase, "lines": lines, "buttons": buttons,
             "board": board, "news": self.news, "left": None,
             "secret": [], "role": None, "narrator": False, "vibrate": False,
             "code": self.code, "input": None, "presence": [], "alerts": [],
             "dead": False, "fx": False, "tip": "", "timeline": [], "share": "",
             "avatars": {n: self.avatars.get(n, "") for n in self.players.values()}, "qr": "", "me_result": None}

        def say(text, color=""):
            lines.append([text, color])

        def btn(label, action, value="", color="#3d5a80"):
            buttons.append([label, action, value, color])

        name = self.players.get(token)
        if not name:
            v["phase"] = "kicked" if token in self.banned else "join" if self.phase == "lobby" else "busy"
            if self.phase != "lobby":
                for n in self.players.values():
                    btn(n, "join", n)
            return v
        host = token == next(iter(self.players))
        g, c = self.game, self.cfg
        v["narrator"], v["vibrate"] = host and c["narrator"], c["vibrate"]
        v["presence"] = self.presence()
        v["alerts"] = [text for _, text in self.alerts]
        v["fx"] = c["effects"]
        if g and self.phase not in ("lobby", "end"):
            v["dead"] = name not in g.alive
        if self.phase in ("role", "night"):  # من الذي يتأخر؟
            tok = {n: t for t, n in self.players.items()}
            waiting = [n for n in (g.roles if self.phase == "role" else g.alive) if n not in self.done]
            if waiting:
                say("⏳ بانتظار: " + "، ".join(("🔴 " if not self.online.get(tok.get(n), True) else "") + n
                                              for n in waiting), "#8ecae6")
        if self.phase == "lobby":
            v["title"] = f"☾ رقم الغرفة: {self.code}"
            v["qr"] = self.qr()
            say(f"اللاعبون ({len(self.players)}): " + "، ".join(self.players.values()))
            on = [f"{c['killers']} قتلة"] + [lab for key, lab in TOGGLES["roles"][1:] if c[key]]
            say("الأدوار: " + "، ".join(on), "#8ecae6")
            if host and self.base:
                say(f"📺 شاشة عرض مشتركة للتلفاز: {self.base}/tv?r={self.code}", "#8ecae6")
            if host and ONLINE:
                say("شارك رابط هذه الصفحة مع رقم الغرفة، ويدخل أصدقاؤك من أي مكان", "#ffd166")
            elif host:
                say("عناوين الدخول لبقية الأصدقاء (اختر ما يناسب شبكتكم): " +
                    "  ".join(f"http://{ip}:{PORT}" for ip in addresses()), "#ffd166")
            if host:
                say("🔒 كلمة سر الغرفة: " + (c["password"] or "بلا") + " (اكتب كلمة جديدة، أو - للإلغاء)", "#8ecae6")
                v["input"] = "كلمة سر للغرفة (اختياري)"
                self.settings_ui(say, btn, c, False)
            else:
                say("بانتظار المضيف...")
                if self.host_absent():
                    btn("👑 المضيف غائب، استلم الإدارة", "claim_host", "", "#f4a261")
                btn("🚪 خروج من الغرفة", "leave", "", "#6c757d")
            return v
        role = g.roles[name]
        alive = name in g.alive
        if self.phase == "end":
            v["art"] = KILLER if "المافيا" in g.winner() else CITIZEN
            v["title"] = f"{name}: {role}"
        else:  # الاسم والدور داخل البطاقة فقط
            v["role"], v["me"], v["title"] = role, name, ""
            if not alive:
                v["secret"].append("خارج اللعبة")
            elif role == KILLER:
                mates = [n for n in g.killers() if n != name and n in g.alive]
                v["secret"].append("مهمتك: " + ("المنفّذ (تقتل)" if name == g.main else "المُسكِت"))
                if mates:
                    v["secret"].append("شركاؤك: " + "، ".join(mates))
            if role in (DETECTIVE, WITNESS) and alive and name in g.verdicts:
                v["secret"].append("آخر تحقيق: " + g.verdicts[name])
            if name in g.lovers and alive:
                v["secret"].append("❤ حبيبك السري: " + g.lovers[name])
        if self.phase == "end":
            say(g.winner(), "#ffd166")
            for n, r in g.roles.items():
                say(f"{n}: {r}")
            v["timeline"] = list(g.log)
            v["share"] = self.share_text()
            won = (role == JESTER) if "المهرج" in g.winner() else (role == KILLER) if "المافيا" in g.winner() \
                else role not in (KILLER, JESTER)
            v["me_result"] = {"role": role, "won": won, "key": f"{self.code}-{g.night}-{len(g.log)}"}
            for text in self.awards():
                say(text, "#ffd166")
            if c["scoring"] and self.scores:
                say("🏆 الترتيب", "#ffd166")
                for n, pts in sorted(self.scores.items(), key=lambda x: -x[1]):
                    say(f"{n}: {pts}")
            if host:
                btn("جولة جديدة", "again")
        elif self.phase == "role":
            if name in self.done:
                say("بانتظار الباقين...")
            else:
                btn("عرفت دوري", "ready")
            if host:
                btn("⏭ تخطي المتأخرين", "skip", color="#6c757d")
        elif self.phase == "night":
            say(f"الليلة {g.night}: نامت المدينة")
            others = [n for n in g.alive if n != name]
            if not alive or name in self.done:
                say("بانتظار الباقين...")
            elif role == KILLER:
                targets = [n for n in g.alive if g.roles[n] != KILLER]
                if g.promoted == name:
                    say("انتقلت إليك ميزة القتل!", "#e63946")
                if name == g.main and not g.kill:
                    say("☠ من تقتل؟")
                    for n in targets:
                        btn(n, "kill", n)
                else:
                    say("✋ من تُسكت؟")
                    for n in g.alive:  # يشمل القاتل نفسه وشركاءه
                        if n != g.kill and n not in g.silences.values():
                            btn(n, "silence", n)
            elif role == DETECTIVE:
                say("🔍 من تتحقق منه؟")
                for n in others:
                    btn(n, "probe", n)
            elif role == WITNESS and not g.witness_used:
                say("👁 اكشف دور لاعب (مرة واحدة)")
                for n in others:
                    btn(n, "look", n)
            elif role == GUARD:
                say("🛡 من تحمي؟ (يُصدّ القتل ولا يُسكَت)")
                for n in g.alive:
                    if n != g.last_guard:
                        btn(n, "guard", n)
            elif role == DOCTOR:
                say("✚ من تعالج؟")
                for n in g.alive:
                    if n != g.last_saved:
                        btn(n, "save", n)
                if c["revive"] and not g.revive_used:
                    for n in g.roles:
                        if n not in g.alive:
                            btn(f"✨ أحيِ {n}", "revive", n, "#7b2cbf")
            elif role == SNIPER and g.bullet:
                say("⌖ رصاصتك الوحيدة: على من؟")
                for n in others:
                    btn(n, "shoot", n)
                btn("احتفظ بالرصاصة", "shoot", color="#6c757d")
            else:
                say("بمن تشك؟")
                for n in others:
                    btn(n, "suspect", n)
            if role == KILLER and alive and c["killer_chat"] and sum(k in g.alive for k in g.killers()) > 1:
                for m in g.chat[-6:]:
                    say("💬 " + m, "#e63946")
                v["input"] = "رسالة لشركائك القتلة"
            if host:
                btn("⏭ تخطي المتأخرين", "skip", color="#6c757d")
            if self.night_deadline:
                v["left"] = max(0, int(self.night_deadline - time.time()))
        else:
            for text, color in self.report:
                say(text, color)
            if self.phase == "day":
                say(f"👥 الأحياء ({len(g.alive)}): " + "، ".join(g.alive), "#8ecae6")
                if c["questions"] and self.question:
                    say("💬 " + self.question, "#8ecae6")
                if c["minutes"] and not self.curfew:
                    v["left"] = max(0, int(self.deadline - time.time()))
                if host:
                    btn("ابدأ التصويت", "open", color="#e63946")
            elif self.phase == "vote":  # التصويت المكشوف
                for n in g.alive + [""]:
                    who = [a for a, b in self.votes.items() if b == n]
                    if not c["secret_vote"]:
                        board.append([n or "لا أحد", who])
                    if alive:
                        mine = self.votes.get(name) == n
                        btn(("✔ " if mine else "") + (n or "لا أحد"), "vote", n,
                            "#e63946" if mine else "#3d5a80")
                say(f"صوّت {len(self.votes)} من {len(g.alive)}")
                if len(self.votes) >= len(g.alive):
                    say("✅ صوّت الجميع، يمكن للمضيف إغلاق التصويت", "#ffd166")
                    if self.vote_deadline:
                        v["left"] = max(0, int(self.vote_deadline - time.time()))
                        say("⏱ يُغلق التصويت تلقائياً عند انتهاء العدّ", "#ffd166")
                if host:
                    btn("إغلاق التصويت", "close", color="#f4a261")
            elif self.phase == "defense":
                say(f"⚖ المحكمة: {self.candidate} يدافع عن نفسه", "#ffd166")
                v["left"] = max(0, int(self.court_deadline - time.time()))
                if host:
                    btn("ابدأ التصويت النهائي", "confirm_open", color="#e63946")
            elif self.phase == "confirm":
                say(f"⚖ هل يُخرَج {self.candidate}؟", "#ffd166")
                if alive and name != self.candidate:
                    for val, lab in (("yes", f"⚖ إخراج {self.candidate}"), ("no", "🕊 إبقاء")):
                        mine = self.cvotes.get(name) == val
                        btn(("✔ " if mine else "") + lab, "cvote", val, "#e63946" if mine else "#3d5a80")
                elif name == self.candidate:
                    say("لا يحق لك التصويت على نفسك")
                total = len(g.alive) - 1
                say(f"صوّت {len(self.cvotes)} من {total}")
                if not c["secret_vote"] and self.cvotes:
                    yes = sum(x == "yes" for x in self.cvotes.values())
                    say(f"إخراج: {yes} | إبقاء: {len(self.cvotes) - yes}", "#8ecae6")
                if self.vote_deadline:
                    v["left"] = max(0, int(self.vote_deadline - time.time()))
                    say("⏱ يُغلق التصويت تلقائياً عند انتهاء العدّ", "#ffd166")
                if host:
                    btn("إغلاق التصويت", "cclose", color="#f4a261")
            else:  # نتيجة التصويت أو الكلمة الأخيرة
                if self.out:
                    v["out"] = {"name": self.out[0], "role": self.out[1]}
                if self.phase == "last":
                    if name == self.out[0]:
                        v["input"] = "اكتب كلمتك الأخيرة"
                    else:
                        say(f"بانتظار كلمة {self.out[0]} الأخيرة...")
                    if host:
                        btn("⏭ تخطي", "skip", color="#6c757d")
                elif host:
                    btn("متابعة إلى الليل", "next", color="#e63946")
        if c["tips"]:
            v["tip"] = TIPS.get(self.phase, "")
        if host and self.phase != "lobby":
            if self.menu:  # الإعدادات متاحة للمضيف في أي وقت
                lines.clear()
                buttons.clear()
                board.clear()
                v["input"], v["title"] = None, "⚙ الإعدادات"
                self.settings_ui(say, btn, c, True)
            else:
                btn("⚙ الإعدادات", "menu", "open", "#6c757d")
        if not host and self.host_absent():
            btn("👑 المضيف غائب، استلم الإدارة", "claim_host", "", "#f4a261")
        if not (host and self.menu):  # للمضيف داخل القائمة زر الخروج موجود فيها
            btn("🚪 خروج من الغرفة", "leave", "", "#6c757d")
        return v

    def act(self, token, action, value):
        # لا يُقبل إلا زر معروض فعلاً لهذا اللاعب
        shown = self.view(token)
        if action == "say":
            if not shown["input"]:
                return
        elif [action, value] not in [b[1:3] for b in shown["buttons"]]:
            return
        name, g, c = self.players[token], self.game, self.cfg
        if action == "cfg":
            if value == "killers":
                c[value] = c[value] % max(1, (len(self.players) - 1) // 2) + 1
            elif value == "minutes":
                c[value] = (c[value] + 1) % 6
            elif value == "night_timer":
                c[value] = {0: 30, 30: 60, 60: 90}.get(c[value], 0)
            elif value == "vote_count":
                c[value] = {0: 5, 5: 10, 10: 30}.get(c[value], 0)
            else:
                c[value] = not c[value]
        elif action == "start":
            self.start_game()
        elif action == "restart":
            if len(self.players) >= 4:
                self.menu = False
                self.start_game()
        elif action == "end":
            self.reset()
        elif action == "kick" and self.phase == "lobby":
            for t, n in list(self.players.items())[1:]:
                if n == value:
                    del self.players[t]
                    self.banned.add(t)
        elif action == "claim_host" and self.host_absent():
            mine = self.players.pop(token)
            self.players = {token: mine, **self.players}
        elif action == "leave":
            if self.phase == "lobby":
                self.players.pop(token, None)
        elif action == "again":
            self.reset()
        elif action == "ready":
            self.done.add(name)
            if len(self.done) == len(g.roles):
                self.begin_night(new=False)
        elif action == "open":
            self.phase, self.votes, self.vote_deadline = "vote", {}, 0
        elif action == "vote":
            self.votes[name] = value
            self.arm_vote_count()
        elif action == "confirm_open":
            self.open_confirm()
        elif action == "cvote":
            self.cvotes[name] = value
            self.arm_vote_count()
        elif action == "cclose":
            self.close_confirm()
        elif action == "preset":
            n = len(self.players)
            c.update(killers=max(1, min((n - 1) // 2, round(n / 4))), doctor=True, sniper=n >= 6,
                     detective=n >= 7, jester=n >= 8, guard=n >= 9)
        elif action == "close":
            self.close_vote()
        elif action == "next":
            self.begin_night()
        elif action == "skip":
            if self.phase == "role":
                self.begin_night(new=False)
            elif self.phase == "last":
                self.phase = "result"
            else:
                self.force_night()
        elif action == "page":
            self.page = value
        elif action == "menu":
            self.menu, self.page, self.menu_phase = value == "open", "main", self.phase
        elif action == "say":
            self.say(name, value.strip()[:80])
        else:
            if action == "kill":
                g.kill = value
                if name not in g.silencers():
                    self.done.add(name)
            else:
                if action == "silence":
                    g.silences[name] = value
                elif action == "save":
                    g.save = value
                elif action == "probe":
                    g.probe = (name, value)
                elif action == "look":
                    g.look = (name, value)
                elif action == "guard":
                    g.guard = value
                elif action == "revive":
                    g.revive = value
                elif action == "shoot":
                    g.shot = value or None
                self.done.add(name)
            if set(g.alive) <= self.done:
                self.morning()

    def morning(self):
        g, shot = self.game, self.game.shot
        g.event = random.choice(["blackout", "storm", "rumor", "police", "curfew"]) if self.cfg["events"] and random.random() < .4 else None
        out, quiet, saved = g.resolve_night()
        self.report = [["☀ طلع الصباح", "#ffd166"]]
        self.curfew = g.event == "curfew"
        if self.cfg["story"]:
            tpl = random.choice(STORY_KILL if out else STORY_SAVE if saved else STORY_QUIET)
            self.report.append([tpl.format(n="، ".join(out), p=random.choice(PLACES)), "#c9b8ff"])
        if shot:
            self.report.append(["دوّى صوت رصاصة!", "#e63946"])
        if saved:
            self.report.append(["✚ أُحبطت محاولة قتل!", "#2a9d8f"])
        shown = [f"{n} ({g.roles[n]})" if self.cfg["reveal_night"] else n for n in out]
        self.report.append(["خرج: " + ("، ".join(shown) or "لا أحد"), ""])
        for text in g.love_deaths:
            self.report.append([text, "#ff8fab"])
        if quiet:
            self.report.append(["ممنوع من الكلام: " + "، ".join(quiet), "#e63946"])
        note = {"blackout": "⚡ انقطعت الكهرباء: لا إسكات اليوم",
                "storm": "⛈ عاصفة: لم يعمل العلاج الليلة",
                "curfew": "🌙 حظر تجوّل: لا نقاش اليوم، انتقلوا إلى التصويت مباشرة"}.get(g.event)
        if g.event == "police" and g.alive:
            p = random.choice(g.alive)
            note = f"🚔 تفتيش الشرطة: {p} هو {g.roles[p]}"
        if g.revived:
            self.report.append([f"✨ عاد {g.revived} إلى الحياة!", "#7b2cbf"])
        if g.event == "rumor" and g.alive:
            p = random.choice(g.alive)
            bad = (g.roles[p] == KILLER) if random.random() < .7 else (g.roles[p] != KILLER)
            note = f"🗣 شائعة (قد تكون كاذبة): {p} {'من المافيا' if bad else 'بريء'}"
        if note:
            self.report.append([note, "#f4a261"])
        self.question = random.choice(QUESTIONS)
        said = "طلع الصباح. " + (self.report[1][0] if self.cfg["story"] else
                                 ("خرج " + " و".join(out) if out else "لم يخرج أحد"))
        self.sound(*(["shot"] if shot else []), *(["kill"] if out else []),
                   *(["save"] if saved else []), say=said)
        self.deadline = time.time() + self.cfg["minutes"] * 60
        self.phase = "day"
        if g.winner():
            self.finish_game()

    def start_game(self):
        c = self.cfg
        names = list(self.players.values())
        killers = min(c["killers"], (len(names) - 1) // 2)
        extras = [r for k, r in (("detective", DETECTIVE), ("jester", JESTER), ("mayor", MAYOR), ("guard", GUARD), ("witness", WITNESS)) if c[k]]
        self.game, self.phase, self.done = Game(names, killers, c["sniper"], extras, c["doctor"], c["lovers"]), "role", set()
        self.out, self.report, self.scored, self.night_deadline = None, [], False, 0
        self.vote_deadline = self.court_deadline = 0
        self.curfew = False

    def say(self, name, text):
        if not text:
            return
        if self.phase == "lobby":
            if name == next(iter(self.players.values()), None):  # المضيف يضبط كلمة السر
                self.cfg["password"] = "" if text == "-" else text[:12]
            return
        if self.phase == "last" and name == self.out[0]:
            self.report.append([f"💬 كلمة {name} الأخيرة: {text}", "#ffd166"])
            self.phase = "result"
        elif self.phase == "night":
            self.game.chat.append(f"{name}: {text}")

    def begin_night(self, new=True):
        if new:
            self.game.start_night()
        self.phase, self.done = "night", set()
        t = self.cfg["night_timer"]
        self.night_deadline = time.time() + t if t else 0
        self.sound("night", say="حلّ الليل، نامت المدينة")

    def force_night(self):
        self.done = set(self.game.alive)
        self.morning()

    def tick(self):
        now = time.time()
        if self.phase == "night" and self.night_deadline and now > self.night_deadline:
            self.force_night()
        elif self.phase == "vote" and self.vote_deadline and now > self.vote_deadline:
            self.close_vote()
        elif self.phase == "defense" and now > self.court_deadline:
            self.open_confirm()
        elif self.phase == "confirm" and self.vote_deadline and now > self.vote_deadline:
            self.close_confirm()

    def finish_game(self):
        g = self.game
        self.phase = "end"
        if self.cfg["scoring"] and not self.scored:
            self.scored, w = True, g.winner()
            for n, r in g.roles.items():
                pts = g.stats["vote_hits"].get(n, 0)
                if "المهرج" in w:
                    pts += 3 if r == JESTER else 0
                elif "المافيا" in w:
                    pts += 3 if r == KILLER else 0
                elif r not in (KILLER, JESTER):
                    pts += 2 + (n in g.alive)
                self.scores[n] = self.scores.get(n, 0) + pts
        self.sound("win", say="انتهت اللعبة. " + g.winner())

    def awards(self):
        g, out = self.game, []
        if g.stats.get("found"):
            out.append(f"🔍 {g.stats['found']} كشف قاتلاً بالتحقيق")
        if g.stats["saves"]:
            out.append(f"✚ أُحبطت {g.stats['saves']} محاولة قتل")
        if g.stats.get("sniper_hit"):
            out.append("🎯 القناص أصاب قاتلاً")
        best = max(g.stats["vote_hits"].items(), key=lambda x: x[1], default=None)
        if best:
            out.append(f"🕵 {best[0]} أكثر من صوّت ضد القتلة ({best[1]})")
        return out

    def arm_vote_count(self):
        """يبدأ العدّ التنازلي عندما يصوّت كل اللاعبين، ويُعاد عند تغيير أي صوت."""
        g, c = self.game, self.cfg
        if self.phase == "vote":
            everyone = len(self.votes) >= len(g.alive)
        else:
            everyone = len(self.cvotes) >= len(g.alive) - 1
        self.vote_deadline = time.time() + c["vote_count"] if c["vote_count"] and everyone else 0

    def close_vote(self):
        g = self.game
        count = {}
        for voter, target in self.votes.items():
            count[target] = count.get(target, 0) + (2 if g.roles[voter] == MAYOR else 1)
            if target and g.roles[target] == KILLER:
                hits = g.stats["vote_hits"]
                hits[voter] = hits.get(voter, 0) + 1
        top = [n for n, k in count.items() if k == max(count.values())] if count else []
        detail = "، ".join(f"{a} ← {b or 'لا أحد'}" for a, b in self.votes.items())
        if self.cfg["secret_vote"]:
            detail = "، ".join(f"{b or 'لا أحد'}: {k}" for b, k in count.items())
        loser = top[0] if len(top) == 1 and top[0] else None
        self.vote_deadline = 0
        if loser and self.cfg["court"]:  # المحكمة: دفاع ثم تصويت نهائي
            self.candidate, self.pending = loser, detail
            self.phase, self.court_deadline = "defense", time.time() + 30
            self.sound(say=f"{loser} يقف أمام المحكمة ليدافع عن نفسه")
            return
        self.finish_vote(loser, detail)

    def open_confirm(self):
        self.phase, self.cvotes, self.vote_deadline = "confirm", {}, 0
        self.sound(say="التصويت النهائي: إخراج أم إبقاء")

    def close_confirm(self):
        yes = sum(x == "yes" for x in self.cvotes.values())
        no = len(self.cvotes) - yes
        detail = f"{self.pending} | الحكم: إخراج {yes} مقابل إبقاء {no}"
        self.finish_vote(self.candidate if yes > no else None, detail)

    def finish_vote(self, loser, detail):
        g = self.game
        self.vote_deadline = 0
        result, self.out = "تعادل أو لا أحد", None
        if loser:
            g.love_deaths = []
            gone = g.with_lover([loser])
            result = f"خرج بالتصويت: {loser}"
            g.remove(gone)
            if g.roles[loser] == JESTER:
                g.override = f"فاز المهرج {loser}! 🤡"
            if self.cfg["reveal"]:
                result += f" ({g.roles[loser]})"
            if g.love_deaths:
                result += " | " + "، ".join(g.love_deaths)
            self.out = (loser, g.roles[loser] if self.cfg["reveal"] else None)
        g.log.append(f"{result} | {detail}")
        if g.winner():
            self.finish_game()
        else:
            # شاشة النتيجة يراها الجميع قبل بدء الليل
            self.report = [["نتيجة التصويت", "#ffd166"], [result, ""], [detail or "لم يصوّت أحد", "#8ecae6"]]
            self.phase = "last" if self.cfg["last_words"] and self.out else "result"
            self.sound(*(["kill"] if self.out else []), say=result)


PAGE = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>المافيا</title><link rel="manifest" href="/manifest.json"><meta name="theme-color" content="#0b1026">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes"><style>
body{margin:0;padding:16px;background:linear-gradient(#0b1026,#1c2541);min-height:100vh;
color:#f1faee;font-family:Arial;text-align:center}
button,input{font-size:18px;border:0;border-radius:12px;padding:13px;margin:5px 0;width:100%}
button{color:#fff;font-weight:bold}p,.row{background:#ffffff14;border-radius:10px;padding:10px}
#clock{font-size:42px;margin:8px}
.card{border:4px solid #ffffff55;border-radius:20px;padding:12px;margin:10px 0;cursor:pointer;
background:#ffffff14;animation:flip .5s}@keyframes flip{from{transform:rotateY(90deg)}}
.back{border-color:#ffd166;background:repeating-linear-gradient(45deg,#3d1a5f,#3d1a5f 10px,#2b1a3f 10px,#2b1a3f 20px)}svg{max-width:100%;display:block;margin:auto}
button{box-shadow:0 4px 0 #0005}body.fxnight::after{content:"";position:fixed;inset:0;pointer-events:none;opacity:.55;
background:repeating-linear-gradient(105deg,transparent 0 6px,#8ecae62e 6px 7px);animation:rain .45s linear infinite}
@keyframes rain{from{background-position:0 0}to{background-position:-14px 28px}}
body.fxday{background:linear-gradient(#1d3557,#5c3d2e 70%,#c9a66b)}
body.urgent{animation:alarm 1s infinite}@keyframes alarm{50%{background:#5a0f1b}}
body.dead{filter:grayscale(1) brightness(.85)}
textarea{font:16px Cairo,Tahoma,sans-serif}
body::before{content:"";position:fixed;inset:0;pointer-events:none;z-index:-1;
background-image:radial-gradient(1.5px 1.5px at 12% 18%,#fff,transparent),radial-gradient(1px 1px at 30% 8%,#fff,transparent),
radial-gradient(2px 2px at 55% 22%,#ffe9a8,transparent),radial-gradient(1px 1px at 72% 12%,#fff,transparent),
radial-gradient(1.5px 1.5px at 88% 28%,#fff,transparent),radial-gradient(1px 1px at 20% 40%,#fff9,transparent),
radial-gradient(1.5px 1.5px at 65% 46%,#fff9,transparent),radial-gradient(1px 1px at 92% 52%,#fff8,transparent);
animation:tw 5s ease-in-out infinite alternate}
@keyframes tw{from{opacity:.3}to{opacity:1}}
h1,h2{text-shadow:0 0 12px #ff4d6d88;animation:neon 3s ease-in-out infinite alternate}
@keyframes neon{from{text-shadow:0 0 6px #ff4d6d55}to{text-shadow:0 0 20px #ff4d6dcc}}
p,.row{backdrop-filter:blur(3px);border:1px solid #ffffff14}
button{transition:transform .15s,filter .15s;position:relative;overflow:hidden}
button:hover{filter:brightness(1.12);transform:translateY(-1px)}
button:active{transform:scale(.97)}
button[style*="e63946"]::after{content:"";position:absolute;inset:0;transform:translateX(-120%);
background:linear-gradient(120deg,transparent 30%,#ffffff45 50%,transparent 70%);animation:shine 4.5s infinite}
@keyframes shine{60%,100%{transform:translateX(120%)}}
input:focus,textarea:focus{outline:2px solid #ffd166;outline-offset:1px}
#app.enter>*{animation:rise .5s both}
#app.enter>*:nth-child(2){animation-delay:.06s}#app.enter>*:nth-child(3){animation-delay:.12s}
#app.enter>*:nth-child(4){animation-delay:.18s}#app.enter>*:nth-child(5){animation-delay:.24s}
#app.enter>*:nth-child(6){animation-delay:.3s}#app.enter>*:nth-child(7){animation-delay:.36s}
#app.enter>*:nth-child(n+8){animation-delay:.42s}
@keyframes rise{from{opacity:0;transform:translateY(16px)}}
#app.shake{animation:shake .5s}@keyframes shake{20%{transform:translateX(-9px)}40%{transform:translateX(9px)}60%{transform:translateX(-5px)}80%{transform:translateX(5px)}}
svg .star{animation:tw 2.4s ease-in-out infinite alternate}
svg .cloud{animation:drift 38s linear infinite}svg .cloud.c2{animation-duration:55s;animation-direction:reverse}
@keyframes drift{from{transform:translateX(-50px)}to{transform:translateX(250px)}}
svg .win{animation:flick 5s infinite}
@keyframes flick{0%,88%,100%{opacity:1}91%{opacity:.1}94%{opacity:.85}97%{opacity:.2}}
svg .moon{transform-box:fill-box;animation:moonglow 4s ease-in-out infinite alternate}
@keyframes moonglow{from{filter:drop-shadow(0 0 2px #fefae0)}to{filter:drop-shadow(0 0 10px #fefae0)}}
svg .rays{transform-origin:160px 30px;animation:spin 26s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}
.card svg{animation:bob 3.6s ease-in-out infinite}@keyframes bob{50%{transform:translateY(-4px)}}
svg circle[r="3"]{transform-box:fill-box;transform-origin:center;animation:blink 5s infinite}
@keyframes blink{0%,93%,100%{transform:scaleY(1)}96%{transform:scaleY(.1)}}
.card.back{animation:flip .5s,slide 6s linear infinite}@keyframes slide{to{background-position:40px 0}}
.card.back>div{animation:throb 2s ease-in-out infinite}@keyframes throb{50%{transform:scale(1.14)}}
.bar{height:8px;background:#ffffff22;border-radius:6px;overflow:hidden;margin:6px 0}
.bar i{display:block;height:100%;background:linear-gradient(90deg,#e63946,#ffd166);animation:grow .7s ease-out}
@keyframes grow{from{width:0}}
.flash{position:fixed;inset:0;pointer-events:none;z-index:50;animation:fl .8s ease-out forwards}
@keyframes fl{from{opacity:.6}to{opacity:0}}
.confetti{position:fixed;top:-30px;z-index:60;pointer-events:none;font-size:24px;animation:fall 2.8s linear forwards}
@keyframes fall{to{transform:translateY(108vh) rotate(540deg)}}
body.urgent #clock{animation:beat .5s infinite}@keyframes beat{50%{transform:scale(1.22)}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
#bar{position:sticky;top:0;z-index:40;text-align:center;pointer-events:none}
#bar>*{pointer-events:auto}
#clock{display:none;margin:0}
#clock.on{display:inline-block;background:#0b1026ee;border:1px solid #ffffff33;border-radius:0 0 18px 18px;
padding:2px 22px;box-shadow:0 6px 16px #0008;font-size:30px;font-weight:800}
.qr{background:#fff;border-radius:14px;padding:6px;width:190px;margin:8px auto}
.qr svg{width:100%;display:block}
.tl{text-align:right;border-right:3px solid #ffffff33;margin:10px 8px;padding-right:16px}
.ti{position:relative;margin:10px 0;animation:rise .5s both}
.ti .dot{position:absolute;right:-24px;top:7px;width:11px;height:11px;border-radius:50%;background:#e63946;box-shadow:0 0 8px #e63946}
#bigbtn{position:fixed;bottom:10px;left:10px;width:auto;padding:6px 10px;z-index:45;opacity:.55;font-size:16px;border-radius:12px}
body.big{font-size:20px}body.big button,body.big input{font-size:22px}
#sndbtn{position:fixed;bottom:10px;left:62px;width:auto;padding:6px 10px;z-index:45;opacity:.55;font-size:16px;border-radius:12px}
.para{position:relative;height:110px;width:260px;margin:0 auto;overflow:hidden}
.para .pl{position:absolute;inset:0;transition:transform .25s ease-out}.para svg{display:block}
.stage{perspective:900px;margin:10px 0}
.tilt{transform-style:preserve-3d;transition:transform .15s ease-out}
.c3{display:grid;transform-style:preserve-3d;transition:transform .8s cubic-bezier(.2,.8,.2,1);cursor:pointer}
.c3.flipped{transform:rotateY(180deg)}
.c3 .face{grid-area:1/1;backface-visibility:hidden;-webkit-backface-visibility:hidden;border:4px solid #ffffff55;border-radius:20px;
padding:12px;box-sizing:border-box;background:#1c2541;animation:none!important;margin:0}
.c3 .face.front{transform:rotateY(180deg)}
.c3 .face.back{border-color:#ffd166;display:flex;flex-direction:column;align-items:center;justify-content:center;
background:repeating-linear-gradient(45deg,#3d1a5f,#3d1a5f 10px,#2b1a3f 10px,#2b1a3f 20px);animation:slide 6s linear infinite!important}
.c3 .face.back .qm{font-size:64px;animation:throb 2s ease-in-out infinite}
#vig,#grain,#fog{display:none;position:fixed;pointer-events:none}
body.fxv #vig,body.fxv #grain{display:block}body.fxnight #fog{display:block}
#vig{inset:0;z-index:30;background:radial-gradient(ellipse at center,transparent 55%,#000b 100%)}
body.urgent #vig{animation:heartv 1s ease-in-out infinite}
@keyframes heartv{0%,100%{background:radial-gradient(ellipse at center,transparent 55%,#000b 100%)}15%{background:radial-gradient(ellipse at center,transparent 35%,#b0001ab3 100%)}}
#grain{inset:-100%;width:300%;height:300%;z-index:29;opacity:.07;will-change:transform;animation:grain 1s steps(5) infinite;
background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='160' height='160'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2' stitchTiles='stitch'/></filter><rect width='160' height='160' filter='url(%23n)'/></svg>")}
@keyframes grain{0%{transform:translate(0,0)}20%{transform:translate(-3%,2%)}40%{transform:translate(2%,-3%)}60%{transform:translate(-2%,-1%)}80%{transform:translate(3%,3%)}100%{transform:translate(0,0)}}
#fog{inset:0;z-index:-1;opacity:.55;animation:fogmove 26s ease-in-out infinite alternate;
background:radial-gradient(ellipse at 20% 85%,#9fb3c844,transparent 50%),radial-gradient(ellipse at 80% 70%,#9fb3c833,transparent 55%)}
@keyframes fogmove{from{transform:translateX(-6%)}to{transform:translateX(6%)}}
.splat{position:fixed;inset:0;pointer-events:none;z-index:55;animation:splat 2.6s ease-out forwards}
@keyframes splat{0%{transform:scale(.6);opacity:0}12%{transform:scale(1);opacity:1}100%{opacity:0;transform:translateY(40px) scale(1.04)}}
.gavel{font-size:54px}.gavel span{display:inline-block;transform-origin:80% 90%;animation:knock 1.6s ease-in-out infinite}
@keyframes knock{0%,60%,100%{transform:rotate(-35deg)}70%{transform:rotate(15deg)}80%{transform:rotate(-20deg)}88%{transform:rotate(10deg)}}
</style>
<div id="bar"><div id="net" style="display:none;background:#c1121f;color:#fff;padding:6px">⚠ انقطع الاتصال، نحاول من جديد...</div><div id="clock"></div></div><div id="fog"></div><div id="app"></div><div id="vig"></div><div id="grain"></div><button id="bigbtn" onclick="toggleBig()">🔠</button><button id="sndbtn" onclick="toggleSnd()">🔊</button><script>
let token = sessionStorage.getItem("t") || Math.random().toString(36).slice(2);
sessionStorage.setItem("t", token);
let room = sessionStorage.getItem("r") || "", notice = "", pollSeq = 0, applied = 0, netFail = 0, wl = null;
let lastLeft = null, wasDead = null, nbOpen = false, renderedPhase = null;
function ls(k){ try { return localStorage.getItem(k) || ""; } catch(e) { return ""; } }
async function keepAwake(){  // يمنع انطفاء الشاشة أثناء اللعب
  try { if(navigator.wakeLock && !wl){ wl = await navigator.wakeLock.request("screen"); wl.addEventListener("release", () => { wl = null; }); } } catch(e) {}
}
document.addEventListener("visibilitychange", () => { if(document.visibilityState === "visible"){ keepAwake(); poll(); } });
const K="القاتل", D="الدكتور", S="القناص", C="مواطن";
const svg = (body, h=130) => `<svg viewBox="0 0 200 ${h}" width="260">${body}</svg>`;
const person = (coat, extra) => svg(`<circle cx="100" cy="65" r="62" fill="#ffffff14"/>
<path d="M50 128Q55 82 100 82T150 128Z" fill="${coat}"/><circle cx="100" cy="55" r="28" fill="#f1c7a3"/>${extra}`);
const ART = {
 [K]: person("#222", `<path d="M62 42H138L125 37L119 14H81L75 37Z" fill="#111"/><rect x="80" y="34" width="40" height="7" fill="#e63946"/>
   <circle cx="90" cy="55" r="4" fill="#e63946"/><circle cx="110" cy="55" r="4" fill="#e63946"/>`),
 [D]: person("#fff", `<path d="M72 44Q75 18 100 18T128 44Z" fill="#fff"/><path d="M96 22h8v7h7v8h-7v7h-8v-7h-7v-8h7Z" fill="#e63946"/>
   <circle cx="90" cy="58" r="3"/><circle cx="110" cy="58" r="3"/><path d="M80 90q0 35 25 25" stroke="#457b9d" stroke-width="5" fill="none"/>`),
 [S]: person("#4a5d23", `<path d="M70 46Q72 18 100 20T130 46Z" fill="#35431a"/><circle cx="110" cy="57" r="13" fill="none" stroke="#e63946" stroke-width="3"/>
   <path d="M110 38v38M91 57h38" stroke="#e63946" stroke-width="2"/><circle cx="90" cy="57" r="3"/>`),
 [C]: person("#457b9d", `<path d="M72 50Q70 22 100 26T128 50Q115 34 72 50Z" fill="#5c3d2e"/><circle cx="90" cy="56" r="3"/>
   <circle cx="110" cy="56" r="3"/><path d="M90 68q10 8 20 0" stroke="#000" stroke-width="2" fill="none"/>`)
};
const T="المحقق", J="المهرج", M="العمدة", GD="الحارس", WT="الشاهد";
ART[T] = person("#5a3e2b", `<path d="M62 44H138L120 30L110 12H90L80 30Z" fill="#8d6e4c"/><circle cx="90" cy="56" r="3"/><circle cx="116" cy="56" r="11" fill="none" stroke="#ffd166" stroke-width="3"/><path d="M124 64l14 14" stroke="#ffd166" stroke-width="4"/>`);
ART[J] = person("#8e44ad", `<path d="M70 44L85 8L100 30L115 8L130 44Z" fill="#e63946"/><circle cx="90" cy="56" r="3"/><circle cx="110" cy="56" r="3"/><path d="M85 68q15 14 30 0" stroke="#e63946" stroke-width="3" fill="none"/><circle cx="100" cy="60" r="5" fill="#e63946"/>`);
ART[M] = person("#b08d57", `<rect x="76" y="14" width="48" height="12" fill="#ffd166"/><path d="M76 26h48l-6 18H82Z" fill="#222"/><circle cx="90" cy="56" r="3"/><circle cx="110" cy="56" r="3"/><path d="M90 68q10 8 20 0" stroke="#000" stroke-width="2" fill="none"/>`);
ART[GD] = person("#355070", `<path d="M68 46Q70 14 100 14T132 46Z" fill="#6d6875"/><rect x="92" y="14" width="16" height="30" fill="#b5838d"/><circle cx="90" cy="58" r="3"/><circle cx="110" cy="58" r="3"/><path d="M84 96h32v18q-16 8-32 0Z" fill="#ffd166"/>`);
ART[WT] = person("#3a506b", `<ellipse cx="100" cy="26" rx="26" ry="14" fill="#fff"/><circle cx="100" cy="26" r="7" fill="#111"/><circle cx="90" cy="60" r="3"/><circle cx="110" cy="60" r="3"/><path d="M90 72q10 6 20 0" stroke="#000" stroke-width="2" fill="none"/>`);
function city(day){
  let sky = "", far = "", near = "";
  if(day){
    sky += '<g class="rays" stroke="#ffd166" stroke-width="3" opacity=".7">' +
      [0,45,90,135,180,225,270,315].map(a => '<line x1="160" y1="30" x2="160" y2="3" transform="rotate(' + a + ' 160 30)"/>').join("") +
      '</g><circle cx="160" cy="30" r="20" fill="#ffb703"/>' +
      '<g class="cloud" fill="#ffffffcc"><ellipse cx="40" cy="28" rx="22" ry="9"/><ellipse cx="56" cy="23" rx="15" ry="9"/></g>' +
      '<g class="cloud c2" fill="#ffffff99"><ellipse cx="100" cy="48" rx="18" ry="7"/><ellipse cx="114" cy="44" rx="12" ry="7"/></g>';
  } else {
    sky += [[20,15],[55,30],[90,10],[120,35],[185,60],[40,55],[140,14],[10,42],[75,52],[105,22]].map(([x,y],i) =>
      '<circle class="star" cx="' + x + '" cy="' + y + '" r="1.6" fill="#fff" style="animation-delay:' + (i * 0.37) + 's"/>').join("") +
      '<mask id="mn"><rect width="200" height="110" fill="#fff"/><circle cx="152" cy="23" r="16" fill="#000"/></mask>' +
      '<g class="moon"><circle cx="160" cy="28" r="18" fill="#fefae0" mask="url(#mn)"/></g>' +
      '<g class="cloud" fill="#ffffff14"><ellipse cx="40" cy="30" rx="26" ry="8"/><ellipse cx="62" cy="26" rx="16" ry="8"/></g>';
  }
  [38,60,34,66,44,58,40,62].forEach((h,i) => {
    far += '<rect x="' + (i * 26 - 4) + '" y="' + (110 - h) + '" width="24" height="' + h + '" fill="' + (day ? "#7fb0cc" : "#0d1332") + '"/>';
  });
  [55,80,45,95,60,75,50].forEach((h,i) => {
    near += '<rect x="' + (i * 29) + '" y="' + (110 - h) + '" width="27" height="' + h + '" fill="' + (day ? "#457b9d" : "#05070f") + '"/>';
    for(let y = 118 - h; y < 100; y += 16) if((y + i) % 3)
      near += '<rect class="win" x="' + (i * 29 + 8) + '" y="' + y + '" width="6" height="8" fill="#ffd166" style="animation-delay:' + (((y * 7 + i * 13) % 50) / 10) + 's"/>';
  });
  return '<div class="para"><div class="pl">' + svg(sky, 110) + '</div><div class="pl">' + svg(far, 110) + '</div><div class="pl">' + svg(near, 110) + "</div></div>";
}

let last = "", news = null, audio, flipped = false, lastPhase = "";
const HINT = {};
const COLORS = {[K]:"#e63946", [D]:"#2a9d8f", [S]:"#f4a261", [C]:"#8ecae6", [T]:"#c9a227", [J]:"#c77dff", [M]:"#ffd166", [GD]:"#6d9dc5", [WT]:"#9d8df1"};
function flip(){
  flipped = !flipped;
  const c = document.getElementById("c3"); if(c) c.classList.toggle("flipped", flipped);
  play(["tap"]);
}
function roleCard(v){
  const col = COLORS[v.role];
  return `<div class="stage"><div class="tilt"><div id="c3" class="c3${flipped ? " flipped" : ""}" onclick="flip()">
    <div class="face back"><div class="qm">؟</div><b>بطاقتي</b><br><small>اضغط لكشف الاسم والدور</small></div>
    <div class="face card front" style="border-color:${col};box-shadow:0 0 28px ${col}66">${ART[v.role]}
    <b>${esc(((v.avatars && v.avatars[v.me]) || "") + " " + v.me)}</b><h2 style="color:${col};font-size:34px;margin:4px">${esc(v.role)}</h2>
    <small>${esc(HINT[v.role] || "")}</small>
    ${v.secret.map(l => "<p>" + esc(l) + "</p>").join("")}<small>اضغط على البطاقة لإخفائها</small></div>
  </div></div></div>`;
}
const esc = s => String(s).replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const TONES = {tick:[784], night:[196,165,131], kill:[300,220,140], save:[523,659,784,1047], shot:[60], win:[523,523,784,1047]};
let master = null, noiseBuf = null, amb = null, ambMode = "", ambWanted = "off", ambTimer = null, thunderTimer = null, curPhase = "", lastPh = "";
const SND = () => ls("snd") || "2";  // 2 كل شيء، 1 المؤثرات فقط، 0 صامت
function ensureMaster(){
  if(!audio || master) return;
  master = audio.createGain(); master.gain.value = 0.9;
  const comp = audio.createDynamicsCompressor();
  master.connect(comp); comp.connect(audio.destination);
  noiseBuf = audio.createBuffer(1, audio.sampleRate * 2, audio.sampleRate);
  const d = noiseBuf.getChannelData(0);
  for(let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
}
function gainEnv(t, peak, attack, dur){
  const g = audio.createGain();
  g.gain.setValueAtTime(0.0001, t);
  g.gain.exponentialRampToValueAtTime(Math.max(0.0002, peak), t + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  return g;
}
function tone(t, f0, f1, dur, vol, type, attack){
  const o = audio.createOscillator(), g = gainEnv(t, vol, attack || 0.008, dur);
  o.type = type || "sine"; o.frequency.setValueAtTime(f0, t);
  if(f1 !== f0) o.frequency.exponentialRampToValueAtTime(Math.max(1, f1), t + dur);
  o.connect(g); g.connect(master); o.start(t); o.stop(t + dur + 0.05);
}
function burst(t, dur, ftype, f0, f1, vol, attack, q){
  const src = audio.createBufferSource(); src.buffer = noiseBuf;
  const f = audio.createBiquadFilter(); f.type = ftype; f.frequency.setValueAtTime(f0, t); f.Q.value = q || 1;
  if(f1 !== f0) f.frequency.exponentialRampToValueAtTime(Math.max(20, f1), t + dur);
  const g = gainEnv(t, vol, attack || 0.003, dur);
  src.connect(f); f.connect(g); g.connect(master); src.start(t, Math.random()); src.stop(t + dur + 0.05);
}
const SFX = {
  tap:   t => { burst(t, .03, "highpass", 2500, 2500, .12); tone(t, 620, 420, .05, .06, "triangle"); },
  heart: t => { tone(t, 75, 42, .16, .9, "sine"); tone(t + .17, 62, 38, .14, .65, "sine"); },
  shot:  t => { burst(t, .4, "lowpass", 3800, 160, 1, .002); tone(t, 170, 38, .3, .9, "sine"); burst(t + .22, .5, "lowpass", 1400, 120, .3, .01); },
  kill:  t => { tone(t, 110, 52, 1.5, .5, "sawtooth", .05); tone(t, 116.5, 55, 1.5, .4, "sawtooth", .05);
                burst(t, .5, "lowpass", 500, 90, .5, .01); SFX.heart(t + .5); SFX.heart(t + 1.1); },
  save:  t => { [880, 1175, 1568].forEach((f, i) => tone(t + i * .13, f, f, 1.3, .22, "sine")); tone(t + .45, 2637, 2637, .9, .06, "sine"); },
  win:   t => { [523, 659, 784, 1047].forEach((f, i) => { tone(t + i * .16, f, f, .7, .2, "triangle"); tone(t + i * .16, f * 2, f * 2, .5, .05, "sine"); });
                burst(t + .6, 1.2, "highpass", 6000, 9000, .08, .05); },
  night: t => { tone(t, 392, 349, .45, .1, "sine", .05); tone(t + .6, 392, 330, .6, .1, "sine", .05); },
  gavel: t => { [0, .26].forEach(d => { burst(t + d, .09, "bandpass", 1000, 700, .8, .001, 2); tone(t + d, 210, 110, .12, .7, "sine", .001); }); },
  thunder: t => { burst(t, 2.8, "lowpass", 380, 55, .9, .4); burst(t + .9, 2, "lowpass", 250, 50, .5, .2); }
};
const SDUR = {shot: .6, kill: 1.6, save: 1.3, win: 1.6, night: 1, heart: .4, tap: .05, gavel: .6, thunder: 2.5};
function play(names){
  if(!audio || SND() === "0") return;
  ensureMaster();
  let t = audio.currentTime + 0.02;
  for(const n of names){ if(SFX[n]){ SFX[n](t); t += SDUR[n] || .4; } }
}
function cricket(dest, t){
  const f = 4200 + Math.random() * 600;
  for(let i = 0; i < 3; i++){
    const o = audio.createOscillator(), g = audio.createGain(), st = t + i * 0.045;
    o.type = "sine"; o.frequency.value = f;
    g.gain.setValueAtTime(0.0001, st); g.gain.linearRampToValueAtTime(0.012, st + 0.01); g.gain.linearRampToValueAtTime(0.0001, st + 0.035);
    o.connect(g); g.connect(dest); o.start(st); o.stop(st + 0.05);
  }
}
function bird(dest, t){
  const base = 1800 + Math.random() * 1600, n = 2 + Math.floor(Math.random() * 3);
  for(let i = 0; i < n; i++){
    const o = audio.createOscillator(), g = audio.createGain(), st = t + i * 0.14;
    o.type = "sine"; o.frequency.setValueAtTime(base, st);
    o.frequency.exponentialRampToValueAtTime(base * 1.5, st + 0.05); o.frequency.exponentialRampToValueAtTime(base * 1.1, st + 0.11);
    g.gain.setValueAtTime(0.0001, st); g.gain.linearRampToValueAtTime(0.03, st + 0.02); g.gain.linearRampToValueAtTime(0.0001, st + 0.12);
    o.connect(g); g.connect(dest); o.start(st); o.stop(st + 0.14);
  }
}
function stopAmb(){
  clearInterval(ambTimer); ambTimer = null; ambMode = "";
  if(amb){
    const a = amb; amb = null;
    try { a.g.gain.setTargetAtTime(0.0001, audio.currentTime, 0.3); } catch(e) {}
    setTimeout(() => { try { a.src.stop(); a.lfo.stop(); a.g.disconnect(); } catch(e) {} }, 1500);
  }
}
function ambient(mode){
  ambWanted = mode;
  if(!audio || SND() !== "2"){ if(ambMode) stopAmb(); return; }
  ensureMaster();
  if(mode === ambMode) return;
  stopAmb(); ambMode = mode;
  if(mode === "off") return;
  const g = audio.createGain(); g.gain.setValueAtTime(0.0001, audio.currentTime); g.gain.linearRampToValueAtTime(1, audio.currentTime + 1.5); g.connect(master);
  const src = audio.createBufferSource(); src.buffer = noiseBuf; src.loop = true;
  const f = audio.createBiquadFilter(), lvl = audio.createGain(), lfo = audio.createOscillator(), lg = audio.createGain();
  f.type = "bandpass"; f.frequency.value = mode === "night" ? 380 : mode === "day" ? 900 : 500; f.Q.value = .5;
  lvl.gain.value = mode === "night" ? 0.07 : mode === "day" ? 0.025 : 0.03;
  lfo.frequency.value = 0.12; lg.gain.value = 140; lfo.connect(lg); lg.connect(f.frequency);
  src.connect(f); f.connect(lvl); lvl.connect(g); src.start(); lfo.start();
  amb = {g, src, lfo};
  ambTimer = setInterval(() => {
    if(!audio || mode !== ambMode) return;
    const t = audio.currentTime + 0.02;
    if(mode === "night" && Math.random() < .75) cricket(g, t);
    else if(mode === "day" && Math.random() < .35) bird(g, t);
  }, mode === "night" ? 160 : 900);
}
function thunderLoop(){
  clearTimeout(thunderTimer);
  thunderTimer = setTimeout(() => {
    if(curPhase === "night" && document.body.classList.contains("fxv")){ fx("#dfe9ff"); setTimeout(() => fx("#dfe9ff"), 190); play(["thunder"]); }
    thunderLoop();
  }, 12000 + Math.random() * 18000);
}
function updSnd(){ document.getElementById("sndbtn").textContent = {"2": "🔊", "1": "🔉", "0": "🔇"}[SND()]; }
function toggleSnd(){
  const n = {"2": "1", "1": "0", "0": "2"}[SND()];
  try { localStorage.setItem("snd", n); } catch(e) {}
  updSnd(); ambient(ambWanted);
}
document.addEventListener("click", e => {
  audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume();
  ensureMaster(); keepAwake();
  if(e.target && e.target.closest && e.target.closest("button")) play(["tap"]);
  ambient(ambWanted);
});
Object.assign(HINT, {[K]:"اقتل المواطنين دون أن يكتشفك أحد", [D]:"عالج لاعباً كل ليلة لتنقذه",
  [S]:"رصاصة واحدة: أصب قاتلاً وإلا خرجت معه", [C]:"اكشف القتلة بالنقاش والتصويت",
  [T]:"تحقق كل ليلة من لاعب", [J]:"أقنعهم بإخراجك فتفوز وحدك", [M]:"صوتك يُعدّ بصوتين", [GD]:"احمِ لاعباً من القتل والإسكات", [WT]:"اكشف دور لاعب واحد مرة واحدة"});
function splat(){
  const d = document.createElement("div"); d.className = "splat";
  let s = '<svg viewBox="0 0 200 200" width="100%" height="100%" preserveAspectRatio="xMidYMid slice">';
  for(let i = 0; i < 14; i++){
    const x = 30 + Math.random() * 140, y = 30 + Math.random() * 140, r = 4 + Math.random() * 22;
    s += '<circle cx="' + x + '" cy="' + y + '" r="' + r + '" fill="#8b0000" opacity="' + (0.55 + Math.random() * 0.4) + '"/>';
    for(let k = 0; k < 3; k++) s += '<circle cx="' + (x + (Math.random() - .5) * 40) + '" cy="' + (y + (Math.random() - .5) * 40) + '" r="' + (1 + Math.random() * 4) + '" fill="#a00000"/>';
  }
  d.innerHTML = s + "</svg>"; document.body.appendChild(d); setTimeout(() => d.remove(), 2600);
}
function fx(color){
  const d = document.createElement("div"); d.className = "flash"; d.style.background = color;
  document.body.appendChild(d); setTimeout(() => d.remove(), 900);
}
function confetti(list, n){
  for(let i = 0; i < n; i++){
    const e = document.createElement("span"); e.className = "confetti"; e.textContent = list[i % list.length];
    e.style.left = Math.random() * 100 + "vw"; e.style.animationDelay = Math.random() * 1.2 + "s";
    document.body.appendChild(e); setTimeout(() => e.remove(), 4600);
  }
}
const QP = (typeof location === "undefined" ? "" : (new URLSearchParams(location.search).get("r") || "")).replace(/[^0-9]/g, "");
function recordStats(r){
  try {
    const st = JSON.parse(localStorage.getItem("stats") || '{"g":0,"w":0,"roles":{}}');
    st.g++; if(r.won) st.w++;
    const x = st.roles[r.role] || {g:0, w:0}; x.g++; if(r.won) x.w++; st.roles[r.role] = x;
    localStorage.setItem("stats", JSON.stringify(st)); localStorage.setItem("lastrec", r.key);
  } catch(e) {}
}
function statsHtml(){
  let st; try { st = JSON.parse(ls("stats") || "null"); } catch(e) { st = null; }
  if(!st || !st.g) return "";
  return '<details style="margin-top:10px;text-align:right"><summary>📊 إحصاءاتي: فزت ' + st.w + " من " + st.g + "</summary><p>" +
    Object.keys(st.roles).map(r => esc(r) + ": " + st.roles[r].w + " فوز من " + st.roles[r].g).join("<br>") + "</p></details>";
}
const LBL = {night:"الليل", day:"النقاش", vote:"التصويت", defense:"الدفاع", confirm:"الحكم"};
let lastShare = "";
function toggleBig(){
  try { localStorage.setItem("big", ls("big") === "1" ? "0" : "1"); } catch(e) {}
  document.body.classList.toggle("big");
}
async function shareResult(){
  try {
    if(navigator.share) await navigator.share({text: lastShare});
    else { await navigator.clipboard.writeText(lastShare); fx("#2a9d8f"); }
  } catch(e) {}
}
if("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
function parallax(x, y){
  document.querySelectorAll(".para .pl").forEach((l, i) => { l.style.transform = "translate(" + (x * (i + 1) * -7) + "px," + (y * (i + 1) * -3) + "px)"; });
}
document.addEventListener("pointermove", e => {
  parallax(e.clientX / innerWidth - .5, e.clientY / innerHeight - .5);
  const t = e.target.closest ? e.target.closest(".tilt") : null;
  if(t){
    const r = t.getBoundingClientRect(), x = (e.clientX - r.left) / r.width - .5, y = (e.clientY - r.top) / r.height - .5;
    t.style.transform = "rotateX(" + (-y * 14) + "deg) rotateY(" + (x * 18) + "deg)";
  }
});
document.addEventListener("pointerup", () => document.querySelectorAll(".tilt").forEach(t => { t.style.transform = ""; }));
if(window.addEventListener) window.addEventListener("deviceorientation", e => {
  if(e.gamma == null) return;
  parallax(Math.max(-.5, Math.min(.5, e.gamma / 60)), Math.max(-.5, Math.min(.5, (e.beta - 45) / 90)));
  const t = document.querySelector(".tilt");
  if(t) t.style.transform = "rotateX(" + Math.max(-10, Math.min(10, (45 - e.beta) * .25)) + "deg) rotateY(" + Math.max(-12, Math.min(12, e.gamma * .3)) + "deg)";
});
function saveNb(t){ try { localStorage.setItem("nb_" + room, t); } catch(e) {} }
function sendMsg(){
  const m = document.getElementById("msg");
  if(m.value.trim()){ send({action:"say", value:m.value}); m.value = ""; }
}
async function send(data){
  await fetch("/", {method:"POST", body:JSON.stringify({token, room, ...data})}); poll();
}
async function enter(create){
  notice = "";
  const box = document.getElementById("err");
  box.textContent = "جارٍ الدخول...";
  try {
    const r = await fetch("/", {method:"POST", body:JSON.stringify({token,
      room:document.getElementById("code").value.trim(), pw:document.getElementById("pw").value.trim(),
      action:create ? "create" : "join", value:document.getElementById("name").value})});
    const d = await r.json();
    box.textContent = d.error || "";
    if(!d.error && d.code){
      room = d.code; sessionStorage.setItem("r", room);
      try { localStorage.setItem("nm", document.getElementById("name").value); } catch(e) {}
    }
  } catch(e) { box.textContent = "تعذّر الاتصال بالخادم، تأكد من الشبكة"; }
  poll();
}
async function leave(){
  try { await fetch("/", {method:"POST", body:JSON.stringify({token, room, action:"leave", value:""})}); } catch(e) {}
  room = ""; sessionStorage.removeItem("r"); last = ""; poll();
}
async function poll(){
  const mySeq = ++pollSeq, used = room;
  let v;
  try {
    v = await (await fetch("/state?t=" + token + "&r=" + used)).json();
    netFail = 0; document.getElementById("net").style.display = "none";
  } catch(e) { if(++netFail >= 3) document.getElementById("net").style.display = "block"; return; }
  if(used !== room || mySeq < applied) return;  // رد قديم لا يُعتمد
  applied = mySeq;
  if(v.phase === "kicked"){ notice = "أخرجك المضيف من الغرفة"; room = ""; sessionStorage.removeItem("r"); }
  if(v.phase === "home" && room){
    notice = "الغرفة لم تعد موجودة، ربما أعاد الخادم التشغيل. أنشئ غرفة جديدة أو ادخل برقم آخر";
    room = ""; sessionStorage.removeItem("r");
  }
  const clock = document.getElementById("clock");
  if(v.left === null){ clock.textContent = ""; clock.className = ""; }
  else {
    clock.textContent = "⏱ " + (LBL[v.phase] || "") + " " + Math.floor(v.left/60) + ":" + String(v.left%60).padStart(2,"0");
    clock.className = "on";
  }
  const urgent = v.left !== null && v.left > 0 && v.left <= 10;
  if(urgent && lastLeft !== v.left){ play(["heart"]); if(v.vibrate && navigator.vibrate) navigator.vibrate(120); }
  lastLeft = v.left;
  lastShare = v.share || lastShare;
  if(v.me_result && ls("lastrec") !== v.me_result.key) recordStats(v.me_result);
  const cls = [];
  if(v.fx) cls.push(v.phase === "night" ? "fxnight" : ["day","vote","defense","confirm","result","last"].includes(v.phase) ? "fxday" : "");
  if(v.dead) cls.push("dead");
  if(urgent) cls.push("urgent");
  if(ls("big") === "1") cls.push("big");
  if(v.fx) cls.push("fxv");
  document.body.className = cls.join(" ");
  curPhase = v.phase;
  ambient(v.phase === "night" ? "night" : ["day","vote","defense","confirm","result","last"].includes(v.phase) ? "day" : v.phase === "end" ? "off" : "lobby");
  if(v.phase === "night" && v.fx && !thunderTimer) thunderLoop();
  if(v.phase !== lastPh){ if(v.phase === "defense" || v.phase === "confirm") play(["gavel"]); lastPh = v.phase; }
  if(v.role){
    if(v.dead && wasDead === false){ play(["kill"]); if(v.vibrate && navigator.vibrate) navigator.vibrate(600); }
    wasDead = !!v.dead;
  }
  if(news !== null && v.news.id !== news){
    play(v.news.sounds);
    const sn = v.news.sounds;
    if(sn.includes("kill")){ fx("#c1121f"); if(v.fx) splat(); }
    if(sn.includes("save")) fx("#2a9d8f");
    if(sn.includes("shot")){
      fx("#ffffff"); const a = document.getElementById("app"); a.classList.add("shake"); setTimeout(() => a.classList.remove("shake"), 600);
    }
    if(sn.includes("win")) confetti(["🎉", "✨", "🏆", "🎊"], 32);
    if(v.vibrate && navigator.vibrate) navigator.vibrate([150,80,150]);
    if(v.narrator && v.news.say && window.speechSynthesis){
      const u = new SpeechSynthesisUtterance(v.news.say); u.lang = "ar-SA"; speechSynthesis.speak(u);
    }
  }
  news = v.news.id;
  if(v.phase !== lastPhase){ flipped = false; lastPhase = v.phase; }
  const key = JSON.stringify({...v, left:0});
  if(key === last) return;
  last = key;
  const app = document.getElementById("app");
  const entering = v.phase !== renderedPhase;
  renderedPhase = v.phase;
  app.className = entering ? "enter" : "";
  if(["home", "join", "busy", "kicked"].includes(v.phase)){
    app.innerHTML = '<h2>☾ مدينة المافيا</h2>' + city() +
      (notice ? '<p style="color:#e63946">' + esc(notice) + "</p>" : "") +
      (v.phase === "busy" ? "<p>اللعبة جارية. للعودة أدخل اسمك الأصلي مع رقم الغرفة</p>" : "") +
      '<input id="name" maxlength="15" placeholder="اسمك" value="' + esc(ls("nm")) + '">' +
      '<input id="code" inputmode="numeric" maxlength="6" placeholder="رقم الغرفة" value="' + esc(room || QP) + '">' +
      '<input id="pw" maxlength="12" placeholder="كلمة سر الغرفة (إن وجدت)">' +
      '<p id="err" style="color:#ffd166"></p>' +
      '<button style="background:#e63946" onclick="enter(0)">دخول الغرفة</button>' +
      '<button style="background:#2a9d8f" onclick="enter(1)">إنشاء غرفة جديدة</button>' +
      '<details style="margin-top:14px;text-align:right"><summary>❓ كيف تلعب؟</summary>' +
      '<p>يحصل كل لاعب سراً على دور. في الليل يتحرك أصحاب الأدوار الخاصة: القاتل يقتل، والدكتور يعالج، وهكذا.<br>' +
      'في الصباح يُعلن من خرج، ثم تتناقشون وتصوّتون لإخراج من تشكون فيه.<br>' +
      'يفوز المواطنون إذا خرج كل القتلة، وتفوز المافيا إذا صار عددها مثل عدد الباقين أو أكثر.<br>' +
      'أنشئ غرفة وأرسل رقمها لأصدقائك، وتحتاجون إلى 4 لاعبين على الأقل.</p></details>' + statsHtml();
  } else {
    const AVS = v.avatars || {};
    const av = n => AVS[n] ? AVS[n] + " " : "";
    const deco = t => { const m = /^(✔ )?(.+)$/.exec(t); return m && AVS[m[2]] ? (m[1] || "") + AVS[m[2]] + " " + m[2] : t; };
    const tlHtml = (v.timeline || []).length ? '<div class="tl">' + v.timeline.map((t, i) =>
      '<div class="ti" style="animation-delay:' + (i * 0.12) + 's"><span class="dot"></span>' + esc(t) + "</div>").join("") + "</div>" +
      '<button style="background:#3d5a80" onclick="shareResult()">📤 مشاركة النتيجة</button>' : "";
    const pres = v.presence || [], off = pres.filter(p => !p[1]).length;
    const presHtml = pres.length ? "<details" + (off ? " open" : "") + ' style="margin:6px 0"><summary style="color:' +
      (off ? "#ff6b6b" : "#8ecae6") + '">' + (off ? "🔴 " + off + " غير متصل، " : "🟢 ") + "المتصلون " + (pres.length - off) + "/" + pres.length +
      "</summary>" + pres.map(p => '<span style="display:inline-block;margin:3px;padding:4px 10px;border-radius:12px;background:' +
      (p[1] ? "#2a9d8f" : "#c1121f") + '">' + (p[1] ? "🟢 " : "🔴 ") + esc(av(p[0]) + p[0]) + "</span>").join("") + "</details>" : "";
    const courtHtml = (v.phase === "defense" || v.phase === "confirm") ? '<div class="gavel">⚖️<span>🔨</span></div>' : "";
    const deadHtml = v.dead ? '<p style="background:#2b2d42">👻 خرجت من اللعبة، أنت الآن متفرج</p>' : "";
    const tipHtml = v.tip ? '<p style="font-size:14px;opacity:.85">💡 ' + esc(v.tip) + "</p>" : "";
    const nbFocus = document.activeElement && document.activeElement.id === "nb";
    const nbHtml = v.role ? '<details' + (nbOpen ? " open" : "") + ' ontoggle="nbOpen=this.open"><summary>📝 دفتري السري</summary>' +
      '<textarea id="nb" rows="4" style="width:100%;box-sizing:border-box;border-radius:10px;padding:8px" oninput="saveNb(this.value)" ' +
      'placeholder="دوّن شكوكك هنا، لا يراها غيرك"></textarea></details>' : "";
    const qrHtml = v.qr ? '<div class="qr">' + v.qr + "</div><small>امسح الرمز بكاميرا الهاتف للدخول مباشرة</small>" : "";
    const alertHtml = (v.alerts || []).map(a => '<p style="background:#f4a261;color:#111">' + esc(a) + "</p>").join("");
    const old = document.getElementById("msg"), keep = old ? old.value : "", focused = old && document.activeElement === old;
    app.innerHTML = (v.title ? "<h2>" + esc(v.title) + "</h2>" : "") + (v.role ? roleCard(v) : v.art ? ART[v.art] : city(v.phase === "day" || v.phase === "vote")) +
      (v.out && v.out.role ? ART[v.out.role] : "") + courtHtml + deadHtml + alertHtml + qrHtml + presHtml + nbHtml + tipHtml +
      v.lines.map(l => `<p style="color:${l[1]}">${esc(l[0])}</p>`).join("") +
      v.board.map(r => `<div class="row"><b>${esc(av(r[0]) + r[0])}: ${r[1].length}</b><div class="bar"><i style="width:${r[1].length / Math.max(1, ...v.board.map(x => x[1].length)) * 100}%"></i></div><small>${esc(r[1].join("، "))}</small></div>`).join("") +
      tlHtml +
      (v.input ? '<input id="msg" maxlength="80" placeholder="' + esc(v.input) + '"><button style="background:#2a9d8f" onclick="sendMsg()">إرسال</button>' : "") +
      v.buttons.map((b,i) => `<button data-i="${i}" style="background:${b[3]}">${esc(deco(b[0]))}</button>`).join("");
    const nb = document.getElementById("nb");
    if(nb){ nb.value = ls("nb_" + room); if(nbFocus) nb.focus(); }
    const box = document.getElementById("msg");
    if(box){ box.value = keep; if(focused) box.focus(); }
    app.querySelectorAll("button[data-i]").forEach(el => el.onclick = () => {
      const b = v.buttons[el.dataset.i];
      if(b[1] === "leave") leave(); else send({action:b[1], value:b[2]});
    });
  }
}
updSnd();
setInterval(poll, 1000); poll();
</script></html>"""

TVPAGE = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>شاشة المافيا</title><style>
body{margin:0;padding:24px;background:linear-gradient(#0b1026,#2b1a3f);min-height:100vh;color:#f8f4e9;font-family:Cairo,Tahoma,sans-serif;text-align:center}
h1{font-size:40px;margin:6px;text-shadow:0 0 18px #ff4d6dcc}
.code{font-size:64px;font-weight:800;letter-spacing:8px;color:#ffd166}
.pill{display:inline-block;background:#ffffff1c;border-radius:20px;padding:6px 22px;margin:6px;font-size:22px}
#timer{font-size:72px;font-weight:800}
.grid{display:flex;flex-wrap:wrap;justify-content:center;gap:14px;margin:18px 0}
.p{width:150px;padding:14px 8px;border-radius:18px;background:#ffffff18;border:2px solid #2a9d8f;font-size:22px}
.p .a{font-size:46px}.p small{display:block;font-size:15px;color:#ffd166}
.p.dead{filter:grayscale(1);opacity:.45;border-color:#555}.p.off{border-color:#e63946}
.qrb{background:#fff;width:230px;margin:12px auto;padding:8px;border-radius:14px}.qrb svg{width:100%;display:block}
.line{background:#ffffff14;border-radius:14px;padding:10px;margin:8px auto;max-width:800px;font-size:24px}
.log{max-width:800px;margin:12px auto;text-align:right;font-size:18px;opacity:.85}
input,button{font:22px Cairo,Tahoma,sans-serif;padding:10px;border-radius:12px;border:0}
</style><body><div id="root"></div><script>
const esc = s => String(s).replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const NAMES = {lobby:"غرفة الانتظار", role:"توزيع الأدوار", night:"🌙 الليل", day:"☀ النقاش", vote:"🗳 التصويت",
  defense:"⚖ المحكمة: الدفاع", confirm:"⚖ المحكمة: الحكم", result:"نتيجة التصويت", last:"الكلمة الأخيرة", end:"🏆 انتهت اللعبة"};
const code = new URLSearchParams(location.search).get("r") || "";
function go(){ location.search = "?r=" + encodeURIComponent(document.getElementById("c").value); }
async function tick(){
  const root = document.getElementById("root");
  if(!code){
    root.innerHTML = '<h1>شاشة العرض</h1><p>اكتب رقم الغرفة</p><input id="c" inputmode="numeric" maxlength="6"> <button onclick="go()">عرض</button>';
    return;
  }
  let d; try { d = await (await fetch("/tvstate?r=" + encodeURIComponent(code))).json(); } catch(e) { return; }
  if(d.phase === "home"){ root.innerHTML = "<h1>الغرفة غير موجودة</h1><p>تأكد من الرقم أو أنشئ غرفة جديدة</p>"; return; }
  const timer = d.left === null ? "" : '<div id="timer">' + Math.floor(d.left / 60) + ":" + String(d.left % 60).padStart(2, "0") + "</div>";
  root.innerHTML = '<h1>☾ مدينة المافيا</h1><div class="pill">رقم الغرفة <span class="code">' + esc(d.code) + '</span></div>' +
    '<div class="pill">' + esc(location.origin) + "</div><div><span class='pill'>" + esc(NAMES[d.phase] || "") + "</span></div>" + timer +
    (d.qr ? '<div class="qrb">' + d.qr + "</div><p>امسح للدخول</p>" : "") +
    '<div class="grid">' + d.players.map(p => '<div class="p' + (p.alive ? "" : " dead") + (p.online ? "" : " off") + '"><div class="a">' +
      esc(p.avatar) + "</div>" + esc(p.name) + (p.alive ? "" : " 💀") + (p.role ? "<small>" + esc(p.role) + "</small>" : "") + "</div>").join("") + "</div>" +
    d.lines.map(l => '<div class="line">' + esc(l) + "</div>").join("") +
    (d.winner ? '<div class="line" style="color:#ffd166">' + esc(d.winner) + "</div>" : "") +
    (d.scores.length ? '<div class="log"><b>🏆 الترتيب</b>' + d.scores.map(x => "<div>" + esc(x[0]) + ": " + x[1] + "</div>").join("") + "</div>" : "") +
    '<div class="log">' + d.log.map(x => "<div>• " + esc(x) + "</div>").join("") + "</div>";
}
setInterval(tick, 1500); tick();
</script></html>"""
MANIFEST = json.dumps({"name": "مدينة المافيا", "short_name": "المافيا", "start_url": "/", "display": "standalone",
                       "background_color": "#0b1026", "theme_color": "#0b1026", "lang": "ar", "dir": "rtl",
                       "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}]},
                      ensure_ascii=False)
ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="96" fill="#0b1026"/>'
        '<mask id="m"><rect width="512" height="512" fill="#fff"/><circle cx="290" cy="140" r="80" fill="#000"/></mask>'
        '<circle cx="330" cy="170" r="90" fill="#fefae0" mask="url(#m)"/>'
        '<rect x="60" y="300" width="80" height="150" fill="#05070f"/><rect x="150" y="250" width="90" height="200" fill="#05070f"/>'
        '<rect x="250" y="320" width="70" height="130" fill="#05070f"/><rect x="330" y="270" width="110" height="180" fill="#05070f"/>'
        '<g fill="#ffd166"><rect x="80" y="330" width="20" height="26"/><rect x="170" y="280" width="20" height="26"/>'
        '<rect x="200" y="330" width="20" height="26"/><rect x="360" y="300" width="20" height="26"/><rect x="396" y="350" width="20" height="26"/></g></svg>')
rooms, lock = {}, threading.Lock()
fails = {}  # محاولات الدخول الفاشلة لكل عنوان


def too_many_fails(ip):
    now = time.time()
    count, first = fails.get(ip, (0, now))
    if now - first > 600:
        fails.pop(ip, None)
        return False
    return count >= 20


def note_fail(ip):
    if len(fails) > 2000:
        fails.clear()
    count, first = fails.get(ip, (0, time.time()))
    fails[ip] = (count + 1, first)

HOME = {"phase": "home", "lines": [], "buttons": [], "board": [], "news": {"id": 0, "sounds": [], "say": ""},
        "left": None, "secret": [], "role": None, "narrator": False, "vibrate": False,
        "presence": [], "alerts": [], "dead": False, "fx": False, "tip": "",
        "avatars": {}, "timeline": [], "share": "", "qr": "", "me_result": None}


def new_room():
    now = time.time()
    for code in [c for c, r in rooms.items() if now - r.last > 4 * 3600]:
        del rooms[code]  # حذف الغرف المهجورة
    if len(rooms) >= 200:
        return None
    low, high = (100000, 999999) if ONLINE else (1000, 9999)
    code = str(random.randint(low, high))
    while code in rooms:
        code = str(random.randint(low, high))
    rooms[code] = Room(code)
    return rooms[code]


DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
creates = {}  # عنوان: أوقات إنشاء الغرف


def norm_code(text):
    """يقبل الأرقام العربية والهندية والمسافات."""
    return "".join(ch for ch in str(text).translate(DIGITS) if ch.isdigit())[:6]


class Handler(BaseHTTPRequestHandler):
    def base_url(self):
        return f"{self.headers.get('X-Forwarded-Proto') or 'http'}://{self.headers.get('Host') or ''}"

    def reply(self, body, kind="application/json"):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except ConnectionError:
            pass  # انقطع الهاتف قبل اكتمال الرد

    def do_GET(self):
        try:
            path = urlparse(self.path).path
            if path == "/health":
                return self.reply("ok", "text/plain")
            if path == "/tv":
                return self.reply(TVPAGE, "text/html")
            if path == "/manifest.json":
                return self.reply(MANIFEST, "application/manifest+json")
            if path == "/sw.js":
                return self.reply("self.addEventListener('fetch', () => {});", "text/javascript")
            if path == "/icon.svg":
                return self.reply(ICON, "image/svg+xml")
            if path == "/tvstate":
                with lock:
                    room = rooms.get(norm_code(parse_qs(urlparse(self.path).query).get("r", [""])[0]))
                    body = json.dumps(room.public_view() if room else {"phase": "home"})
                return self.reply(body)
            if path != "/state":
                return self.reply(PAGE, "text/html")
            query = parse_qs(urlparse(self.path).query)
            token, code = query.get("t", [""])[0], norm_code(query.get("r", [""])[0])
            with lock:
                room = rooms.get(code)
                if room:
                    room.last = time.time()
                    room.base = self.base_url()
                    room.tick()
                body = json.dumps(room.view(token) if room else HOME)
            self.reply(body)  # الكتابة بعد تحرير القفل حتى لا يعطّل هاتف بطيء الجميع
        except Exception:
            traceback.print_exc()
            self.send_error(500)

    def do_POST(self):
        try:
            self.reply(json.dumps(self.handle_post()))
        except Exception:
            traceback.print_exc()
            self.send_error(500)

    def handle_post(self):
        try:
            length = int(self.headers["Content-Length"])
            if length > 20000:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            token, action, value = str(data["token"]), data["action"], str(data.get("value", ""))
            code = norm_code(data.get("room", ""))
            pw = str(data.get("pw", ""))[:12]
        except (ValueError, KeyError, TypeError):
            return {}
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        now = time.time()
        with lock:
            if action == "create":
                recent = [t for t in creates.get(ip, []) if now - t < 3600]
                if len(recent) >= 10:
                    return {"error": "أنشأت غرفاً كثيرة، حاول بعد قليل"}
                room = new_room()
                if room is None:
                    return {"error": "الخادم ممتلئ، حاول لاحقاً"}
                error = room.join(token, value)
                if error:
                    del rooms[room.code]
                    return {"error": error}
                if len(creates) > 2000:
                    creates.clear()
                creates[ip] = recent + [now]
                return {"error": "", "code": room.code}
            room = rooms.get(code)
            if room is None:
                if too_many_fails(ip):
                    return {"error": "محاولات كثيرة، انتظر عشر دقائق"}
                note_fail(ip)
                return {"error": "رقم الغرفة غير صحيح"}
            room.last = now
            room.base = self.base_url()
            if action == "join":
                error = room.join(token, value, pw)
                if error.startswith("كلمة"):
                    note_fail(ip)  # يحدّ من تخمين كلمة السر
                return {"error": error, "code": code}
            room.act(token, action, value)
            if not room.players:  # آخر لاعب غادر
                rooms.pop(code, None)
            return {}

    def log_message(self, *args):
        pass


_cache = [0, []]


def addresses():
    """عناوين هذا الجهاز على الشبكة (تُخزَّن 10 ثوانٍ)."""
    if time.time() - _cache[0] < 10:
        return _cache[1]
    ips = set()
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            ips.add(probe.getsockname()[0])
    except OSError:
        pass
    try:  # قراءة عناوين الواجهات مباشرة (أندرويد ولينكس)
        import fcntl
        import struct
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            for _, name in socket.if_nameindex():
                packed = struct.pack("256s", name.encode()[:15])
                ips.add(socket.inet_ntoa(fcntl.ioctl(probe.fileno(), 0x8915, packed)[20:24]))
    except (ImportError, OSError, AttributeError):
        pass
    _cache[:] = [time.time(), sorted(ip for ip in ips if not ip.startswith(("127.", "0.")))]
    return _cache[1]


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"من هذا الهاتف: http://localhost:{PORT}")
    print("افتح أحد هذه العناوين من الهاتف:")
    for ip in addresses():
        print(f"   http://{ip}:{PORT}")
    server.serve_forever()
