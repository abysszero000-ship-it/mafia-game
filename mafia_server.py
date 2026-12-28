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
        self.players = {}  # رمز الجهاز: الاسم (الأول هو المضيف)
        self.cfg = {"killers": 1, "sniper": False, "reveal": True, "reveal_night": True, "minutes": 3,
                    "detective": False, "jester": False, "mayor": False, "events": False,
                    "secret_vote": False, "night_timer": 0, "narrator": False,
                    "vibrate": True, "questions": False, "scoring": True, "doctor": True,
                    "guard": False, "last_words": False, "revive": False, "killer_chat": False,
                    "witness": False, "lovers": False, "vote_count": 0, "court": False,
                    "story": True, "effects": True, "tips": False}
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

    def join(self, token, value):
        """يعيد نص الخطأ، أو "" عند النجاح."""
        name = " ".join("".join(ch for ch in value if ch.isprintable()).split())[:15]
        if token in self.banned:
            return "أخرجك المضيف من هذه الغرفة"
        if token in self.players:
            return ""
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
        return ""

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
             "dead": False, "fx": False, "tip": ""}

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
            say(f"اللاعبون ({len(self.players)}): " + "، ".join(self.players.values()))
            on = [f"{c['killers']} قتلة"] + [lab for key, lab in TOGGLES["roles"][1:] if c[key]]
            say("الأدوار: " + "، ".join(on), "#8ecae6")
            if host and ONLINE:
                say("شارك رابط هذه الصفحة مع رقم الغرفة، ويدخل أصدقاؤك من أي مكان", "#ffd166")
            elif host:
                say("عناوين الدخول لبقية الأصدقاء (اختر ما يناسب شبكتكم): " +
                    "  ".join(f"http://{ip}:{PORT}" for ip in addresses()), "#ffd166")
            if host:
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
            for entry in g.log:
                say(entry, "#8ecae6")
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
<title>المافيا</title><style>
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
</style>
<div id="net" style="display:none;background:#c1121f;color:#fff;padding:6px;position:sticky;top:0;z-index:9">⚠ انقطع الاتصال، نحاول من جديد...</div><div id="clock"></div><div id="app"></div><script>
let token = sessionStorage.getItem("t") || Math.random().toString(36).slice(2);
sessionStorage.setItem("t", token);
let room = sessionStorage.getItem("r") || "", notice = "", pollSeq = 0, applied = 0, netFail = 0, wl = null;
let lastLeft = null, wasDead = null, nbOpen = false;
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
  let s = day ? `<circle cx="160" cy="30" r="20" fill="#ffb703"/>`
    : `<circle cx="160" cy="28" r="18" fill="#fefae0"/><circle cx="152" cy="23" r="16" fill="#111635"/>`
      + [[20,15],[55,30],[90,10],[120,35],[185,60],[40,55]].map(([x,y]) => `<circle cx="${x}" cy="${y}" r="1.5" fill="#fff"/>`).join("");
  [55,80,45,95,60,75,50].forEach((h,i) => {
    s += `<rect x="${i*29}" y="${110-h}" width="27" height="${h}" fill="${day?"#457b9d":"#05070f"}"/>`;
    for(let y = 118-h; y < 100; y += 16) if((y+i)%3) s += `<rect x="${i*29+8}" y="${y}" width="6" height="8" fill="#ffd166"/>`;
  });
  return svg(s, 110);
}

let last = "", news = null, audio, flipped = false, lastPhase = "";
const HINT = {};
const COLORS = {[K]:"#e63946", [D]:"#2a9d8f", [S]:"#f4a261", [C]:"#8ecae6", [T]:"#c9a227", [J]:"#c77dff", [M]:"#ffd166", [GD]:"#6d9dc5", [WT]:"#9d8df1"};
function flip(){ flipped = !flipped; last = ""; poll(); }
function roleCard(v){
  if(!flipped) return `<div class="card back" onclick="flip()"><div style="font-size:60px">؟</div>
    <b>بطاقتي</b><br><small>اضغط لكشف الاسم والدور</small></div>`;
  return `<div class="card" style="border-color:${COLORS[v.role]}" onclick="flip()">${ART[v.role]}
    <b>${esc(v.me)}</b><h2 style="color:${COLORS[v.role]};font-size:34px;margin:4px">${esc(v.role)}</h2>
    <small>${esc(HINT[v.role] || "")}</small>
    ${v.secret.map(l => "<p>" + esc(l) + "</p>").join("")}<small>اضغط على البطاقة لإخفائها</small></div>`;
}
const esc = s => String(s).replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const TONES = {tick:[784], night:[196,165,131], kill:[300,220,140], save:[523,659,784,1047], shot:[60], win:[523,523,784,1047]};
function play(names){
  if(!audio) return;
  let t = audio.currentTime;
  names.flatMap(n => TONES[n]).forEach(f => {
    const o = audio.createOscillator(), g = audio.createGain();
    o.type = f < 100 ? "sawtooth" : "triangle"; o.frequency.value = f;
    g.gain.setValueAtTime(.3, t); g.gain.exponentialRampToValueAtTime(.001, t + .3);
    o.connect(g).connect(audio.destination); o.start(t); o.stop(t + .3); t += .25;
  });
}
document.addEventListener("click", () => {
  audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume();
  keepAwake();
});
Object.assign(HINT, {[K]:"اقتل المواطنين دون أن يكتشفك أحد", [D]:"عالج لاعباً كل ليلة لتنقذه",
  [S]:"رصاصة واحدة: أصب قاتلاً وإلا خرجت معه", [C]:"اكشف القتلة بالنقاش والتصويت",
  [T]:"تحقق كل ليلة من لاعب", [J]:"أقنعهم بإخراجك فتفوز وحدك", [M]:"صوتك يُعدّ بصوتين", [GD]:"احمِ لاعباً من القتل والإسكات", [WT]:"اكشف دور لاعب واحد مرة واحدة"});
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
      room:document.getElementById("code").value.trim(),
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
  document.getElementById("clock").textContent = v.left === null ? "" :
    Math.floor(v.left/60) + ":" + String(v.left%60).padStart(2,"0");
  const urgent = v.left !== null && v.left > 0 && v.left <= 10;
  if(urgent && lastLeft !== v.left){ play(["tick"]); if(v.vibrate && navigator.vibrate) navigator.vibrate(120); }
  lastLeft = v.left;
  const cls = [];
  if(v.fx) cls.push(v.phase === "night" ? "fxnight" : ["day","vote","defense","confirm","result","last"].includes(v.phase) ? "fxday" : "");
  if(v.dead) cls.push("dead");
  if(urgent) cls.push("urgent");
  document.body.className = cls.join(" ");
  if(v.role){
    if(v.dead && wasDead === false){ play(["kill"]); if(v.vibrate && navigator.vibrate) navigator.vibrate(600); }
    wasDead = !!v.dead;
  }
  if(news !== null && v.news.id !== news){
    play(v.news.sounds);
    if(v.vibrate && navigator.vibrate) navigator.vibrate([150,80,150]);
    if(v.narrator && v.news.say && window.speechSynthesis){
      const u = new SpeechSynthesisUtterance(v.news.say); u.lang = "ar-SA"; speechSynthesis.speak(u);
    }
  }
  news = v.news.id;
  if(v.phase !== lastPhase){ flipped = false; lastPhase = v.phase; }
  const key = JSON.stringify({...v, left:0, f:flipped});
  if(key === last) return;
  last = key;
  const app = document.getElementById("app");
  if(["home", "join", "busy", "kicked"].includes(v.phase)){
    app.innerHTML = '<h2>☾ مدينة المافيا</h2>' + city() +
      (notice ? '<p style="color:#e63946">' + esc(notice) + "</p>" : "") +
      (v.phase === "busy" ? "<p>اللعبة جارية. للعودة أدخل اسمك الأصلي مع رقم الغرفة</p>" : "") +
      '<input id="name" maxlength="15" placeholder="اسمك" value="' + esc(ls("nm")) + '">' +
      '<input id="code" inputmode="numeric" maxlength="6" placeholder="رقم الغرفة" value="' + esc(room) + '">' +
      '<p id="err" style="color:#ffd166"></p>' +
      '<button style="background:#e63946" onclick="enter(0)">دخول الغرفة</button>' +
      '<button style="background:#2a9d8f" onclick="enter(1)">إنشاء غرفة جديدة</button>' +
      '<details style="margin-top:14px;text-align:right"><summary>❓ كيف تلعب؟</summary>' +
      '<p>يحصل كل لاعب سراً على دور. في الليل يتحرك أصحاب الأدوار الخاصة: القاتل يقتل، والدكتور يعالج، وهكذا.<br>' +
      'في الصباح يُعلن من خرج، ثم تتناقشون وتصوّتون لإخراج من تشكون فيه.<br>' +
      'يفوز المواطنون إذا خرج كل القتلة، وتفوز المافيا إذا صار عددها مثل عدد الباقين أو أكثر.<br>' +
      'أنشئ غرفة وأرسل رقمها لأصدقائك، وتحتاجون إلى 4 لاعبين على الأقل.</p></details>';
  } else {
    const pres = v.presence || [], off = pres.filter(p => !p[1]).length;
    const presHtml = pres.length ? "<details" + (off ? " open" : "") + ' style="margin:6px 0"><summary style="color:' +
      (off ? "#ff6b6b" : "#8ecae6") + '">' + (off ? "🔴 " + off + " غير متصل، " : "🟢 ") + "المتصلون " + (pres.length - off) + "/" + pres.length +
      "</summary>" + pres.map(p => '<span style="display:inline-block;margin:3px;padding:4px 10px;border-radius:12px;background:' +
      (p[1] ? "#2a9d8f" : "#c1121f") + '">' + (p[1] ? "🟢 " : "🔴 ") + esc(p[0]) + "</span>").join("") + "</details>" : "";
    const deadHtml = v.dead ? '<p style="background:#2b2d42">👻 خرجت من اللعبة، أنت الآن متفرج</p>' : "";
    const tipHtml = v.tip ? '<p style="font-size:14px;opacity:.85">💡 ' + esc(v.tip) + "</p>" : "";
    const nbFocus = document.activeElement && document.activeElement.id === "nb";
    const nbHtml = v.role ? '<details' + (nbOpen ? " open" : "") + ' ontoggle="nbOpen=this.open"><summary>📝 دفتري السري</summary>' +
      '<textarea id="nb" rows="4" style="width:100%;box-sizing:border-box;border-radius:10px;padding:8px" oninput="saveNb(this.value)" ' +
      'placeholder="دوّن شكوكك هنا، لا يراها غيرك"></textarea></details>' : "";
    const alertHtml = (v.alerts || []).map(a => '<p style="background:#f4a261;color:#111">' + esc(a) + "</p>").join("");
    const old = document.getElementById("msg"), keep = old ? old.value : "", focused = old && document.activeElement === old;
    app.innerHTML = (v.title ? "<h2>" + esc(v.title) + "</h2>" : "") + (v.role ? roleCard(v) : v.art ? ART[v.art] : city(v.phase === "day" || v.phase === "vote")) +
      (v.out && v.out.role ? ART[v.out.role] : "") + deadHtml + alertHtml + presHtml + nbHtml + tipHtml +
      v.lines.map(l => `<p style="color:${l[1]}">${esc(l[0])}</p>`).join("") +
      v.board.map(r => `<div class="row"><b>${esc(r[0])}: ${r[1].length}</b><br>${esc(r[1].join("، "))}</div>`).join("") +
      (v.input ? '<input id="msg" maxlength="80" placeholder="' + esc(v.input) + '"><button style="background:#2a9d8f" onclick="sendMsg()">إرسال</button>' : "") +
      v.buttons.map((b,i) => `<button data-i="${i}" style="background:${b[3]}">${esc(b[0])}</button>`).join("");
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
setInterval(poll, 1000); poll();
</script></html>"""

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
        "presence": [], "alerts": [], "dead": False, "fx": False, "tip": ""}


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
            if self.path.startswith("/health"):
                return self.reply("ok", "text/plain")
            if not self.path.startswith("/state"):
                return self.reply(PAGE, "text/html")
            query = parse_qs(urlparse(self.path).query)
            token, code = query.get("t", [""])[0], norm_code(query.get("r", [""])[0])
            with lock:
                room = rooms.get(code)
                if room:
                    room.last = time.time()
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
            if action == "join":
                return {"error": room.join(token, value), "code": code}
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
