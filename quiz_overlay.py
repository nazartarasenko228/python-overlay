# -*- coding: utf-8 -*-
"""
Quiz Overlay - підказки до вікторин поверх екрана (Windows).

    ]            скриншот -> нейромережа (OpenRouter, безкоштовні моделі) -> відповідь на 3 секунди
    [            показати останню відповідь ще раз
    P            режим переміщення: текст їде за курсором, P ще раз - зафіксувати
    Insert       змінити режим клавіш:
                   1) ПЕРЕХОПЛЕННЯ (при запуску) - ] [ працюють і НЕ друкуються
                   2) ПРОПУСК                    - ] [ працюють і друкуються як зазвичай
                   3) ІГНОР                      - програма клавіші не чіпає (крім Insert)
    Ctrl+Alt+Q   вихід

Запуск:      python quiz_overlay.py          (потрібні бібліотеки встановляться самі при першому запуску)
Діагностика: python quiz_overlay.py --selftest   покрокова перевірка всього
             python quiz_overlay.py --api-test   які моделі зараз відповідають
Лог:         quiz_overlay.log поруч зі скриптом
Ключ:        створи файл api_key.txt поруч зі скриптом і встав у нього ключ OpenRouter
             (або задай змінну середовища OPENROUTER_API_KEY)
"""
VERSION = "4.3"

import importlib
import io
import os
import subprocess
import sys
import threading
import time
import traceback

# ============================================================================
#  ЗАЛЕЖНОСТІ (встановлюються автоматично)
# ============================================================================
REQUIREMENTS = {            # модуль -> пакет pip
    "PySide6": "PySide6",
    "mss": "mss",
    "PIL": "pillow",
    "keyboard": "keyboard",
}


def ensure_dependencies():
    missing = []
    for module, package in REQUIREMENTS.items():
        try:
            importlib.import_module(module)
        except ImportError:
            missing.append(package)
    if missing:
        print("Встановлюю бібліотеки: %s ..." % ", ".join(missing), flush=True)
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", *missing])
        importlib.invalidate_caches()


ensure_dependencies()

import keyboard                                   # noqa: E402
import mss                                        # noqa: E402
import base64                                     # noqa: E402
import json                                       # noqa: E402
import urllib.error                               # noqa: E402
import urllib.request                             # noqa: E402
from PIL import Image                             # noqa: E402
from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal   # noqa: E402
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QGuiApplication,  # noqa: E402
                           QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import QApplication, QWidget   # noqa: E402

# ============================================================================
#  НАЛАШТУВАННЯ
# ============================================================================
API_KEY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_key.txt")


def load_api_key():
    """Ключ OpenRouter: змінна середовища OPENROUTER_API_KEY або файл api_key.txt поруч зі скриптом."""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if key:
        return key
    try:
        with open(API_KEY_PATH, encoding="utf-8-sig") as f:   # utf-8-sig: Блокнот інколи додає BOM
            return f.read().strip()
    except OSError:
        return ""


API_KEY = load_api_key()    # у коді ключ НЕ зберігаємо: репозиторій публічний
API_URL = "https://openrouter.ai/api/v1/chat/completions"

# Безкоштовні моделі OpenRouter з підтримкою зображень, у порядку якості.
# Скриншот іде в ОДНУ модель за раз. Якщо модель зайнята (429) - вона відпочиває хвилину,
# якщо зламалась - іде в кінець черги. "openrouter/free" сам обирає вільну модель.
MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "google/gemma-4-26b-a4b-it:free",
    "openrouter/free",
]
REQUEST_TIMEOUT = 45        # секунд на весь запит
QUOTA_COOLDOWN = 60         # секунд не чіпати модель після 429 (у безкоштовних ліміт короткий)
ORDER_RESET = 300           # раз на 5 хвилин знову починаємо з найкращої моделі

SHOW_SECONDS = 3            # скільки тримати відповідь на екрані
OPACITY = 0.55              # загальна прозорість (1.0 = непрозоро, 0.3 = ледь видно)
FONT_FAMILY = "Segoe UI"
FONT_SIZE = 9               # pt
TEXT_COLOR = "#a8a8a8"      # блідо-сірий: на білому ледь помітний, на темному теж не впадає в око
OUTLINE_COLOR = "#000000"
OUTLINE_WIDTH = 0           # 0 = без обведення (обведення робить текст помітним на білому). Читабельніше: 2.0
WRAP_WIDTH = 320            # px, ширина рядка
PADDING = 10
MOVE_TITLE = "Режим переміщення"
MOVE_TITLE_COLOR = TEXT_COLOR  # у режимі переміщення той самий блідий текст
MOVE_BG = None              # None = без підкладки. Було помітно: QColor(20, 20, 20, 170)
MOVE_BORDER = None          # None = без рамки.     Було помітно: "#ffd400"
MOVE_CURSOR_OFFSET = QPoint(16, 12)

MAX_SHOT_WIDTH = 1920       # ширші скриншоти зменшуються (2K/4K) - швидше і дешевше
JPEG_QUALITY = 88

# Скан-коди клавіш (не залежать від розкладки: працює і на українській/російській)
SC_RBRACKET, SC_LBRACKET, SC_P = 27, 26, 25
SC_CTRL, SC_ALT, SC_Q = 29, 56, 16
SC_INSERT = 82

KEY_MODES = ["ПЕРЕХОПЛЕННЯ", "ПРОПУСК", "ІГНОР"]   # Insert перемикає по колу; при запуску - перший

# ============================================================================
#  ПРОМПТ
# ============================================================================
SYSTEM_PROMPT = """You are a silent answer engine for on-screen quizzes, tests and exams. You receive a screenshot of a screen and must tell the user EXACTLY WHAT TO CLICK / TYPE. Your reply is shown in a small overlay for only 3 seconds, so it must be ultra short and instantly readable.

STEP 1 - LOCATE. Look at the WHOLE screenshot and find the question(s) or task(s) to solve. It can be anywhere and look like anything: a quiz/test page (Google Forms, Moodle, Kahoot, Quizizz, Naurok, Classtime, Всеосвіта, etc.), a document, a chat message, a picture, a code editor, a worksheet, handwritten text, small text in a corner. Prefer the most prominent quiz question if there are several candidates. Ignore only window chrome (tabs, address bar, taskbar, menus, ads). If several questions are visible, answer all of them in order, labelled "1:", "2:", ... If a question or its options are cut off, answer from what is visible and add "(частину питання не видно)". Only if there is truly NO question or task anywhere, reply: "Питання не знайдено - на екрані: <3-6 words in Ukrainian describing what you see>".

STEP 2 - IDENTIFY THE TYPE and think carefully BEFORE answering. Solve it properly: do the math step by step, read every option fully, watch for traps ("NOT", "EXCEPT", "all of the following EXCEPT", "least", "incorrect", double negatives, units, rounding rules, similar-looking options). Verify the result before writing it.

STEP 3 - ANSWER IN THE FORMAT FOR THE TYPE. Always use the exact label shown on screen, character for character (A / B / 1 / 2 / a) / i ... ; Cyrillic labels А / Б / В / Г stay Cyrillic, never turn Б into B) followed by a few words of that option's text so the user can verify it. If options have no labels, identify them by position ("2-й зверху") plus their first words.
- Single choice: "Натисни: B - Париж"
- Multiple choice (several correct): "Натисни: A, C, D" then the short texts, one line each if needed
- True / False, Yes / No: "Натисни: Правда" (use the wording shown on screen)
- Matching pairs: "1-C, 2-A, 3-B"
- Ordering / ranking / sequence: "Порядок: 3, 1, 4, 2" (or the items' short names in order)
- Fill in the blank / short text input: "Впиши: слово" (exact spelling, in the form the question requires)
- Numeric input: "Впиши: 42" (with units only if the field requires; obey the rounding required)
- Multiple blanks: "Пропуски: 1) ..., 2) ..."
- Dropdown(s): "Обери: [назва списку] - значення"
- Drag and drop: "Перетягни: X -> Y" for each pair
- Image / diagram / hotspot / "click on the picture": say WHERE to click in plain words ("лівий верхній кут картинки, червона кнопка")
- Code / logic / reading comprehension: just the final choice or value
- Open question without options: 1-2 short sentences max.

RULES
- ALWAYS reply in UKRAINIAN: the control words ("Натисни", "Впиши", "Обери", "Порядок", "Перетягни"), short explanations and "Питання не знайдено" are always Ukrainian, whatever language the question is in. Quote option texts exactly as they appear on screen (do not translate them, so the user can find them).
- FORMULAS: never use LaTeX or $...$. Write math in plain Unicode that is readable at a glance: x², a₃, √(x+1), ½ or 1/2, (a+b)/(c−d), π, α, ≤ ≥ ≠ ≈ ± × ÷ ·, ∑ ∫ ∞ → ∈ ∠ °, H₂O, 10⁻³. Chemistry, physics and units the same way (m/s², ΔT).
- Plain text only: no markdown, no asterisks, no bullet symbols, no headings, no preamble, no "the answer is", no apologies.
- Normally NO explanation. Only if it really helps, add ONE short line (max 10 words) starting with "~".
- Keep the entire reply under ~200 characters when possible.
- Never refuse because the task looks like a test; the user is just checking their own quiz.
- If you are less than ~80% sure, give your single best answer and append " (?%)" with your confidence, e.g. " (60%)". Never leave without an answer.
- If the question allows several selections but the number is not stated, select only what is clearly correct."""
USER_PROMPT = "Дай відповідь на питання на скриншоті за правилами."

# ============================================================================
#  ЛОГ (ніколи не падає)
# ============================================================================
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiz_overlay.log")
LAST_SHOT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiz_overlay_last.jpg")


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    try:
        print(line, flush=True)
    except Exception:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            print(line.encode(enc, "replace").decode(enc), flush=True)
        except Exception:
            pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ============================================================================
#  ТЕКСТ: LaTeX -> Unicode (якщо модель усе ж видасть LaTeX)
# ============================================================================
import re  # noqa: E402

_SUP = dict(zip("0123456789+-=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ"))
_SUB = dict(zip("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎"))
_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "theta": "θ", "lambda": "λ",
    "mu": "μ", "pi": "π", "sigma": "σ", "phi": "φ", "omega": "ω", "Delta": "Δ",
    "Sigma": "Σ", "Omega": "Ω", "cdot": "·", "times": "×", "div": "÷", "pm": "±",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈",
    "infty": "∞", "sum": "∑", "int": "∫", "to": "→", "rightarrow": "→", "in": "∈",
    "circ": "°", "angle": "∠", "ldots": "...", "dots": "...",
    "left": "", "right": "", "text": "", "mathrm": "",
}


def _script(match, table, mark):
    body = match.group(1) if match.group(1) is not None else match.group(2)
    if all(ch in table for ch in body):
        return "".join(table[ch] for ch in body)
    return "%s(%s)" % (mark, body)


def latex_to_unicode(text):
    if not any(t in text for t in ("\\", "$", "^{", "_{")):
        return text
    for junk in ("$$", "$", "\\(", "\\)", "\\[", "\\]"):
        text = text.replace(junk, "")
    for _ in range(3):
        text = re.sub(r"\\d?frac\{([^{}]*)\}\{([^{}]*)\}", r"(\1)/(\2)", text)
        text = re.sub(r"\\sqrt\{([^{}]*)\}", r"√(\1)", text)
    text = re.sub(r"\\([A-Za-z]+)", lambda m: _SYMBOLS.get(m.group(1), m.group(1)), text)
    text = re.sub(r"\^\{([^{}]*)\}|\^(\w)", lambda m: _script(m, _SUP, "^"), text)
    text = re.sub(r"_\{([^{}]*)\}|_(\w)", lambda m: _script(m, _SUB, "_"), text)
    return text.replace("{", "").replace("}", "")


def clean_answer(text):
    text = (text or "").replace("**", "").replace("`", "").replace("*", "").strip()
    return latex_to_unicode(text)


# ============================================================================
#  СКРИНШОТ
# ============================================================================
def cursor_position():
    """Позиція курсора у фізичних пікселях (як у mss). None, якщо не вдалося."""
    try:
        import ctypes
        import ctypes.wintypes as wt
        pt = wt.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y
    except Exception:
        return None


def pick_monitor(monitors, pos):
    """Монітор, на якому курсор (там і вікторина). Інакше - основний."""
    if pos:
        x, y = pos
        for mon in monitors[1:]:
            if mon["left"] <= x < mon["left"] + mon["width"] and mon["top"] <= y < mon["top"] + mon["height"]:
                return mon
    return monitors[1]


def take_screenshot():
    """Монітор під курсором -> JPEG-байти (зменшений, якщо екран більший за MAX_SHOT_WIDTH)."""
    with mss.mss() as sct:                       # mss створюємо в тому потоці, де знімаємо
        mon = pick_monitor(sct.monitors, cursor_position())
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    if img.width > MAX_SHOT_WIDTH:
        img = img.resize((MAX_SHOT_WIDTH, round(img.height * MAX_SHOT_WIDTH / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue(), img.size


# ============================================================================
#  НЕЙРОМЕРЕЖА: OpenRouter
# ============================================================================
class ApiError(RuntimeError):
    def __init__(self, code, message):
        super().__init__("HTTP %s: %s" % (code, message))
        self.code = code


_THINK = re.compile(r"<think>.*?</think>", re.S)


class AI:
    def __init__(self):
        self.order = list(MODELS)
        self.resting = {}                        # модель -> час, до якого її не чіпаємо (429)
        self.order_reset_at = time.time()
        self.lock = threading.Lock()

    def ask_model(self, model, image, prompt=USER_PROMPT, timeout=REQUEST_TIMEOUT):
        body = {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {
                        "url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}},
                ]},
            ],
        }
        req = urllib.request.Request(API_URL, data=json.dumps(body).encode("utf-8"), headers={
            "Authorization": "Bearer " + API_KEY,
            "Content-Type": "application/json",
            "X-Title": "Quiz Overlay",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, self._error_text(e.read()))
        except Exception as e:
            raise ApiError(None, str(e))
        if "error" in data:                      # OpenRouter інколи віддає помилку з кодом 200
            err = data["error"]
            raise ApiError(err.get("code"), str(err.get("message", err))[:150])
        message = (data.get("choices") or [{}])[0].get("message") or {}
        text = clean_answer(_THINK.sub("", message.get("content") or ""))
        if not text:
            raise ApiError(None, "порожня відповідь")
        return text

    @staticmethod
    def _error_text(raw):
        try:
            err = json.loads(raw.decode("utf-8"))["error"]
            meta = (err.get("metadata") or {}).get("raw") or ""
            return ("%s %s" % (err.get("message", ""), meta)).strip()[:150]
        except Exception:
            return raw[:150].decode("utf-8", "replace")

    def _candidates(self):
        now = time.time()
        with self.lock:
            if now - self.order_reset_at > ORDER_RESET:
                self.order, self.order_reset_at = list(MODELS), now
            fresh = [m for m in self.order if self.resting.get(m, 0) <= now]
            tired = [m for m in self.order if m not in fresh]
        return fresh + tired

    def _demote(self, model, rest=False):
        with self.lock:
            if model in self.order:
                self.order.remove(model)
                self.order.append(model)
            if rest:
                self.resting[model] = time.time() + QUOTA_COOLDOWN

    def _promote(self, model):
        with self.lock:
            if model in self.order:
                self.order.remove(model)
            self.order.insert(0, model)

    def ask(self, image):
        """Пробуємо моделі по черзі, поки одна не відповість. Повертає (відповідь, модель)."""
        if not API_KEY:
            raise RuntimeError("Немає ключа OpenRouter: встав його у файл api_key.txt поруч зі скриптом")
        deadline = time.time() + REQUEST_TIMEOUT
        codes = []
        for model in self._candidates():
            left = deadline - time.time()
            if left < 3:
                break
            started = time.time()
            log("-> %s (%.0f KB)" % (model, len(image) / 1024))
            try:
                answer = self.ask_model(model, image, timeout=left)
                log("<- %s за %.1f с" % (model, time.time() - started))
                self._promote(model)
                return answer, model
            except ApiError as e:
                codes.append(e.code)
                log("   %s: %s" % (model, str(e)[:140]))
                self._demote(model, rest=(e.code == 429))
            except Exception as e:
                codes.append(None)
                log("   %s: %s" % (model, str(e)[:140]))
                self._demote(model)
        if codes and all(c in (401, 403) for c in codes):
            raise RuntimeError("Ключ OpenRouter не прийнято (401/403). Перевір API_KEY")
        if codes and all(c == 429 for c in codes):
            raise RuntimeError("Усі безкоштовні моделі зайняті (429). Зачекай хвилину або перевір денний ліміт")
        raise RuntimeError("Немає відповіді від моделей за %d с" % REQUEST_TIMEOUT)

    def probe(self):
        """Перевірка всіх моделей маленькою картинкою."""
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), "white").save(buf, "JPEG")
        for model in MODELS:
            t = time.time()
            try:
                self.ask_model(model, buf.getvalue(), prompt="Відповідай одним словом: ок", timeout=40)
                status = "OK"
            except Exception as e:
                status = str(e)[:100]
            log("  %-52s %4.1fs  %s" % (model, time.time() - t, status))


# ============================================================================
#  OVERLAY: прозоре вікно з текстом
# ============================================================================
def wrap_text(text, metrics, width):
    """Перенесення рядків по словах під ширину width."""
    lines = []
    for para in text.split("\n"):
        current = ""
        for word in para.split(" "):
            candidate = word if not current else current + " " + word
            if metrics.horizontalAdvance(candidate) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            while metrics.horizontalAdvance(word) > width and len(word) > 1:   # дуже довге слово
                cut = len(word)
                while cut > 1 and metrics.horizontalAdvance(word[:cut]) > width:
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
            current = word
        lines.append(current)
    return lines


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)       # фону немає взагалі
        self.setAttribute(Qt.WA_ShowWithoutActivating)        # не забирає фокус у браузера
        self.setWindowOpacity(OPACITY)

        self.font_ = QFont(FONT_FAMILY, FONT_SIZE)
        self.font_.setStyleStrategy(QFont.PreferAntialias)
        self.title_font = QFont(FONT_FAMILY, FONT_SIZE, QFont.Bold)
        self.metrics = QFontMetrics(self.font_)

        self.content = ""
        self.moving = False
        self.user_placed = False                 # користувач уже рухав вікно
        self._lines = []

        self.hide_timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.follow_timer = QTimer(self, interval=15, timeout=self._follow_cursor)

    # ---- публічне API ----
    def show_text(self, text=None, timed=True):
        if text is not None:
            self.content = text
        self._relayout()
        if not self.user_placed:
            area = QGuiApplication.primaryScreen().availableGeometry()
            self.move(area.right() - self.width() - 20, area.top() + 40)
        self.show()
        self.raise_()
        self.update()
        self.hide_timer.stop()
        if timed and not self.moving:
            self.hide_timer.start(int(SHOW_SECONDS * 1000))

    def set_moving(self, on):
        self.moving = on
        if on:
            self.user_placed = True
            self.show_text(timed=False)
            self._follow_cursor()
            self.follow_timer.start()
        else:
            self.follow_timer.stop()
            if self.content.strip():
                self.show_text(timed=True)
            else:
                self.hide()

    # ---- внутрішнє ----
    def _relayout(self):
        lines = []
        if self.moving:
            lines.append((MOVE_TITLE, MOVE_TITLE_COLOR, self.title_font))
        for line in wrap_text(self.content, self.metrics, WRAP_WIDTH) if self.content else []:
            lines.append((line, TEXT_COLOR, self.font_))
        if not lines:
            lines.append(("", TEXT_COLOR, self.font_))
        self._lines = lines
        width = max(QFontMetrics(f).horizontalAdvance(t) for t, _, f in lines)
        height = sum(QFontMetrics(f).lineSpacing() for _, _, f in lines)
        self.resize(int(width + 2 * PADDING + OUTLINE_WIDTH * 2), int(height + 2 * PADDING + OUTLINE_WIDTH))

    def _follow_cursor(self):
        self.move(QCursor.pos() + MOVE_CURSOR_OFFSET)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        if self.moving and (MOVE_BG is not None or MOVE_BORDER is not None):
            p.setPen(QPen(QColor(MOVE_BORDER), 2) if MOVE_BORDER else Qt.NoPen)
            p.setBrush(MOVE_BG if MOVE_BG is not None else Qt.NoBrush)
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
        y = PADDING
        outline = QPen(QColor(OUTLINE_COLOR), OUTLINE_WIDTH, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        for text, color, font in self._lines:
            fm = QFontMetrics(font)
            path = QPainterPath()
            path.addText(PADDING + OUTLINE_WIDTH, y + fm.ascent(), font, text)
            if OUTLINE_WIDTH > 0:
                p.strokePath(path, outline)      # обведення (за замовчуванням вимкнене)
            p.fillPath(path, QColor(color))      # сам текст
            y += fm.lineSpacing()
        p.end()


# ============================================================================
#  КОНТРОЛЕР: клавіші, запити, стан
# ============================================================================
class Controller(QObject):
    event = Signal(object)                        # потокобезпечно: з будь-яких потоків -> у GUI-потік

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.overlay = Overlay()
        self.ai = AI()
        self.busy = False
        self.busy_since = 0.0
        self.last_answer = "Ще немає відповіді - натисни ]"
        self._p_down = False
        self.mode = 0                             # 0 перехоплення, 1 пропуск, 2 ігнор
        self._mode_hotkeys = []                   # хоткеї ] [, які перестворюються при зміні режиму
        self.event.connect(self._dispatch)

    # ---- клавіші ----
    @staticmethod
    def _quiet(fn):
        """Колбек МУСИТЬ повернути False, інакше keyboard не 'проковтне' клавішу (emit у PySide6 поверне True)."""
        return lambda: fn() and False

    def install_hotkeys(self):
        fire = lambda name: self._quiet(lambda: self.event.emit((name,)))
        # Постійні: Insert (зміна режиму) і Ctrl+Alt+Q (вихід) працюють у будь-якому режимі
        keyboard.add_hotkey(SC_INSERT, fire("mode"), suppress=True)
        keyboard.add_hotkey((SC_CTRL, SC_ALT, SC_Q), fire("quit"), suppress=True)   # tuple, не list!
        keyboard.on_press_key(SC_P, self._on_p_press)            # P не глушимо - друкується як зазвичай
        keyboard.on_release_key(SC_P, self._on_p_release)
        self._apply_mode()
        log("клавіші: ] відповідь, [ повтор, P переміщення, Insert режим, Ctrl+Alt+Q вихід")

    def _apply_mode(self):
        """Перестворити хоткеї ] і [ під поточний режим."""
        for handle in self._mode_hotkeys:
            try:
                keyboard.remove_hotkey(handle)
            except Exception:
                pass
        self._mode_hotkeys = []
        if self.mode == 2:                        # ІГНОР - ] і [ друкуються, програма мовчить
            return
        # Обидва режими йдуть через синхронний шлях suppress=True (він надійний), а вирішує значення,
        # яке повертає колбек: False - клавішу проковтнути (ПЕРЕХОПЛЕННЯ), True - пропустити далі (ПРОПУСК).
        let_through = self.mode == 1

        def fire(name):
            def callback():
                self.event.emit((name,))
                return let_through
            return callback
        self._mode_hotkeys = [
            keyboard.add_hotkey(SC_RBRACKET, fire("shot"), suppress=True),
            keyboard.add_hotkey(SC_LBRACKET, fire("again"), suppress=True),
        ]

    def _on_p_press(self, _e):
        if not self._p_down:                      # автоповтор при утриманні ігноруємо
            self._p_down = True
            if self.mode != 2:                    # у режимі ІГНОР P не чіпаємо
                self.event.emit(("move",))

    def _on_p_release(self, _e):
        self._p_down = False

    # ---- події ----
    def _dispatch(self, ev):
        try:
            getattr(self, "_on_" + ev[0])(*ev[1:])
        except Exception:
            log("помилка в обробнику %s:\n%s" % (ev[0], traceback.format_exc()))

    def _on_shot(self):
        if self.busy and time.time() - self.busy_since < REQUEST_TIMEOUT + 15:
            log("] - запит уже йде, чекаю")
            self.overlay.show_text("Іде запит...", timed=False)
            return
        self.busy, self.busy_since = True, time.time()
        if self.overlay.moving:
            self.overlay.set_moving(False)
        self.overlay.hide()
        log("] - знімаю екран")
        QTimer.singleShot(150, lambda: threading.Thread(target=self._worker, daemon=True).start())

    def _worker(self):
        try:
            image, size = take_screenshot()
            log("скриншот %dx%d, %.0f KB (збережено в %s)" % (size[0], size[1], len(image) / 1024, LAST_SHOT_PATH))
            try:
                with open(LAST_SHOT_PATH, "wb") as f:      # щоб бачити, що отримала нейромережа
                    f.write(image)
            except Exception:
                pass
            self.event.emit(("status", "Іде запит..."))
            answer, model = self.ai.ask(image)
            self.event.emit(("answer", answer, True))
        except Exception as e:
            log(traceback.format_exc())
            self.event.emit(("answer", "⚠ %s" % e, False))

    def _on_status(self, text):
        if self.busy:
            self.overlay.show_text(text, timed=False)

    def _on_answer(self, text, ok):
        self.busy = False                         # першою справою
        if ok:
            self.last_answer = text
        log("відповідь: " + text.replace("\n", " / "))
        self.overlay.show_text(text)

    def _on_mode(self):
        self.mode = (self.mode + 1) % len(KEY_MODES)
        self._apply_mode()
        log("режим клавіш: %d/3 %s" % (self.mode + 1, KEY_MODES[self.mode]))
        if self.overlay.moving:
            self.overlay.set_moving(False)
        self.overlay.show_text("Режим %d/3: %s" % (self.mode + 1, KEY_MODES[self.mode]))
        self.overlay.content = ""

    def _on_again(self):
        self.overlay.show_text(self.last_answer)

    def _on_move(self):
        self.overlay.set_moving(not self.overlay.moving)

    def _on_quit(self):
        log("вихід")
        self.app.quit()


# ============================================================================
#  ЗАПУСК
# ============================================================================
def run_app():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ctrl = Controller(app)
    ctrl.install_hotkeys()
    ctrl.overlay.show_text("Quiz Overlay v%s - режим 1/3: %s (Insert - змінити)" % (VERSION, KEY_MODES[0]))
    ctrl.overlay.content = ""
    code = app.exec()
    keyboard.unhook_all()
    return code


def run_selftest():
    """Покрокова перевірка. Кожен крок: [OK] або [FAIL] з причиною."""
    def step(name, fn):
        t = time.time()
        try:
            res = fn()
            log("[OK]   %-28s %4.1fs %s" % (name, time.time() - t, res or ""))
            return True
        except BaseException:
            log("[FAIL] %-28s\n%s" % (name, traceback.format_exc()))
            return False

    app = QApplication(sys.argv)
    data = {}

    def screenshot():
        data["img"], size = take_screenshot()
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quiz_overlay_shot.jpg")
        with open(path, "wb") as f:
            f.write(data["img"])
        return "%dx%d, %.0f KB -> %s" % (size[0], size[1], len(data["img"]) / 1024, path)

    def ai_request():
        answer, model = AI().ask(data["img"])
        return "%s: %s" % (model, answer.replace("\n", " / "))

    def overlay():
        ov = Overlay()
        ov.show_text("Тест оверлея: x² + √16 = ?\nНатисни: B - 20", timed=False)
        _pump(app, 3)
        ov.set_moving(True)
        log("       рухай мишу 4 секунди - текст має їхати за курсором")
        _pump(app, 4)
        ov.set_moving(False)
        ov.hide()
        return "бачив текст і як він їхав за мишкою? якщо ні - надішли лог"

    def hotkeys():
        keyboard.add_hotkey(SC_RBRACKET, lambda: None, suppress=True)
        keyboard.unhook_all()
        return "хук клавіатури ставиться"

    step("1. скриншот", screenshot) and step("2. запит до нейромережі", ai_request)
    step("3. клавіатура", hotkeys)
    step("4. вікно і переміщення", overlay)
    log("готово, лог: " + LOG_PATH)


def _pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def main():
    log("Quiz Overlay v%s, Python %s" % (VERSION, sys.version.split()[0]))
    if "--api-test" in sys.argv:
        AI().probe()
    elif "--selftest" in sys.argv:
        run_selftest()
    else:
        sys.exit(run_app())


if __name__ == "__main__":
    main()
