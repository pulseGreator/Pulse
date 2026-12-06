# -*- coding: utf-8 -*-
"""Pulse Mobile - ШІ-помічник для Android (Kivy). Чат, пошук в інтернеті, генерація картинок."""
import os
import re
import json
import time
import random
import threading
import urllib.parse
import html as _html

import requests
from kivy.app import App
from kivy.clock import Clock
from kivy.core.clipboard import Clipboard
from kivy.core.window import Window
from kivy.lang import Builder
from kivy.metrics import dp, sp
from kivy.properties import BooleanProperty, ListProperty
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.widget import Widget

Window.softinput_mode = "below_target"

AI_LANGS = ["Авто (як у користувача)", "Українська", "English", "Русский", "Polski",
            "Deutsch", "Français", "Español", "Italiano", "Türkçe"]
PERSONAS = {
    "звичайний": "Be friendly and natural, and adapt to how the user talks: casual with casual users, precise with serious ones.",
    "ввічливий": "Be very polite and formal, address the user respectfully.",
    "жартівливий": "Be witty and playful, add a short joke when it fits, but never slow the task down.",
    "наставник": "Act as a patient teacher: briefly explain what you do and why.",
    "мінімалістичний": "Use as few words as possible.",
}
DEFAULT_CFG = {
    "provider": "ollama",            # ollama | openai
    "ollama_url": "http://192.168.0.100:11434",
    "openai_url": "https://api.openai.com/v1",
    "api_key": "", "model": "gemma3",
    "ai_lang": AI_LANGS[1], "persona": "звичайний",
    "custom_prompt": "", "web_search": True,
}
UA = ("Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Mobile Safari/537.36")
WEB_RE = re.compile(r"новин|сьогодні|зараз|курс|погод|ціна|ціни|скільки коштує|останн|хто такий|"
                    r"знайди|пошукай|загугли|news|today|latest|current|price|weather|search|"
                    r"новост|сегодня|погода|курс", re.I)
IMG_RE = re.compile(r"^\s*(/img|намалюй|згенеруй (картинку|зображення|малюнок)|draw)\s+(.+)", re.I | re.S)


class LLMError(Exception):
    pass


# ======================= МЕРЕЖА =======================
def clean_think(t):
    t = re.sub(r"<think>.*?</think>", "", t or "", flags=re.S)
    t = re.sub(r"<think>.*$", "", t, flags=re.S)  # ще не закритий блок роздумів
    return t.lstrip()


def _err(e):
    if isinstance(e, requests.exceptions.ConnectionError):
        return "Не вдалося підʼєднатися до сервера. Перевір адресу й інтернет у Налаштуваннях."
    if isinstance(e, requests.exceptions.Timeout):
        return "Сервер не відповів вчасно."
    return str(e)[:300]


def stream_chat(cfg, messages, on_token, should_stop):
    acc = ""
    try:
        if cfg["provider"] == "ollama":
            url = cfg["ollama_url"].rstrip("/") + "/api/chat"
            body = {"model": cfg["model"], "messages": messages, "stream": True,
                    "options": {"temperature": 0.6, "num_ctx": 8192}}
            with requests.post(url, json=body, stream=True, timeout=(10, 240)) as r:
                if r.status_code != 200:
                    raise LLMError("Ollama HTTP %s: %s" % (r.status_code, r.text[:200]))
                for line in r.iter_lines(decode_unicode=True):
                    if should_stop():
                        break
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if obj.get("error"):
                        raise LLMError("Ollama: " + str(obj["error"])[:300])
                    piece = (obj.get("message") or {}).get("content") or ""
                    if piece:
                        acc += piece
                        on_token(acc)
                    if obj.get("done"):
                        break
        else:
            url = cfg["openai_url"].rstrip("/") + "/chat/completions"
            headers = {"Authorization": "Bearer " + cfg["api_key"]} if cfg.get("api_key") else {}
            body = {"model": cfg["model"], "messages": messages, "temperature": 0.6, "stream": True}
            with requests.post(url, json=body, headers=headers, stream=True, timeout=(10, 240)) as r:
                if r.status_code != 200:
                    raise LLMError("API HTTP %s: %s" % (r.status_code, r.text[:200]))
                r.encoding = "utf-8"
                for line in r.iter_lines(decode_unicode=True):
                    if should_stop():
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        obj = json.loads(payload)
                        piece = (obj["choices"][0].get("delta") or {}).get("content") or ""
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue
                    if piece:
                        acc += piece
                        on_token(acc)
    except requests.exceptions.RequestException as e:
        raise LLMError(_err(e))
    if not clean_think(acc) and not should_stop():
        raise LLMError("Модель повернула порожню відповідь. Перевір назву моделі.")
    return acc


def list_models(cfg):
    try:
        if cfg["provider"] == "ollama":
            r = requests.get(cfg["ollama_url"].rstrip("/") + "/api/tags", timeout=8)
            return [m["name"] for m in r.json().get("models", []) if m.get("name")]
        headers = {"Authorization": "Bearer " + cfg["api_key"]} if cfg.get("api_key") else {}
        r = requests.get(cfg["openai_url"].rstrip("/") + "/models", headers=headers, timeout=8)
        return [m["id"] for m in r.json().get("data", []) if m.get("id")]
    except Exception as e:
        raise LLMError(_err(e))


def _strip_html(s):
    s = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", s or "")
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", _html.unescape(s)).strip()


def web_search(query, n=6):
    """Пошук DuckDuckGo. Повертає короткий текст для ШІ."""
    r = requests.get("https://html.duckduckgo.com/html/", params={"q": query},
                     headers={"User-Agent": UA, "Accept-Language": "uk,en;q=0.8"}, timeout=15)
    found = re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
                       r'class="result__snippet"[^>]*>(.*?)</a>', r.text, re.S)
    out = []
    for href, title, snip in found[:n]:
        m = re.search(r"uddg=([^&]+)", href)
        if m:
            href = urllib.parse.unquote(m.group(1))
        out.append("%d. %s - %s <%s>" % (len(out) + 1, _strip_html(title), _strip_html(snip)[:260], href))
    return "\n".join(out)


def free_image(prompt, size=(768, 768)):
    """Безкоштовна генерація картинки (Pollinations, без ключа). -> bytes"""
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt[:900], safe="") + "?" +
           urllib.parse.urlencode({"width": size[0], "height": size[1], "model": "flux",
                                   "seed": random.randint(1, 10**8), "nologo": "true", "private": "true"}))
    last = None
    for _ in range(2):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=180)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return r.content
            last = LLMError("Сервіс зображень відповів HTTP %s." % r.status_code)
        except requests.exceptions.RequestException as e:
            last = LLMError(_err(e))
        time.sleep(2.5)
    raise last or LLMError("Не вдалося згенерувати зображення.")


# ======================= ВІДЖЕТИ =======================
KV = """
#:import dp kivy.metrics.dp
#:import sp kivy.metrics.sp

<Card>:
    canvas.before:
        Color:
            rgba: self.bg
        RoundedRectangle:
            pos: self.pos
            size: self.size
            radius: [dp(16)]

<Btn@Button>:
    background_normal: ''
    background_color: 0.0, 0.0, 0.0, 0.0
    color: 1, 1, 1, 1
    font_size: sp(15)
    canvas.before:
        Color:
            rgba: (0.93, 0.43, 0.08, 1) if self.state == 'normal' else (0.8, 0.35, 0.05, 1)
        RoundedRectangle:
            pos: self.pos
            size: self.size
            radius: [dp(14)]

<FlatBtn@Button>:
    background_normal: ''
    background_color: 0, 0, 0, 0
    color: 0.93, 0.43, 0.08, 1
    font_size: sp(14)

<Field@TextInput>:
    background_normal: ''
    background_active: ''
    background_color: 0.96, 0.96, 0.97, 1
    foreground_color: 0.1, 0.1, 0.12, 1
    cursor_color: 0.93, 0.43, 0.08, 1
    padding: dp(12), dp(10)
    font_size: sp(15)
    multiline: False
    size_hint_y: None
    height: dp(44)

<Cap@Label>:
    color: 0.45, 0.47, 0.52, 1
    font_size: sp(12)
    size_hint_y: None
    height: dp(22)
    text_size: self.width, None
    halign: 'left'

<Root>:
    orientation: 'vertical'
    canvas.before:
        Color:
            rgba: 1, 1, 1, 1
        Rectangle:
            pos: self.pos
            size: self.size
    BoxLayout:
        size_hint_y: None
        height: dp(52)
        padding: dp(8), 0
        canvas.before:
            Color:
                rgba: 0.97, 0.97, 0.98, 1
            Rectangle:
                pos: self.pos
                size: self.size
        FlatBtn:
            text: 'Очистити'
            size_hint_x: None
            width: dp(90)
            on_release: app.clear_chat()
        Label:
            text: 'Pulse'
            bold: True
            color: 0.1, 0.1, 0.12, 1
            font_size: sp(19)
        FlatBtn:
            text: 'Налаштування'
            size_hint_x: None
            width: dp(120)
            on_release: app.show_settings()
    ScreenManager:
        id: sm
        Screen:
            name: 'chat'
            BoxLayout:
                orientation: 'vertical'
                ScrollView:
                    id: scroll
                    bar_width: dp(3)
                    do_scroll_x: False
                    BoxLayout:
                        id: msgs
                        orientation: 'vertical'
                        size_hint_y: None
                        height: self.minimum_height
                        padding: 0, dp(8)
                Label:
                    id: status
                    text: ''
                    color: 0.45, 0.47, 0.52, 1
                    font_size: sp(12)
                    size_hint_y: None
                    height: dp(18) if self.text else 0
                BoxLayout:
                    size_hint_y: None
                    height: dp(56)
                    padding: dp(8), dp(6)
                    spacing: dp(8)
                    Field:
                        id: inp
                        hint_text: 'Напиши повідомлення або /img опис'
                        height: dp(44)
                        write_tab: False
                        on_text_validate: app.send()
                    Btn:
                        id: sendbtn
                        text: 'Стоп' if app.busy else 'Надіслати'
                        size_hint_x: None
                        width: dp(96)
                        on_release: app.send()
        Screen:
            name: 'settings'
            ScrollView:
                do_scroll_x: False
                BoxLayout:
                    id: form
                    orientation: 'vertical'
                    size_hint_y: None
                    height: self.minimum_height
                    padding: dp(16)
                    spacing: dp(6)
                    Cap:
                        text: 'Сервер ШІ'
                    Spinner:
                        id: s_provider
                        text: 'ollama'
                        values: ['ollama', 'openai']
                        size_hint_y: None
                        height: dp(44)
                    Cap:
                        text: 'Адреса Ollama (IP твого ПК, порт 11434)'
                    Field:
                        id: s_ollama
                    Cap:
                        text: 'Адреса OpenAI-сумісного API'
                    Field:
                        id: s_openai
                    Cap:
                        text: 'API-ключ (для openai)'
                    Field:
                        id: s_key
                        password: True
                    Cap:
                        text: 'Модель'
                    Field:
                        id: s_model
                    BoxLayout:
                        size_hint_y: None
                        height: dp(44)
                        spacing: dp(8)
                        FlatBtn:
                            text: 'Завантажити список моделей'
                            on_release: app.load_models()
                        Spinner:
                            id: s_models
                            text: 'обрати'
                            values: []
                            on_text: app.pick_model(self.text)
                    Cap:
                        text: 'Мова відповідей'
                    Spinner:
                        id: s_lang
                        size_hint_y: None
                        height: dp(44)
                    Cap:
                        text: 'Характер'
                    Spinner:
                        id: s_persona
                        size_hint_y: None
                        height: dp(44)
                    BoxLayout:
                        size_hint_y: None
                        height: dp(44)
                        Label:
                            text: 'Пошук в інтернеті'
                            color: 0.1, 0.1, 0.12, 1
                            halign: 'left'
                            text_size: self.size
                            valign: 'middle'
                        Switch:
                            id: s_web
                            active: True
                    Cap:
                        text: 'Свої інструкції для ШІ'
                    Field:
                        id: s_custom
                        multiline: True
                        height: dp(100)
                    Btn:
                        text: 'Зберегти'
                        size_hint_y: None
                        height: dp(48)
                        on_release: app.save_settings()
"""


class Card(BoxLayout):
    bg = ListProperty([0.95, 0.95, 0.96, 1])


class Bubble(BoxLayout):
    """Бульбашка з текстом. Довге натискання копіює текст."""

    def __init__(self, role, text="", **kw):
        super().__init__(size_hint_y=None, padding=(dp(10), dp(3)), **kw)
        self.role = role
        user = role == "user"
        self.card = Card(size_hint=(None, None), padding=dp(12))
        self.card.bg = [0.93, 0.43, 0.08, 1] if user else [0.95, 0.95, 0.96, 1]
        self.label = Label(text=text, size_hint=(None, None), halign="left", valign="top",
                           font_size=sp(15), color=(1, 1, 1, 1) if user else (0.1, 0.1, 0.12, 1))
        self.label.bind(texture_size=self._fit)
        self.card.add_widget(self.label)
        spacer = Widget()
        if user:
            self.add_widget(spacer)
            self.add_widget(self.card)
        else:
            self.add_widget(self.card)
            self.add_widget(spacer)
        Window.bind(width=lambda *_: self._relayout())
        self._relayout()

    def _relayout(self):
        self.label.text_size = (Window.width * 0.76, None)
        self._fit()

    def _fit(self, *_):
        w, h = self.label.texture_size
        self.label.size = (max(w, dp(10)), max(h, dp(18)))
        self.card.size = (self.label.width + dp(24), self.label.height + dp(24))
        self.height = self.card.height + dp(6)

    def set_text(self, t):
        self.label.text = t

    def on_touch_up(self, touch):
        if self.card.collide_point(*touch.pos) and touch.grab_current is None \
                and touch.time_end - touch.time_start > 0.6 and abs(touch.dx) < 5:
            Clipboard.copy(self.label.text)
            App.get_running_app().status("Скопійовано")
        return super().on_touch_up(touch)


class ImageBubble(BoxLayout):
    def __init__(self, path, **kw):
        super().__init__(size_hint_y=None, padding=(dp(10), dp(3)), **kw)
        side = min(Window.width * 0.8, dp(380))
        self.height = side + dp(6)
        img = Image(source=path, size_hint=(None, None), size=(side, side), allow_stretch=True)
        img.reload()
        self.add_widget(img)
        self.add_widget(Widget())


class Root(BoxLayout):
    pass


# ======================= ЗАСТОСУНОК =======================
class PulseApp(App):
    title = "Pulse"
    busy = BooleanProperty(False)

    def build(self):
        Builder.load_string(KV)
        self.cfg_path = os.path.join(self.user_data_dir, "pulse_config.json")
        self.hist_path = os.path.join(self.user_data_dir, "pulse_history.json")
        self.cfg = dict(DEFAULT_CFG)
        try:
            with open(self.cfg_path, encoding="utf-8") as f:
                self.cfg.update(json.load(f))
        except (OSError, ValueError):
            pass
        self.history = []   # {"role","content"} або {"role":"assistant","image":path}
        self.stop_flag = False
        self.root_w = Root()
        self.ids = self.root_w.ids
        Window.bind(on_keyboard=self._on_key)
        Clock.schedule_once(lambda dt: self._load_history(), 0.1)
        return self.root_w

    # ---------- допоміжне ----------
    def status(self, text, secs=2.5):
        self.ids.status.text = text
        if secs:
            Clock.schedule_once(lambda dt: self._clear_status(text), secs)

    def _clear_status(self, text):
        if self.ids.status.text == text:
            self.ids.status.text = ""

    def _scroll_down(self):
        Clock.schedule_once(lambda dt: setattr(self.ids.scroll, "scroll_y", 0), 0.05)

    def _add(self, widget):
        self.ids.msgs.add_widget(widget)
        self._scroll_down()

    def _on_key(self, win, key, *args):
        if key == 27 and self.ids.sm.current == "settings":
            self.ids.sm.current = "chat"
            return True
        return False

    # ---------- історія ----------
    def _save_history(self):
        try:
            with open(self.hist_path, "w", encoding="utf-8") as f:
                json.dump(self.history[-200:], f, ensure_ascii=False)
        except OSError:
            pass

    def _load_history(self):
        try:
            with open(self.hist_path, encoding="utf-8") as f:
                self.history = json.load(f)
        except (OSError, ValueError):
            self.history = []
        for m in self.history:
            if m.get("image") and os.path.exists(m["image"]):
                self._add(ImageBubble(m["image"]))
            elif m.get("content"):
                self._add(Bubble(m["role"], m["content"]))
        if not self.history:
            self._add(Bubble("assistant", "Привіт! Я Pulse. Питай що завгодно, а для картинки напиши "
                                          "/img і опис. Адресу сервера ШІ вкажи в Налаштуваннях."))

    def clear_chat(self):
        if self.busy:
            return
        self.history = []
        self.ids.msgs.clear_widgets()
        self._save_history()
        self.status("Чат очищено")

    # ---------- надсилання ----------
    def send(self):
        if self.busy:
            self.stop_flag = True
            return
        text = self.ids.inp.text.strip()
        if not text:
            return
        self.ids.inp.text = ""
        self.ids.inp.focus = True
        self.busy = True
        self.stop_flag = False
        self.history.append({"role": "user", "content": text})
        self._add(Bubble("user", text))
        m = IMG_RE.match(text)
        if m:
            threading.Thread(target=self._img_worker, args=(m.group(3).strip(),), daemon=True).start()
        else:
            bubble = Bubble("assistant", "…")
            self._add(bubble)
            threading.Thread(target=self._chat_worker, args=(text, bubble), daemon=True).start()

    def _system_prompt(self, search_text):
        c = self.cfg
        lang = c.get("ai_lang") or ""
        lang_rule = ("Reply in the same language the user writes in." if not lang or lang.startswith("Авто")
                     else "Reply in %s." % lang)
        out = ("You are Pulse, a helpful AI assistant on a phone. Answer questions, help with texts and code. "
               "Keep answers compact and readable on a small screen; avoid heavy markdown.\n"
               "Current date: %s\nLANGUAGE: %s\nPERSONALITY: %s\n"
               % (time.strftime("%Y-%m-%d"), lang_rule, PERSONAS.get(c.get("persona"), PERSONAS["звичайний"])))
        extra = (c.get("custom_prompt") or "").strip()
        if extra:
            out += "USER'S OWN INSTRUCTIONS:\n" + extra[:1500] + "\n"
        if search_text:
            out += ("\nWEB SEARCH RESULTS (use them for fresh facts, mention the source site when relevant):\n"
                    + search_text + "\n")
        return out

    def _ui(self, fn):
        Clock.schedule_once(lambda dt: fn(), 0)

    def _finish(self):
        def f():
            self.busy = False
            self.ids.status.text = ""
        self._ui(f)

    def _chat_worker(self, text, bubble):
        search_text = ""
        try:
            if self.cfg.get("web_search") and WEB_RE.search(text):
                self._ui(lambda: self.status("Шукаю в інтернеті…", 0))
                try:
                    search_text = web_search(text)
                except Exception:
                    search_text = ""
            self._ui(lambda: self.status("Pulse думає…", 0))
            msgs = [{"role": "system", "content": self._system_prompt(search_text)}]
            msgs += [{"role": m["role"], "content": m["content"]}
                     for m in self.history[-20:] if m.get("content")]

            def on_token(acc):
                t = clean_think(acc)
                if t:
                    self._ui(lambda: (bubble.set_text(t), self._scroll_down()))

            acc = stream_chat(self.cfg, msgs, on_token, lambda: self.stop_flag)
            final = clean_think(acc) or "(зупинено)"
            self._ui(lambda: bubble.set_text(final))
            self.history.append({"role": "assistant", "content": final})
            self._save_history()
        except LLMError as e:
            err = "Помилка: %s" % e
            self._ui(lambda: bubble.set_text(err))
        except Exception as e:
            err = "Помилка: %s" % e
            self._ui(lambda: bubble.set_text(err))
        finally:
            self._finish()

    def _img_worker(self, prompt):
        try:
            self._ui(lambda: self.status("Малюю картинку, це може зайняти до хвилини…", 0))
            data = free_image(prompt)
            path = os.path.join(self.user_data_dir, "img_%d.jpg" % int(time.time()))
            with open(path, "wb") as f:
                f.write(data)
            self.history.append({"role": "assistant", "image": path})
            self._save_history()
            self._ui(lambda: self._add(ImageBubble(path)))
        except Exception as e:
            err = "Помилка: %s" % e
            self._ui(lambda: self._add(Bubble("assistant", err)))
        finally:
            self._finish()

    # ---------- налаштування ----------
    def show_settings(self):
        i, c = self.ids, self.cfg
        i.s_provider.text = c["provider"]
        i.s_ollama.text = c["ollama_url"]
        i.s_openai.text = c["openai_url"]
        i.s_key.text = c["api_key"]
        i.s_model.text = c["model"]
        i.s_lang.values = AI_LANGS
        i.s_lang.text = c["ai_lang"] if c["ai_lang"] in AI_LANGS else AI_LANGS[1]
        i.s_persona.values = list(PERSONAS)
        i.s_persona.text = c["persona"] if c["persona"] in PERSONAS else "звичайний"
        i.s_web.active = bool(c["web_search"])
        i.s_custom.text = c["custom_prompt"]
        i.sm.current = "settings"

    def save_settings(self):
        i = self.ids
        self.cfg.update({
            "provider": i.s_provider.text, "ollama_url": i.s_ollama.text.strip() or DEFAULT_CFG["ollama_url"],
            "openai_url": i.s_openai.text.strip() or DEFAULT_CFG["openai_url"],
            "api_key": i.s_key.text.strip(), "model": i.s_model.text.strip() or DEFAULT_CFG["model"],
            "ai_lang": i.s_lang.text, "persona": i.s_persona.text, "web_search": i.s_web.active,
            "custom_prompt": i.s_custom.text.strip(),
        })
        try:
            with open(self.cfg_path, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=1)
        except OSError:
            pass
        i.sm.current = "chat"
        self.status("Збережено")

    def load_models(self):
        i = self.ids
        tmp = dict(self.cfg, provider=i.s_provider.text, ollama_url=i.s_ollama.text.strip(),
                   openai_url=i.s_openai.text.strip(), api_key=i.s_key.text.strip())

        def work():
            try:
                names = list_models(tmp)
                self._ui(lambda: (setattr(i.s_models, "values", names),
                                  self.status("Знайдено моделей: %d" % len(names))))
            except LLMError as e:
                self._ui(lambda: self.status(str(e), 5))
        threading.Thread(target=work, daemon=True).start()

    def pick_model(self, name):
        if name and name != "обрати":
            self.ids.s_model.text = name


if __name__ == "__main__":
    PulseApp().run()
