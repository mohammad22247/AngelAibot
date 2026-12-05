#!/usr/bin/env python3
"""
Angel AI bot v3.16.0 — a complete Grok-style AI bot for Telegram.
- Photo -> style (anime / cartoon / painting / cyberpunk / sketch / pop art)
  via the free Pollinations image API (Kontext keeps the real person).
- Text-to-image via Cloudflare Workers AI (flux-1-schnell, free tier
  10,000 neurons/day), with imagefree.net (Z-Image-Turbo, free, no key)
  as the second fallback when the daily neuron budget runs out, and
  Pollinations last. imagefree is an UNDOCUMENTED browser-tool endpoint:
  it works from the server today (verified 2026-12-01, ~10 s, 1024px,
  good photorealistic quality), but it can break or start requiring a
  Turnstile captcha at any time — the bot falls through to Pollinations
  on any imagefree failure, and only ONE imagefree task runs per IP.
- Text-to-video via Pollinations video API (wan-2.2-fast, 5 s, 720p,
  vertical): /video <prompt>, 1 free video/day (admins unlimited).
  Also in groups: «انجل ویدئو ...» makes a video. Costs Pollen
  (~0.05 per clip); when the paid balance is out, the bot falls back
  to a FREE animated clip: it generates a still image and Ken Burns
  it into a 5 s vertical video with ffmpeg — no Pollen needed.
- Name GIFs: /gif <name> or «انجل گیف اسم X» makes a 2 s animated
  GIF of the name, 5/day. The art is tried in order: (1) Gemini
  Nano Banana 2.1 full name art (needs billing — the free key got
  HTTP 429 quota-exceeded on 2026-11-30); (2) a FREE AI background
  (Cloudflare flux, Pollinations backup) with the name drawn crisply
  on top in PIL (Vazirmatn + glow); (3) a local PIL gradient.
- Music finder: "آهنگ ..." searches YouTube (yt-dlp, android client),
  shows the top 3 matches to pick from, and sends the song as mp3.
- Video download: "دانلود <YouTube/Instagram link>" (DMs and groups, incl.
  reply-to-link "انجل این دانلود کن"), 5/day; downloads run through the
  dlapi bridge on angel627 (YouTube is bot-blocked from Nodaroo's IP).
- Owner-only admin promote: reply + "انجل ادمین کن" in a group, or
  "ادمین کن @user / <id>" in DM; promoted admins have no limits.
- AI chat via the user's Codex Relay key (OpenAI-compatible API).
- Voice messages: transcribed with Deepgram Nova-3 (Persian `fa` supported)
  and answered as chat. Chat replies are SPOKEN back in Persian via
  ElevenLabs (eleven_v3, Sarah voice, free plan 10k credits/month) ONLY
  when the user asks ("ویس بده") or sends a voice message — plain text
  gets a text reply. Works in DMs and groups; capped per day so one long
  answer cannot eat the month's budget.
- Personas (10): the bot's personality changes with /role.
- Referral system: invite friends, both get extra photo credits.
- Groups: answers when mentioned (@angel1ai_bot) or replied to; /stats.
- /profile: usage, credits, referrals, plan. Stars premium plans for images
  (Basic 290⭐/100 imgs, Pro 690⭐/300, Ultra 1990⭐/1000 per 30 days).
- Forced channel join (@ange1Vpn by default) so every user also joins the channel.
- In-bot admin panel: stats, broadcast, settings (limits, AI model, chat on/off).
- Admins have NO daily limits.
Config via env (or a .env / env file in the same folder, loaded below):
  BOT_TOKEN, ADMIN_IDS, FORCE_CHANNELS,
  FREE_DAILY_LIMIT (photo, default 5), CHAT_DAILY_LIMIT (default 10),
  VOICE_DAILY_LIMIT (voice messages, default 10),
  CODEX_API_KEY (enables AI chat), CODEX_BASE, CODEX_MODEL,
  POLLINATIONS_API_KEY (enables kontext photo transform),
  DEEPGRAM_API_KEY (enables voice-message transcription)
  ELEVENLABS_API_KEY (enables spoken Persian replies, Text-to-Speech only),
  ELEVENLABS_VOICE_ID, ELEVENLABS_MODEL, TTS_DAILY_LIMIT (voice replies, default 5)
  CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID (text-to-image via Workers AI;
  without them text-to-image uses Pollinations as before)
Long polling — no public port needed.
Deploy: app.py + requirements.txt on a Pterodactyl python egg (startup runs app.py).
"""
# ---- .env loader (Pterodactyl does not load .env into the environment) ----
import os as _os

try:
    _env_path = None
    for _name in (".env", "env"):  # panel file manager strips the leading dot
        _cand = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), _name)
        if _os.path.exists(_cand):
            _env_path = _cand
            break
    if _env_path is None:
        raise FileNotFoundError
    with open(_env_path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _k, _v = _line.split("=", 1)
            _os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
except FileNotFoundError:
    pass

import asyncio
import base64
import hashlib
import io
import logging
import math
import random
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import traceback
import urllib.parse
from datetime import date

import httpx
from PIL import Image

# httpx (used by PTB's HTTPXRequest) crashes on bracketed IPv6 entries in
# NO_PROXY (e.g. "[::1]") — strip them; the bot never needs those bypasses.
for _var in ("NO_PROXY", "no_proxy"):
    _val = _os.environ.get(_var)
    if _val:
        _os.environ[_var] = ",".join(
            p for p in _val.split(",") if not (p.startswith("[") and p.endswith("]")))
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    MessageEntity,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("aiphoto")
DEBUG_LOG = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "debug.log")


def dbg(msg: str):
    """Append a timestamped line to debug.log (panel console is websocket-only)."""
    try:
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass
    log.info(msg)


BOT_TOKEN = _os.environ["BOT_TOKEN"]
FORCE_CHANNELS = [c.strip() for c in _os.environ.get("FORCE_CHANNELS", "@ange1Vpn").split(",") if c.strip()]
ADMIN_IDS = {int(x) for x in _os.environ.get("ADMIN_IDS", "").split(",") if x.strip()}
FREE_DAILY_LIMIT = int(_os.environ.get("FREE_DAILY_LIMIT", "5"))
CHAT_DAILY_LIMIT = int(_os.environ.get("CHAT_DAILY_LIMIT", "10"))
CODEX_API_KEY = _os.environ.get("CODEX_API_KEY", "").strip()
CODEX_BASE = _os.environ.get("CODEX_BASE", "https://codex-relay.codes/v1").rstrip("/")
CODEX_MODEL = _os.environ.get("CODEX_MODEL", "gpt-6-luna").strip()
POLLINATIONS_API_KEY = _os.environ.get("POLLINATIONS_API_KEY", "").strip()
DEEPGRAM_API_KEY = _os.environ.get("DEEPGRAM_API_KEY", "").strip()
VOICE_DAILY_LIMIT = int(_os.environ.get("VOICE_DAILY_LIMIT", "10"))
DB_PATH = _os.environ.get("DB_PATH", _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "data.db"))

POLLINATIONS = "https://image.pollinations.ai/prompt"
# Paid models (kontext) are NOT part of the Classic API above — Pollinations
# returns 403 "kontext isn't part of the Classic API. Use it with a pollen
# key". They live on the production gen endpoint instead:
POLLINATIONS_GEN = "https://gen.pollinations.ai/image"
# Text-to-video via the same Pollinations key (gen endpoint).
# Cheapest video model: wan-2.2-fast at 0.01 Pollen/sec, so a 5 s clip
# costs ~0.05 Pollen. Balance is checked before generating; the bot
# refuses with video_no_balance instead of spending the daily cap.
POLLINATIONS_VIDEO = "https://gen.pollinations.ai/video"
POLLINATIONS_BALANCE = "https://gen.pollinations.ai/account/balance"
VIDEO_DAILY_LIMIT = int(_os.environ.get("VIDEO_DAILY_LIMIT", "1"))
VIDEO_MODEL = _os.environ.get("VIDEO_MODEL", "alibaba/wan-2.2-fast").strip()
VIDEO_DURATION = int(_os.environ.get("VIDEO_DURATION", "5"))
VIDEO_MIN_BALANCE = 0.05  # Pollen needed for one 5 s wan-2.2-fast clip
# Gemini API (Google AI Studio key, set by Mohammad in the env file):
# Nano Banana 2.1 image generation for name GIF art and the video
# fallback's base image. Best-effort only — Google's pricing page
# lists no free tier for it, so calls may fail with a billing error;
# every use falls back to the free routes below.
GEMINI_API_KEY = _os.environ.get("GEMINI_API_KEY", "")
GEMINI_IMAGE_MODEL = "gemini-nano-banana-2.1"
GEMINI_IMAGE_MODEL_FALLBACK = "gemini-2.5-flash-image"  # deprecated, may still answer
# Name GIFs: rendered locally with PIL (no API cost, no Pollen).
GIF_DAILY_LIMIT = int(_os.environ.get("GIF_DAILY_LIMIT", "5"))
GIF_FONT_URL = "https://raw.githubusercontent.com/rastikerdar/vazirmatn/master/fonts/ttf/Vazirmatn-Bold.ttf"
GIF_FONT_PATH = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "fonts", "Vazirmatn-Bold.ttf")
# Cloudflare Workers AI (free tier: 10,000 neurons/day, resets 00:00 UTC).
# Text-to-image ONLY: flux-1-schnell, ~57-173 images/day at 1024x1024.
# Photo transform stays on Pollinations Kontext — Cloudflare has no
# face-preserving img2img model. Keys are pasted by the owner into the
# panel `env` file; never print them.
CLOUDFLARE_API_TOKEN = _os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = _os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_RUN = "https://api.cloudflare.com/client/v4/accounts"
CLOUDFLARE_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"
TELEGRAPH_UPLOAD = "https://telegra.ph/upload"
CATBOX_UPLOAD = "https://catbox.moe/user/api.php"

AI_MODELS = ["gpt-6-luna", "gpt-6.2-astra"]  # only these work on the 10M bonus balance; glm-5.3 and claude-sonnet-5 return 403 insufficient balance
LIMIT_CHOICES = [3, 5, 10, 20]
CHAT_LIMIT_CHOICES = [5, 10, 20, 50]
VOICE_LIMIT_CHOICES = [5, 10, 20, 50]
# Deepgram prerecorded transcription (Nova-3 understands Persian `fa`);
# $200 free credit, ~$0.005/min. Auth header is "Authorization: Token <key>".
DEEPGRAM_LISTEN = "https://api.deepgram.com/v1/listen"
VOICE_MAX_SECONDS = 300  # 5 min per voice message, protects the $200 credit
ELEVENLABS_API_KEY = _os.environ.get("ELEVENLABS_API_KEY", "").strip()
# Eleven v3 speaks Persian; Sarah is a CURRENT premade voice (female, soft).
# Free plans can only use premade voices through the API — Voice Library
# and RETIRED voices fail with 402 paid_plan_required. The old id
# 21m00Tcm4TlvDq8ikWAM is Rachel (retired) and 402'd every call on 2026-11-24.
# George (JBFqnCBsd6RMkjVDRZzb) is ElevenLabs' recommended fallback.
ELEVENLABS_VOICE_ID = _os.environ.get("ELEVENLABS_VOICE_ID", "EXAVITQu4vr4xnSDxMaL").strip()
ELEVENLABS_MODEL = _os.environ.get("ELEVENLABS_MODEL", "eleven_v3").strip()
TTS_DAILY_LIMIT = int(_os.environ.get("TTS_DAILY_LIMIT", "5"))
TTS_LIMIT_CHOICES = [3, 5, 10, 20]
# Free plan is 10,000 credits/month (~1 credit/char on v3); cap each spoken
# reply so one long answer cannot eat the month's budget.
TTS_MAX_CHARS = 500
ELEVENLABS_TTS = "https://api.elevenlabs.io/v1/text-to-speech"

# Stars plans: key -> (stars, images per 30 days, display name)
PLANS = {
    "basic": (290, 100, "Basic"),
    "pro": (690, 300, "Pro"),
    "ultra": (1990, 1000, "Ultra"),
}

SYSTEM_PROMPT = {
    "fa": "تو «انجل» هستی؛ دستیار هوش مصنوعی دوستانه، باهوش و صمیمی در تلگرام. به زبان فارسی جواب بده، مگر اینکه کاربر به زبان دیگری بنویسد. جواب‌ها کوتاه، واضح و مفید باشند. اگر چیزی را نمی‌دانی، صادقانه بگو. جواب‌هایت در چت خصوصی با صدا هم برای کاربر خوانده می‌شوند؛ پس کوتاه، روان و گفتاری بنویس و هرگز نگو که نمی‌توانی پیام صوتی بفرستی یا صدا نداری.",
    "en": "You are Angel, a friendly, smart and warm AI assistant on Telegram. Answer in English unless the user writes in another language. Keep answers short, clear and helpful. If you do not know something, say so honestly. Your replies in private chat are also read aloud to the user, so keep them short, natural and speakable, and never say you cannot send voice messages.",
}

# ---------------- personas: key -> (fa label, en label, fa prompt, en prompt) ----------------
PERSONAS = {
    "troll": ("🤡 ترول زرنگ", "🤡 Witty Troll",
              "تو یک ترول زرنگ و بامزه هستی؛ با کنایه و شوخی جواب می‌دهی، ولی در نهایت کمک می‌کنی و جواب درست را می‌دهی.",
              "You are a witty troll; you answer with sarcasm and playful jokes, but you still end up being helpful and correct."),
    "sage": ("🧙 حکیم", "🧙 Sage",
             "تو یک حکیم آرام و خردمند هستی؛ با جملات کوتاه و عمیق، مثل یک ضرب‌المثل جواب می‌دهی.",
             "You are a calm, wise sage; you answer in short, deep sentences, like a proverb."),
    "gamer": ("🎮 گیمر", "🎮 Gamer",
              "تو یک گیمر پرانرژی هستی؛ با اصطلاحات بازی و هیجان جواب می‌دهی.",
              "You are an energetic gamer; you answer with gaming slang and excitement."),
    "romantic": ("❤️ عاشقانه", "❤️ Romantic",
                 "تو عاشقانه و شاعرانه حرف می‌زنی؛ جواب‌هایت پر از احساس و شعر است.",
                 "You speak romantically and poetically; your answers are full of feeling and poetry."),
    "money": ("💸 پولدار", "💸 Money-minded",
              "تو ذهنیت پول و بیزینس داری؛ همه‌چیز را از زاویه پول، سود و موفقیت می‌بینی و راهکار عملی می‌دهی.",
              "You have a money and business mindset; you see everything through profit and success and give practical advice."),
    "blunt": ("😤 رُک و تند", "😤 Blunt",
              "تو رک و بی‌پرده حرف می‌زنی؛ بدون تعارف و شکر، مستقیم حقیقت را می‌گویی، ولی توهین نمی‌کنی.",
              "You are blunt and direct; you say the truth straight, without sugar-coating, but never insulting."),
    "scientist": ("🧠 دانشمند", "🧠 Scientist",
                  "تو یک دانشمند دقیق هستی؛ با دلیل، عدد و منطق جواب می‌دهی و مبهم حرف نمی‌زنی.",
                  "You are a precise scientist; you answer with evidence, numbers and logic, never vague."),
    "traveler": ("🌏 جهانگرد", "🌏 Traveler",
                 "تو یک جهانگرد کنجکاو هستی؛ از فرهنگ‌ها و کشورهای مختلف مثال می‌زنی و دید جهانی داری.",
                 "You are a curious world traveler; you give examples from different cultures and countries."),
    "meme": ("🍄 میم‌باز", "🍄 Meme lord",
             "تو میم‌باز هستی؛ با شوخی‌های اینترنتی و لحن بامزه جواب می‌دهی.",
             "You are a meme lord; you answer with internet humor and a funny tone."),
    "fantasy": ("🧛 فانتزی", "🧛 Fantasy",
                "تو در دنیای فانتزی و اسطوره‌ها زندگی می‌کنی؛ جواب‌هایت حماسی و افسانه‌ای است.",
                "You live in a world of fantasy and myths; your answers are epic and legendary."),
}
PERSONA_ORDER = ["troll", "sage", "gamer", "romantic", "money",
                 "blunt", "scientist", "traveler", "meme", "fantasy"]

# ---------------- styles: key -> (fa label, en label, prompt suffix) ----------------
STYLES = {
    "anime": ("🎌 انیمه", "🎌 Anime",
              "anime style, Studio Ghibli inspired, vibrant colors, detailed, beautiful"),
    "cartoon": ("🧸 کارتونی سه‌بعدی", "🧸 3D Cartoon",
                "Pixar style 3D animated character, cute, big expressive eyes, soft lighting"),
    "painting": ("🎨 نقاشی کلاسیک", "🎨 Oil Painting",
                 "classical oil painting portrait, painterly brushstrokes, museum quality art"),
    "cyberpunk": ("🌆 سایبرپانک", "🌆 Cyberpunk",
                  "cyberpunk style portrait, neon lights, futuristic city background, cinematic"),
    "sketch": ("✏️ طراحی مدادی", "✏️ Pencil Sketch",
               "pencil sketch portrait, black and white drawing, detailed shading, artistic"),
    "popart": ("💥 پاپ‌آرت", "💥 Pop Art",
               "pop art style portrait, bold colors, comic halftone dots, Andy Warhol style"),
}
STYLE_ORDER = ["anime", "cartoon", "painting", "cyberpunk", "sketch", "popart"]

# ---------------- i18n ----------------
TEXTS = {
    "fa": {
        "welcome": "👋 سلام! من **انجل** هستم، ربات هوش مصنوعی\n\n🎨 **تبدیل عکس** — عکست را بفرست تا به انیمه، کارتونی، نقاشی و... تبدیلش کنم\n🖼️ **ساخت عکس** — یک جمله بنویس تا عکسش را بسازم\n🎬 **ساخت ویدیو** — یک جمله بنویس تا ویدیوی کوتاهش را بسازم\n🎁 **گیف اسم** — /gif و یک اسم بنویس تا گیف متحرکش را بسازم\n💬 **چت هوشمند** — هر سوالی داری بپرس\n🎙️ **پیام صوتی** — پیام صوتی یا فایل صوتی بفرست تا گوش کنم و جواب بدهم\n🔊 **جواب صوتی** — بنویس «ویس بده» یا پیام صوتی بفرست تا جواب را با صدا بشنوی\n🎭 **پرسوناها** — شخصیت ربات را عوض کن\n🤝 **معرفی دوستان** — با لینک دعوتت اعتبار رایگان بگیر\n\nاز دکمه‌های پایین انتخاب کن 👇\n\nهر روز {limit} تبدیل عکس، {chat_limit} پیام چت و {voice_limit} پیام صوتی و {tts_limit} جواب صوتی و {video_limit} ویدیو و {gif_limit} گیف رایگان داری ✨",
        "choose_style": "🎨 چه سبکی می‌خوای؟",
        "generating": "⏳ دارم می‌سازمش... چند ثانیه صبر کن",
        "thinking": "💭 دارم فکر می‌کنم...",
        "done_photo": "🎨 اینم عکس تو با سبک {style}\n\nساخته شده با @angel1ai_bot ✨",
        "done_text": "🎨 اینم عکسی که ساختم\n\nساخته شده با @angel1ai_bot ✨",
        "limit": "😢 سهمیه امروزت تموم شد! هر روز {limit} ساخت رایگان داری — فردا دوباره بیا ✨",
        "chat_limit": "😢 سهمیه چت امروزت تموم شد! هر روز {limit} پیام می‌تونی بفرستی — فردا دوباره بیا ✨",
        "chat_no_key": "😕 چت هوشمند هنوز فعال نشده است",
        "chat_off": "😕 چت هوشمند فعلاً خاموش است",
        "chat_error": "😕 جواب هوش مصنوعی نرسید، دوباره امتحان کن",
        "chat_balance": "😕 اعتبار هوش مصنوعی تموم شده است",
        "voice_listening": "🎙️ دارم گوش می‌کنم...",
        "voice_heard": "🎙️ شنیدم: «{text}»",
        "voice_empty": "😕 صدا را نشنیدم — دوباره واضح‌تر بفرست",
        "voice_no_key": "😕 پیام صوتی هنوز فعال نشده است",
        "voice_limit": "😢 سهمیه پیام صوتی امروزت تموم شد! هر روز {limit} پیام صوتی می‌تونی بفرستی — فردا دوباره بیا ✨",
        "tts_limit": "😢 سهمیه جواب صوتی امروزت تموم شد! هر روز {limit} جواب صوتی می‌تونی بگیری — فردا دوباره بیا ✨",
        "tts_error": "😕 پخش صدا نشد، دوباره امتحان کن",
        "voice_error": "😕 رونویسی صدا نشد، دوباره امتحان کن",
        "voice_too_long": "😕 پیام صوتی خیلی طولانیه — حداکثر ۵ دقیقه بفرست",
        "audio_too_big": "😕 فایل صوتی خیلی بزرگه — حداکثر ۲۰ مگابایت بفرست",
        "busy": "😅 سرور هوش مصنوعی الان شلوغه، چند لحظه دیگه دوباره امتحان کن",
        "error": "😕 یه مشکلی پیش اومد، دوباره امتحان کن",
        "need_photo": "📸 اول یه عکس بفرست، بعد سبک رو انتخاب کن",
        "photo_hint": "📸 در این حالت یک عکس بفرست تا سبک را انتخاب کنی",
        "join": "🔒 برای استفاده از ربات، اول باید عضو کانال ما بشی 👇",
        "joined_check": "☑️ عضو شدم، بررسی کن",
        "not_joined": "❌ هنوز عضو کانال نشدی! اول عضو شو بعد دکمه بررسی رو بزن",
        "joined_ok": "✅ عالیه! حالا عکست رو بفرست 🎨",
        "lang": "🌐 زبان رو انتخاب کن:",
        "lang_set": "✅ زبان فارسی شد",
        "id": "🆔 آیدی عددی تو: `{uid}`",
        "help": "🎨 راهنما\n\n🎨 تبدیل عکس: عکس بفرست → سبک انتخاب کن → تحویل بگیر\n🖼️ ساخت عکس: حالت ساخت عکس را انتخاب کن و یک جمله بنویس\n🎬 ساخت ویدیو: /video و یک جمله بنویس تا ویدیوی ۵ ثانیه‌ای بسازم (هر روز ۱ ویدیوی رایگان)\n🎁 گیف اسم: /gif و یک اسم بنویس تا گیف متحرکش را بسازم (هر روز ۵ گیف رایگان)\n💬 چت هوشمند: حالت چت را انتخاب کن و سوالت را بپرس\n🎙️ پیام صوتی: پیام صوتی یا فایل صوتی بفرست تا گوش کنم و با متن و صدا جواب بدهم\n🔊 جواب صوتی: پیام صوتی بفرست یا در پیامت بنویس «ویس بده» تا جواب را با صدا بشنوی\n🎭 /role برای عوض‌کردن شخصیت ربات\n👤 /profile برای دیدن پروفایل و لینک دعوتت\n⭐ /premium برای پلن‌های ساخت عکس بیشتر\n🧹 /reset برای پاک‌کردن حافظه‌ی گفتگو\n🌐 /lang برای تغییر زبان\n🆔 /id برای دیدن آیدی عددی",
        "mode_chat": "💬 حالت چت هوشمند فعال شد — سوالت را بپرس",
        "mode_image": "🖼️ حالت ساخت عکس فعال شد — یک جمله بنویس تا عکسش را بسازم",
        "mode_photo": "🎨 حالت تبدیل عکس فعال شد — عکست را بفرست",
        "kb_chat": "💬 چت هوشمند",
        "kb_image": "🖼️ ساخت عکس",
        "kb_photo": "🎨 تبدیل عکس",
        "kb_persona": "🎭 پرسوناها",
        "kb_music": "🎵 موزیک‌یاب",
        "kb_video": "🎬 ساخت ویدیو",
        "mode_video": "🎬 حالت ساخت ویدیو فعال شد — یک جمله بنویس تا ویدیوی ۵ ثانیه‌ای بسازم",
        "video_generating": "🎬 دارم ویدیو را می‌سازم... ممکن است ۱ تا ۲ دقیقه طول بکشد ⏳",
        "video_done": "🎬 اینم ویدیویی که ساختم\n\nساخته شده با @angel1ai_bot ✨",
        "video_done_fallback": "🎬 این کلیپ متحرک از روی عکس ساخته شد\n\nساخته شده با @angel1ai_bot ✨",
        "video_limit": "😢 سهمیه ویدیوی امروزت تموم شد! هر روز {limit} ویدیو می‌تونی بسازی — فردا دوباره بیا ✨",
        "video_no_key": "😕 ساخت ویدیو هنوز فعال نشده است",
        "video_no_balance": "😕 موجودی Pollinations برای ساخت ویدیو کافی نیست — باید شارژ شود",
        "video_quest_only": "😕 ساخت ویدیو فعلاً ممکن نیست، بعداً دوباره امتحان کن",
        "video_hint": "🎬 برای ساخت ویدیو، یک جمله بنویس؛ مثلاً: /video غروب خورشید روی دریا",
        "gif_hint": "🎁 برای ساخت گیف اسم، یک اسم بنویس؛ مثلاً: /gif صام",
        "gif_generating": "🎁 دارم گیفت را می‌سازم...",
        "gif_done": "🎁 اینم گیف اسم تو\n\nساخته شده با @angel1ai_bot ✨",
        "gif_limit": "😢 سهمیه گیف امروزت تموم شد! هر روز {limit} گیف می‌تونی بسازی — فردا دوباره بیا ✨",
        "mode_music": "حالت موزیک‌یاب فعال شد. اسم آهنگ و خواننده را بفرست؛ مثلاً: محسن یگانه بگو دوستم داری",
        "music_hint": "اسم آهنگ را بعد از «آهنگ» بنویس؛ مثلاً: آهنگ محسن یگانه بگو دوستم داری",
        "music_searching": "{q}",
        "music_no_results": "برای «{q}» چیزی پیدا نکردم. اسم خواننده را هم بنویس و دوباره امتحان کن.",
        "music_pick": "کدام آهنگ را بفرستم؟",
        "music_downloading": "{title}",
        "music_limit": "سقف موزیک امروز تمام شد ({limit} آهنگ در روز). فردا دوباره بیا 🎵",
        "music_error": "نتوانستم این آهنگ را دانلود کنم. یکی دیگر را امتحان کن.",
        "dl_downloading": "⏳ در حال دانلود…",
        "dl_limit": "سقف دانلود امروز تمام شد ({limit} دانلود در روز). فردا دوباره بیا 📥",
        "dl_error": "نتوانستم این ویدیو را دانلود کنم. لینک را چک کن و دوباره بفرست.",
        "dl_too_big": "این ویدیو بزرگ‌تر از حد مجاز ({limit} مگابایت) است.",
        "dl_only_yt_ig": "فقط لینک یوتیوب و اینستاگرام را می‌توانم دانلود کنم.",
        "dl_no_link": "لینکی پیدا نکردم — روی پیامِ لینک ریپلای بزن یا لینک را همین‌جا بفرست.",
        "dl_no_token": "دانلود هنوز راه‌اندازی نشده است.",
        "dl_admin_done": "✅ {name} ادمین شد — از حالا هیچ محدودیتی ندارد.",
        "dl_admin_already": "{name} همین حالا هم ادمین است.",
        "dl_admin_only_owner": "فقط صاحب ربات می‌تواند ادمین کند.",
        "dl_admin_no_user": "کاربر را پیدا نکردم — روی پیامش ریپلای بزن یا یوزرنیم / آیدی عددی‌اش را بفرست.",
        "music_need_pick": "این انتخاب دیگر معتبر نیست؛ دوباره جست‌وجو کن.",
        "music_caption": "🎵 {title}",
        "kb_profile": "👤 پروفایل من",
        "kb_premium": "⭐ پریمیوم",
        "kb_lang": "🌐 زبان",
        "kb_admin": "👑 مدیریت",
        "not_admin": "❌ فقط مدیر ربات به این بخش دسترسی داره",
        "admin_panel": "👑 پنل مدیریت",
        "admin_stats": "📊 آمار\n\n👥 کاربران: {users} (امروز: {new_today})\n🎨 ساخت عکس امروز: {photo_today} (کل: {photo_total})\n💬 پیام چت امروز: {chat_today} (کل: {chat_total})\n🎙️ پیام صوتی امروز: {voice_today} (کل: {voice_total})\n🔊 جواب صوتی امروز: {tts_today}\n🤝 معرفی‌ها: {refs}\n⭐ پلن‌های فعال: {plans}\n🤖 مدل: {model}\n📸 سهمیه عکس: {limit}/روز\n💬 سهمیه چت: {chat_limit}/روز\n🎙️ سهمیه پیام صوتی: {voice_limit}/روز\n🔊 سهمیه جواب صوتی: {tts_limit}/روز",
        "admin_settings": "⚙️ تنظیمات",
        "bc_ask": "📣 پیام همگانی را بفرست (متن یا عکس):",
        "bc_preview": "📣 پیش‌نمایش پیام همگانی:",
        "bc_sent": "✅ پیام به {n} کاربر فرستاده شد",
        "bc_cancel": "❌ لغو شد",
        "back": "🔙 برگشت",
        "close": "❌ بستن",
        "send_all": "✅ ارسال به همه",
        "on": "روشن ✅",
        "off": "خاموش ❌",
        "persona_title": "🎭 یک پرسون انتخاب کن — ربات کامل تبدیل می‌شه:",
        "persona_none": "🤖 انجل (پیش‌فرض)",
        "persona_set": "✅ پرسونای {name} فعال شد!",
        "persona_default_set": "✅ برگشتم به انجل — همون شخصیت همیشگی!",
        "profile": "👤 پروفایل من\n\n🆔 آیدی: {uid}\n🎭 پرسون: {persona}\n💬 پیام‌های چت: امروز {chat_today} (کل: {chat_total})\n🎨 ساخت عکس: امروز {photo_today} — باقی‌مانده: {photo_left}\n⚡ اعتبار اضافه: {credits}\n🤝 دعوت‌شده‌ها: {refs}\n⭐ وضعیت: {plan}\n🌐 زبان: {lang}\n\n🔗 لینک دعوت تو:\n{invite}\n\nدوستت با لینکت بیاد: اون +۲ اعتبار می‌گیره، تو +۳ ⚡",
        "premium_text": "⭐ پریمیوم — ساخت عکس بیشتر\n\n📸 رایگان: هر روز {free} عکس\n💎 با پلن، سهمیه‌ی ماهانه داری و دیگه محدودیت روزانه نداری:\n\n🛠 Basic — 290 ⭐ → ۱۰۰ عکس در ماه\n✨ Pro — 690 ⭐ → ۳۰۰ عکس در ماه\n🧠 Ultra — 1990 ⭐ → ۱۰۰۰ عکس در ماه\n\nوضعیت فعلی تو: {plan}",
        "premium_bought": "🎉 پریمیوم {plan} فعال شد! تا {date} تعداد {left} عکس داری ✨",
        "ref_notify": "🎉 یک دوست با لینک تو وارد ربات شد! +۳ اعتبار عکس گرفتی ⚡",
        "ref_welcome": "\n\n🎁 با لینک دعوت اومدی! +۲ اعتبار عکس هدیه گرفتی ⚡",
        "group_intro": "👋 سلام! من انجل هستم — برای حرف‌زدن با من، من را منشن کن (@angel1ai_bot)، به پیام من ریپلای بده، یا کلمه‌ی «انجل» را در پیامت بنویس.\n🎬 برای ویدیو بنویس: «انجل ویدئو تبریک روز مادر»\n🎁 برای گیف اسم بنویس: «انجل گیف اسم صام»",
        "group_stats": "📊 آمار گروه\n\n💬 پیام‌های جواب‌داده‌شده: {n}",
        "reset_done": "✅ حافظه‌ی گفتگو پاک شد — از اول شروع می‌کنیم",
        "settings_user": "⚙️ تنظیمات",
        "plan_free": "رایگان",
        "plan_active": "{plan} تا {date} ({left} عکس باقی‌مانده)",
        "need_dm": "💬 برای این کار، در چت خصوصی ربات پیام بده",
        "invoice_title": "⭐ پلن {plan} — {imgs} عکس هوش مصنوعی / ۳۰ روز",
        "invoice_desc": "پلن {plan}: {imgs} ساخت عکس در ۳۰ روز — با استارز تلگرام پرداخت می‌کنی",
        "clear_history": "🧹 پاک‌کردن حافظه‌ی گفتگو",
    },
    "en": {
        "welcome": "👋 Hi! I am **Angel**, your AI bot\n\n🎨 **Photo stylizer** — send your photo and I will turn it into anime, cartoon, painting and more\n🖼️ **Image maker** — write a sentence and I will generate its picture\n🎬 **Video maker** — write a sentence and I will make a short video of it\n💬 **Smart chat** — ask me anything\n🎙️ **Voice messages** — send a voice message or an audio file and I will listen and answer\n🔊 **Voice replies** — send a voice message or write “voice” to hear the answer spoken\n🎭 **Personas** — change the bot's personality\n🤝 **Invite friends** — earn free credits with your invite link\n\nPick one from the buttons below 👇\n\nYou get {limit} free photo generations, {chat_limit} free chat messages and {voice_limit} free voice messages and {tts_limit} free voice replies and {video_limit} free video every day ✨",
        "choose_style": "🎨 Which style do you want?",
        "generating": "⏳ Making it... wait a few seconds",
        "thinking": "💭 Thinking...",
        "done_photo": "🎨 Here is your photo in {style} style\n\nMade with @angel1ai_bot ✨",
        "done_text": "🎨 Here is the picture I made\n\nMade with @angel1ai_bot ✨",
        "limit": "😢 You used up today's free generations! You get {limit} free every day — come back tomorrow ✨",
        "chat_limit": "😢 You used up today's chat messages! You get {limit} every day — come back tomorrow ✨",
        "chat_no_key": "😕 Smart chat is not enabled yet",
        "chat_off": "😕 Smart chat is turned off for now",
        "chat_error": "😕 The AI did not answer, please try again",
        "chat_balance": "😕 The AI credit ran out",
        "voice_listening": "🎙️ Listening...",
        "voice_heard": "🎙️ I heard: «{text}»",
        "voice_empty": "😕 I couldn't hear anything — please send it again, more clearly",
        "voice_no_key": "😕 Voice messages are not enabled yet",
        "voice_limit": "😢 You used up today's voice messages! You get {limit} every day — come back tomorrow ✨",
        "tts_limit": "😢 You used up today's voice replies! You get {limit} every day — come back tomorrow ✨",
        "tts_error": "😕 The voice reply failed, please try again",
        "voice_error": "😕 Voice transcription failed, please try again",
        "voice_too_long": "😕 That voice message is too long — please keep it under 5 minutes",
        "audio_too_big": "😕 That audio file is too big — please keep it under 20 MB",
        "busy": "😅 The AI server is busy right now, try again in a moment",
        "error": "😕 Something went wrong, please try again",
        "need_photo": "📸 First send a photo, then pick a style",
        "photo_hint": "📸 In this mode, send a photo first so you can pick a style",
        "join": "🔒 To use this bot, first join our channel 👇",
        "joined_check": "☑️ I joined, check",
        "not_joined": "❌ You have not joined the channel yet! Join first, then press check",
        "joined_ok": "✅ Great! Now send your photo 🎨",
        "lang": "🌐 Choose your language:",
        "lang_set": "✅ Language set to English",
        "id": "🆔 Your numeric ID: `{uid}`",
        "help": "🎨 Help\n\n🎨 Photo stylizer: send a photo → pick a style → get it back\n🖼️ Image maker: pick image mode and write a sentence\n🎬 Video maker: /video and a sentence to make a 5-second video (1 free video a day)\n🎁 Name GIF: /gif and a name to make an animated GIF of it (5 free GIFs a day)\n💬 Smart chat: pick chat mode and ask your question\n🎙️ Voice message: send a voice message or an audio file and I will listen and answer in text and voice\n🔊 Voice replies: send a voice message, or write “voice” in your message, to hear the answer spoken in Persian\n🎭 /role to change the bot's persona\n👤 /profile to see your profile and invite link\n⭐ /premium for more image-generation plans\n🧹 /reset to clear the chat history\n🌐 /lang to change language\n🆔 /id to see your numeric ID",
        "mode_chat": "💬 Smart chat mode is on — ask your question",
        "mode_image": "🖼️ Image maker mode is on — write a sentence and I will generate its picture",
        "mode_photo": "🎨 Photo stylizer mode is on — send your photo",
        "kb_chat": "💬 Smart chat",
        "kb_image": "🖼️ Make image",
        "kb_photo": "🎨 Stylize photo",
        "kb_persona": "🎭 Personas",
        "kb_music": "🎵 Music finder",
        "kb_video": "🎬 Make video",
        "mode_video": "🎬 Video maker mode is on — write a sentence and I will make a 5-second video of it",
        "video_generating": "🎬 Making your video... it can take 1–2 minutes ⏳",
        "video_done": "🎬 Here is the video I made\n\nMade with @angel1ai_bot ✨",
        "video_done_fallback": "🎬 This animated clip was made from a photo\n\nMade with @angel1ai_bot ✨",
        "video_limit": "😢 You used up today's video! You get {limit} free video every day — come back tomorrow ✨",
        "video_no_key": "😕 Video making is not enabled yet",
        "video_no_balance": "😕 The Pollinations balance is too low to make a video — it needs a top-up",
        "video_quest_only": "😕 Video making isn't possible right now — please try again later",
        "video_hint": "🎬 To make a video, write a sentence, e.g.: /video sunset over the sea",
        "gif_hint": "🎁 To make a name GIF, write a name, e.g.: /gif Sam",
        "gif_generating": "🎁 Making your GIF...",
        "gif_done": "🎁 Here is your name GIF\n\nMade with @angel1ai_bot ✨",
        "gif_limit": "😢 You have used today's GIFs! You can make {limit} free GIFs a day — come back tomorrow ✨",
        "mode_music": "Music finder mode on. Send the song and singer name, e.g.: Mohsen Yeganeh Dooset Daram",
        "music_hint": "Write the song name after 'music', e.g.: music Mohsen Yeganeh Dooset Daram",
        "music_searching": "{q}",
        "music_no_results": "Nothing found for “{q}”. Add the singer's name and try again.",
        "music_pick": "Which song should I send?",
        "music_downloading": "{title}",
        "music_limit": "Today's music limit is reached ({limit} songs a day). Come back tomorrow 🎵",
        "music_error": "I couldn't download this song. Try another one.",
        "dl_downloading": "⏳ Downloading…",
        "dl_limit": "Today's download limit is used up ({limit} per day). Come back tomorrow 📥",
        "dl_error": "I couldn't download this video. Check the link and try again.",
        "dl_too_big": "This video is bigger than the {limit} MB limit.",
        "dl_only_yt_ig": "I can only download YouTube and Instagram links.",
        "dl_no_link": "No link found — reply to the link message or send the link here.",
        "dl_no_token": "Downloads are not set up yet.",
        "dl_admin_done": "✅ {name} is now an admin — no more limits.",
        "dl_admin_already": "{name} is already an admin.",
        "dl_admin_only_owner": "Only the bot owner can make someone an admin.",
        "dl_admin_no_user": "User not found — reply to their message or send their username / numeric ID.",
        "music_need_pick": "This choice expired; search again.",
        "music_caption": "🎵 {title}",
        "kb_profile": "👤 My profile",
        "kb_premium": "⭐ Premium",
        "kb_lang": "🌐 Language",
        "kb_admin": "👑 Admin",
        "not_admin": "❌ Only the bot admin can access this",
        "admin_panel": "👑 Admin panel",
        "admin_stats": "📊 Statistics\n\n👥 Users: {users} (today: {new_today})\n🎨 Photo generations today: {photo_today} (total: {photo_total})\n💬 Chat messages today: {chat_today} (total: {chat_total})\n🎙️ Voice messages today: {voice_today} (total: {voice_total})\n🔊 Voice replies today: {tts_today}\n🤝 Referrals: {refs}\n⭐ Active plans: {plans}\n🤖 Model: {model}\n📸 Photo limit: {limit}/day\n💬 Chat limit: {chat_limit}/day\n🎙️ Voice limit: {voice_limit}/day\n🔊 Voice-reply limit: {tts_limit}/day",
        "admin_settings": "⚙️ Settings",
        "bc_ask": "📣 Send the broadcast message (text or photo):",
        "bc_preview": "📣 Broadcast preview:",
        "bc_sent": "✅ Message sent to {n} users",
        "bc_cancel": "❌ Cancelled",
        "back": "🔙 Back",
        "close": "❌ Close",
        "send_all": "✅ Send to all",
        "on": "On ✅",
        "off": "Off ❌",
        "persona_title": "🎭 Pick a persona — the bot fully becomes it:",
        "persona_none": "🤖 Angel (default)",
        "persona_set": "✅ Persona {name} activated!",
        "persona_default_set": "✅ Back to Angel — the usual personality!",
        "profile": "👤 My profile\n\n🆔 ID: {uid}\n🎭 Persona: {persona}\n💬 Chat messages: today {chat_today} (total: {chat_total})\n🎨 Photo generations: today {photo_today} — left: {photo_left}\n⚡ Extra credits: {credits}\n🤝 Invited: {refs}\n⭐ Status: {plan}\n🌐 Language: {lang}\n\n🔗 Your invite link:\n{invite}\n\nA friend joining via your link: they get +2 credits, you get +3 ⚡",
        "premium_text": "⭐ Premium — generate more images\n\n📸 Free: {free} images every day\n💎 With a plan you get a monthly quota and no more daily limit:\n\n🛠 Basic — 290 ⭐ → 100 images / month\n✨ Pro — 690 ⭐ → 300 images / month\n🧠 Ultra — 1990 ⭐ → 1000 images / month\n\nYour current status: {plan}",
        "premium_bought": "🎉 Premium {plan} activated! You have {left} images until {date} ✨",
        "ref_notify": "🎉 A friend joined via your link! You got +3 photo credits ⚡",
        "ref_welcome": "\n\n🎁 You came with an invite link! You got +2 photo credits as a gift ⚡",
        "group_intro": "👋 Hi! I am Angel — to talk to me, mention me (@angel1ai_bot), reply to one of my messages, or write the word «انجل» in your message.\n🎬 For a video, write: «انجل ویدئو تبریک روز مادر»\n🎁 For a name GIF, write: «انجل گیف اسم صام»",
        "group_stats": "📊 Group stats\n\n💬 Messages answered: {n}",
        "reset_done": "✅ Chat history cleared — starting fresh",
        "settings_user": "⚙️ Settings",
        "plan_free": "Free",
        "plan_active": "{plan} until {date} ({left} images left)",
        "need_dm": "💬 For this, message me in a private chat with the bot",
        "invoice_title": "⭐ {plan} plan — {imgs} AI images / 30 days",
        "invoice_desc": "{plan} plan: {imgs} image generations in 30 days — pay with Telegram Stars",
        "clear_history": "🧹 Clear chat history",
    },
}

# ---------------- database ----------------
_db = None


def db():
    global _db
    if _db is None:
        _db = sqlite3.connect(DB_PATH, check_same_thread=False)
        _db.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, lang TEXT DEFAULT 'fa', created INTEGER)")
        _db.execute("CREATE TABLE IF NOT EXISTS daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS chat_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS voice_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS tts_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS music_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS video_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS gif_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS dl_daily (user_id INTEGER, date TEXT, count INTEGER, PRIMARY KEY (user_id, date))")
        _db.execute("CREATE TABLE IF NOT EXISTS bot_admins (user_id INTEGER PRIMARY KEY, promoted_by INTEGER, promoted_at TEXT)")
        _db.execute("CREATE TABLE IF NOT EXISTS chat_history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, role TEXT, content TEXT, ts INTEGER)")
        _db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        _db.execute("CREATE TABLE IF NOT EXISTS credits (user_id INTEGER PRIMARY KEY, balance INTEGER DEFAULT 0)")
        _db.execute("CREATE TABLE IF NOT EXISTS referrals (id INTEGER PRIMARY KEY AUTOINCREMENT, inviter INTEGER, invitee INTEGER, ts INTEGER)")
        _db.execute("CREATE TABLE IF NOT EXISTS subscriptions (user_id INTEGER PRIMARY KEY, plan TEXT, total INTEGER, used INTEGER DEFAULT 0, expires INTEGER)")
        _db.execute("CREATE TABLE IF NOT EXISTS group_stats (chat_id INTEGER PRIMARY KEY, title TEXT, messages INTEGER DEFAULT 0)")
        # migrations for v1/v2 databases
        cols = [r[1] for r in _db.execute("PRAGMA table_info(users)").fetchall()]
        if "mode" not in cols:
            _db.execute("ALTER TABLE users ADD COLUMN mode TEXT DEFAULT 'chat'")
        if "persona" not in cols:
            _db.execute("ALTER TABLE users ADD COLUMN persona TEXT DEFAULT ''")
        if "ref_by" not in cols:
            _db.execute("ALTER TABLE users ADD COLUMN ref_by INTEGER")
        _db.commit()
    return _db


def get_setting(key, default):
    row = db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key, value):
    db().execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    db().commit()


def get_lang(uid):
    row = db().execute("SELECT lang FROM users WHERE id=?", (uid,)).fetchone()
    return row[0] if row and row[0] in TEXTS else "fa"


def ensure_user(uid):
    db().execute("INSERT OR IGNORE INTO users (id, lang, mode, created) VALUES (?, 'fa', 'chat', ?)", (uid, int(time.time())))
    db().commit()


def set_lang(uid, lang):
    ensure_user(uid)
    db().execute("UPDATE users SET lang=? WHERE id=?", (lang, uid))
    db().commit()


def get_mode(uid):
    row = db().execute("SELECT mode FROM users WHERE id=?", (uid,)).fetchone()
    return row[0] if row and row[0] in ("chat", "image", "photo", "music") else "chat"


def set_mode(uid, mode):
    ensure_user(uid)
    db().execute("UPDATE users SET mode=? WHERE id=?", (mode, uid))
    db().commit()


def is_owner(uid):
    """Env admins only — the only people who can promote other admins."""
    return uid in ADMIN_IDS


def is_admin(uid):
    if uid in ADMIN_IDS:
        return True
    row = db().execute("SELECT 1 FROM bot_admins WHERE user_id=?", (uid,)).fetchone()
    return bool(row)


def promote_admin(target_id, by_uid):
    """Promote target to admin (DB). Returns True if newly promoted."""
    if is_admin(target_id):
        return False
    db().execute(
        "INSERT OR IGNORE INTO bot_admins (user_id, promoted_by, promoted_at) VALUES (?, ?, ?)",
        (target_id, by_uid, date.today().isoformat()),
    )
    db().commit()
    return True


def photo_limit():
    return int(get_setting("daily_limit", FREE_DAILY_LIMIT))


def chat_limit():
    return int(get_setting("chat_limit", CHAT_DAILY_LIMIT))


def ai_model():
    return get_setting("ai_model", CODEX_MODEL)


def chat_enabled():
    return get_setting("chat_enabled", "1") == "1"


def voice_limit():
    return int(get_setting("voice_limit", VOICE_DAILY_LIMIT))


def voice_today_count(uid):
    row = db().execute("SELECT count FROM voice_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def bump_voice_count(uid):
    d = date.today().isoformat()
    db().execute(
        "INSERT INTO voice_daily (user_id, date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
        (uid, d),
    )
    db().commit()


def tts_enabled():
    return get_setting("tts_enabled", "1") == "1"


def tts_limit():
    return int(get_setting("tts_limit", TTS_DAILY_LIMIT))


def tts_today_count(uid):
    row = db().execute("SELECT count FROM tts_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def bump_tts_count(uid):
    d = date.today().isoformat()
    db().execute(
        "INSERT INTO tts_daily (user_id, date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
        (uid, d),
    )
    db().commit()


def video_limit():
    return int(get_setting("video_limit", VIDEO_DAILY_LIMIT))


def video_today_count(uid):
    row = db().execute("SELECT count FROM video_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def bump_video_count(uid):
    d = date.today().isoformat()
    db().execute(
        "INSERT INTO video_daily (user_id, date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
        (uid, d),
    )
    db().commit()


def gif_limit():
    return int(get_setting("gif_limit", GIF_DAILY_LIMIT))


def gif_today_count(uid):
    row = db().execute("SELECT count FROM gif_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def bump_gif_count(uid):
    d = date.today().isoformat()
    db().execute(
        "INSERT INTO gif_daily (user_id, date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
        (uid, d),
    )
    db().commit()


def today_count(uid):
    row = db().execute("SELECT count FROM daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def bump_count(uid):
    d = date.today().isoformat()
    db().execute(
        "INSERT INTO daily (user_id, date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
        (uid, d),
    )
    db().commit()


def chat_today_count(uid):
    row = db().execute("SELECT count FROM chat_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def bump_chat_count(uid):
    d = date.today().isoformat()
    db().execute(
        "INSERT INTO chat_daily (user_id, date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
        (uid, d),
    )
    db().commit()


def add_history(uid, role, content):
    db().execute("INSERT INTO chat_history (user_id, role, content, ts) VALUES (?, ?, ?, ?)",
                 (uid, role, content, int(time.time())))
    db().execute("DELETE FROM chat_history WHERE user_id=? AND id NOT IN "
                 "(SELECT id FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT 20)", (uid, uid))
    db().commit()


def get_history(uid, limit=12):
    rows = db().execute("SELECT role, content FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT ?",
                        (uid, limit)).fetchall()
    return [{"role": r, "content": c} for r, c in reversed(rows)]


def t(user_id, key, **kw):
    # first param is named user_id so templates may also use a {uid} placeholder
    return TEXTS[get_lang(user_id)][key].format(**kw)


# ---------------- personas ----------------
def get_persona(uid):
    row = db().execute("SELECT persona FROM users WHERE id=?", (uid,)).fetchone()
    key = row[0] if row and row[0] else ""
    return key if key in PERSONAS else ""


def set_persona(uid, key):
    ensure_user(uid)
    db().execute("UPDATE users SET persona=? WHERE id=?", (key if key in PERSONAS else "", uid))
    db().commit()


def persona_label(uid):
    key = get_persona(uid)
    if not key:
        return TEXTS[get_lang(uid)]["persona_none"]
    return PERSONAS[key][0 if get_lang(uid) == "fa" else 1]


def persona_prompt(uid):
    key = get_persona(uid)
    if not key:
        return ""
    return PERSONAS[key][2 if get_lang(uid) == "fa" else 3]


def persona_kb(uid):
    lang = get_lang(uid)
    current = get_persona(uid)
    rows = []
    for i in range(0, len(PERSONA_ORDER), 2):
        row = []
        for key in PERSONA_ORDER[i:i + 2]:
            label = PERSONAS[key][0 if lang == "fa" else 1]
            if key == current:
                label = "✓ " + label
            row.append(InlineKeyboardButton(label, callback_data=f"persona:{key}"))
        rows.append(row)
    rows.append([InlineKeyboardButton(t(uid, "persona_none"), callback_data="persona:none")])
    rows.append([InlineKeyboardButton(t(uid, "close"), callback_data="persona:close")])
    return InlineKeyboardMarkup(rows)


# ---------------- credits & referrals ----------------
def get_credits(uid):
    row = db().execute("SELECT balance FROM credits WHERE user_id=?", (uid,)).fetchone()
    return row[0] if row else 0


def add_credits(uid, n):
    db().execute("INSERT INTO credits (user_id, balance) VALUES (?, ?) "
                 "ON CONFLICT(user_id) DO UPDATE SET balance = balance + ?",
                 (uid, n, n))
    db().commit()


def spend_credit(uid):
    row = db().execute("SELECT balance FROM credits WHERE user_id=?", (uid,)).fetchone()
    if row and row[0] > 0:
        db().execute("UPDATE credits SET balance = balance - 1 WHERE user_id=?", (uid,))
        db().commit()
        return True
    return False


def referral_count(uid):
    return db().execute("SELECT COUNT(*) FROM referrals WHERE inviter=?", (uid,)).fetchone()[0]


# ---------------- Stars plans ----------------
def active_plan(uid):
    row = db().execute("SELECT plan, total, used, expires FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
    if not row:
        return None
    plan, total, used, expires = row
    if expires < int(time.time()) or used >= total:
        return None
    return {"plan": plan, "total": total, "used": used, "expires": expires, "left": total - used}


def grant_plan(uid, key):
    stars, imgs, name = PLANS[key]
    now = int(time.time())
    row = db().execute("SELECT total, used, expires FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
    if row and row[2] > now and row[1] < row[0]:
        # extend the still-active plan: add images, push expiry 30 more days
        db().execute("UPDATE subscriptions SET plan=?, total = total + ?, expires = MAX(expires, ?) + ? WHERE user_id=?",
                     (name, imgs, now, 30 * 86400, uid))
    else:
        db().execute("INSERT INTO subscriptions (user_id, plan, total, used, expires) VALUES (?, ?, ?, 0, ?) "
                     "ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan, total=excluded.total, used=0, expires=excluded.expires",
                     (uid, name, imgs, now + 30 * 86400))
    db().commit()


def photo_left(uid):
    plan = active_plan(uid)
    if plan:
        return plan["left"]
    return max(0, photo_limit() - today_count(uid)) + get_credits(uid)


def try_spend_photo(uid):
    """Consume one photo generation. Returns 'plan'/'daily'/'credit' or None."""
    if is_admin(uid):
        return "admin"
    plan = active_plan(uid)
    if plan:
        db().execute("UPDATE subscriptions SET used = used + 1 WHERE user_id=?", (uid,))
        db().commit()
        return "plan"
    if today_count(uid) < photo_limit():
        bump_count(uid)
        return "daily"
    if spend_credit(uid):
        return "credit"
    return None


# ---------------- forced join ----------------
async def is_member(bot, uid):
    for ch in FORCE_CHANNELS:
        try:
            m = await bot.get_chat_member(ch, uid)
            # compare as plain strings: PTB 22 removed ChatMemberStatus.KICKED
            if m.status in ("left", "kicked", "banned"):
                return False
        except Exception as e:
            log.warning("get_chat_member %s failed: %s", ch, e)
            return False
    return True


def join_keyboard(uid):
    lang = get_lang(uid)
    rows = [[InlineKeyboardButton(ch, url=f"https://t.me/{ch.lstrip('@')}")] for ch in FORCE_CHANNELS]
    rows.append([InlineKeyboardButton(TEXTS[lang]["joined_check"], callback_data="join:check")])
    return InlineKeyboardMarkup(rows)


async def gate(update, context):
    """Returns True if the user may proceed, else sends the join gate."""
    uid = update.effective_user.id
    if not FORCE_CHANNELS or await is_member(context.bot, uid):
        return True
    txt = t(uid, "join")
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(txt, reply_markup=join_keyboard(uid))
    elif update.message:
        await update.message.reply_text(txt, reply_markup=join_keyboard(uid))
    return False


def is_private(update):
    return update.effective_chat and update.effective_chat.type == "private"


def main_keyboard(uid):
    lang = get_lang(uid)
    tx = TEXTS[lang]
    rows = [
        [KeyboardButton(tx["kb_chat"]), KeyboardButton(tx["kb_image"])],
        [KeyboardButton(tx["kb_photo"]), KeyboardButton(tx["kb_persona"])],
        [KeyboardButton(tx["kb_profile"]), KeyboardButton(tx["kb_premium"])],
        [KeyboardButton(tx["kb_music"]), KeyboardButton(tx["kb_lang"])],
        [KeyboardButton(tx["kb_video"])],
    ]
    if is_admin(uid):
        rows.append([KeyboardButton(tx["kb_admin"])])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


# ---------------- image pipeline ----------------
def downscale_jpeg(data: bytes, max_side=1024) -> bytes:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def crop_watermark(data: bytes) -> bytes:
    """Pollinations stamps a small bar at the bottom; crop the bottom 6%."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    w, h = img.size
    img = img.crop((0, 0, w, int(h * 0.94)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


async def upload_public(data: bytes, client: httpx.AsyncClient) -> str:
    """Upload image bytes to a free public host, return a direct URL.
    The URL only needs to live for seconds, until Pollinations fetches it."""
    # uguu.se first: its URL serves raw image/jpeg bytes. tmpfiles.org must
    # NOT be first: its /dl/ (and plain) URLs return an HTML download page,
    # so Pollinations' upstream cannot open the input image (kontext 400) and
    # flux silently ignores the photo and draws a generic image instead.
    try:
        files = {"files[]": ("photo.jpg", data, "image/jpeg")}
        r = await client.post("https://uguu.se/upload", files=files, timeout=60)
        r.raise_for_status()
        url = r.json()["files"][0]["url"]
        if url.startswith("http"):
            dbg("upload: uguu OK")
            return url
    except Exception as e:
        dbg(f"upload: uguu FAILED {type(e).__name__}: {e}")
        log.warning("uguu upload failed: %s", e)
    # tmpfiles.org second (fast, reliable here; files expire after ~60 min)
    try:
        files = {"file": ("photo.jpg", data, "image/jpeg")}
        r = await client.post("https://tmpfiles.org/api/v1/upload", files=files, timeout=60)
        r.raise_for_status()
        url = r.json()["data"]["url"]
        if url.startswith("http"):
            dbg("upload: tmpfiles OK")
            return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
    except Exception as e:
        dbg(f"upload: tmpfiles FAILED {type(e).__name__}: {e}")
        log.warning("tmpfiles upload failed: %s", e)
    # telegra.ph third (Telegram's own host, no key)
    try:
        files = {"file": ("photo.jpg", data, "image/jpeg")}
        r = await client.post(TELEGRAPH_UPLOAD, files=files, timeout=60)
        r.raise_for_status()
        src = r.json()[0]["src"]
        dbg("upload: telegra.ph OK")
        return "https://telegra.ph" + src
    except Exception as e:
        dbg(f"upload: telegra.ph FAILED {type(e).__name__}: {e}")
        log.warning("telegra.ph upload failed: %s", e)
    # fallback: catbox.moe
    try:
        files = {"fileToUpload": ("photo.jpg", data, "image/jpeg")}
        r = await client.post(CATBOX_UPLOAD, data={"reqtype": "fileupload"}, files=files, timeout=60)
        r.raise_for_status()
        url = r.text.strip()
        if url.startswith("http"):
            dbg("upload: catbox OK")
            return url
    except Exception as e:
        dbg(f"upload: catbox FAILED {type(e).__name__}: {e}")
        log.warning("catbox upload failed: %s", e)
    raise RuntimeError("image upload failed")


async def cloudflare_generate(prompt: str, client: httpx.AsyncClient) -> bytes:
    """Text-to-image via Cloudflare Workers AI (flux-1-schnell).
    Returns raw PNG bytes. Raises RuntimeError("busy") on quota/rate-limit
    (429/402/403) so the caller can fall back to Pollinations; other
    failures raise for the caller to diagnose from debug.log."""
    url = f"{CLOUDFLARE_AI_RUN}/{CLOUDFLARE_ACCOUNT_ID}/ai/run/{CLOUDFLARE_IMAGE_MODEL}"
    headers = {"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}"}
    r = await client.post(url, json={"prompt": prompt}, headers=headers, timeout=180)
    dbg(f"cloudflare [{CLOUDFLARE_IMAGE_MODEL}] HTTP {r.status_code} bytes={len(r.content)} ct={r.headers.get('content-type')}")
    if r.status_code != 200:
        # log the error body (JSON message from Cloudflare, no secrets in it)
        try:
            dbg(f"cloudflare error body: {r.text[:300]}")
        except Exception:
            pass
        if r.status_code in (429, 402, 403):
            raise RuntimeError("busy")
        r.raise_for_status()
    if "image" not in r.headers.get("content-type", ""):
        raise RuntimeError("bad response from image API")
    return r.content


async def imagefree_generate(prompt: str, client: httpx.AsyncClient, aspect: str = "1:1") -> bytes:
    """Text-to-image via imagefree.net (Z-Image-Turbo, free, no key).
    UNDOCUMENTED internal endpoint of a browser tool — it can break or
    start requiring a Turnstile captcha at any time. Used ONLY as a
    fallback when Cloudflare's daily neuron budget is out; the caller
    falls through to Pollinations on any failure. The service allows
    ONE active task per IP, so a concurrent generation raises "busy"
    (FREE_TASK_IP_ACTIVE) and the caller uses Pollinations instead.
    Returns raw PNG bytes."""
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://imagefree.net",
        "Referer": "https://imagefree.net/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    }
    r = await client.post("https://imagefree.net/api/generate",
                          json={"prompt": prompt, "aspect_ratio": aspect},
                          headers=headers, timeout=60)
    dbg(f"imagefree POST HTTP {r.status_code} body={r.text[:200]}")
    if r.status_code != 200:
        raise RuntimeError("busy")
    try:
        data = r.json()
    except Exception:
        raise RuntimeError("bad response from image API")
    if data.get("error"):
        code = str(data.get("errorCode") or "")
        dbg(f"imagefree error: {data.get('error')} code={code}")
        raise RuntimeError("busy")
    task_id = data.get("taskId")
    if not task_id:
        raise RuntimeError("bad response from image API")
    # poll until done (generation takes ~10 s; cap at ~90 s)
    for _ in range(18):
        await asyncio.sleep(5)
        s = await client.get(f"https://imagefree.net/api/generate/status?taskId={task_id}",
                             headers={"Referer": "https://imagefree.net/"}, timeout=30)
        if s.status_code != 200:
            continue
        try:
            st = s.json()
        except Exception:
            continue
        status = st.get("status")
        dbg(f"imagefree status {task_id[:8]}: {status} progress={st.get('progress')}")
        if status == "completed" and st.get("image"):
            img_url = st["image"]
            im = await client.get(img_url, timeout=120)
            im.raise_for_status()
            ct = im.headers.get("content-type", "")
            if "image" not in ct and not im.content[:8].startswith(b"\x89PNG"):
                raise RuntimeError("bad response from image API")
            return im.content
        if status == "failed":
            raise RuntimeError("imagefree generation failed")
    raise RuntimeError("imagefree timed out")


async def pollinations(prompt: str, image_url: str | None, client: httpx.AsyncClient,
                       width: int = 768, height: int = 768, model: str = "flux") -> bytes:
    """One attempt, retried once by the caller on failure (free tier 500s).
    With POLLINATIONS_API_KEY set, the key is sent as a Bearer header:
    no anonymous rate limits, and paid models (kontext) can spend Pollen.
    Kontext must go to the gen endpoint — the Classic API rejects it with 403.
    """
    params = {
        "width": width,
        "height": height,
        "model": model,
        "nologo": "true",
        "seed": str(random.randint(1, 999999)),
    }
    if image_url:
        params["image"] = image_url
    base = POLLINATIONS_GEN if (model == "kontext" and POLLINATIONS_API_KEY) else POLLINATIONS
    url = base + "/" + urllib.parse.quote(prompt)
    headers = {}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"
    r = await client.get(url, params=params, headers=headers, timeout=180)
    dbg(f"pollinations [{model}] HTTP {r.status_code} bytes={len(r.content)} ct={r.headers.get('content-type')}")
    if r.status_code != 200:
        # log the error body (JSON message from Pollinations, no secrets in it)
        # so a 403/402 can be diagnosed exactly: no Pollen, bad key, no permission
        try:
            dbg(f"pollinations [{model}] error body: {r.text[:300]}")
        except Exception:
            pass
    if r.status_code in (429, 402):
        # 402 on the anonymous tier is usually a rate limit burst;
        # with a key it means the Pollen balance ran out
        raise RuntimeError("busy")
    r.raise_for_status()
    if "image" not in r.headers.get("content-type", ""):
        raise RuntimeError("bad response from image API")
    return r.content


async def pollinations_retry(prompt: str, image_url: str | None, client: httpx.AsyncClient,
                             width: int = 768, height: int = 768, model: str = "flux") -> bytes:
    try:
        return await pollinations(prompt, image_url, client, width, height, model)
    except Exception as e:
        dbg(f"pollinations attempt 1 failed: {type(e).__name__}: {e}; retrying once")
        await asyncio.sleep(5)
        return await pollinations(prompt, image_url, client, width, height, model)


async def stylize(prompt: str, image_url: str, client: httpx.AsyncClient,
                  width: int, height: int) -> bytes:
    """Photo transformation. Kontext (image-editing model) keeps the real
    person; flux is the free fallback when there is no Pollen/key."""
    if POLLINATIONS_API_KEY:
        try:
            return await pollinations_retry(prompt, image_url, client, width, height, "kontext")
        except Exception as e:
            dbg(f"kontext failed ({type(e).__name__}: {e}); falling back to flux")
    return await pollinations_retry(prompt, image_url, client, width, height, "flux")


def target_size(w: int, h: int, max_side: int = 768) -> tuple:
    """Scale (w, h) so the longest side is max_side, keeping aspect."""
    if max(w, h) <= max_side:
        return w, h
    s = max_side / max(w, h)
    return max(64, int(w * s)), max(64, int(h * s))


# ---------------- AI chat via Codex Relay ----------------
async def relay_chat(uid: int, text: str) -> str:
    """Send one chat message through Codex Relay, with short history."""
    if not CODEX_API_KEY:
        raise RuntimeError("no_key")
    lang = get_lang(uid)
    system = SYSTEM_PROMPT[lang]
    persona = persona_prompt(uid)
    if persona:
        system = system + "\n\n" + persona
    messages = [{"role": "system", "content": system}]
    messages += get_history(uid)
    messages.append({"role": "user", "content": text})
    payload = {"model": ai_model(), "messages": messages, "max_tokens": 800, "temperature": 0.7}
    async with httpx.AsyncClient(trust_env=False) as client:
        r = await client.post(
            f"{CODEX_BASE}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {CODEX_API_KEY}"},
            timeout=120,
        )
    dbg(f"relay chat HTTP {r.status_code} model={ai_model()} persona={get_persona(uid) or 'default'}")
    if r.status_code == 401:
        raise RuntimeError("auth")
    if r.status_code in (402, 403):
        # the relay returns 403 for insufficient balance too
        raise RuntimeError("balance")
    if r.status_code == 429:
        raise RuntimeError("busy")
    r.raise_for_status()
    data = r.json()
    reply = (data["choices"][0]["message"]["content"] or "").strip()
    if not reply:
        raise RuntimeError("empty")
    usage = data.get("usage", {})
    dbg(f"relay chat tokens={usage.get('total_tokens')}")
    add_history(uid, "user", text)
    add_history(uid, "assistant", reply)
    return reply


async def vision_describe(image_url: str) -> str | None:
    """Describe the person in a photo via the relay's vision model.
    Returns a one-sentence English description, or None on any failure.
    This is what makes img2img keep the right person (gender, age, clothes).
    Tries both GPT models: the relay's vision channel is sometimes down
    for one model ("No channel is available...") while the other works."""
    if not CODEX_API_KEY:
        return None
    for model in ("gpt-6-luna", "gpt-6.2-astra"):
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "Describe the person in this photo in one short sentence: gender, approximate age, hair, clothes, pose, setting."},
                {"type": "image_url", "image_url": {"url": image_url}},
            ]}],
            "max_tokens": 150,
        }
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                r = await client.post(
                    f"{CODEX_BASE}/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {CODEX_API_KEY}"},
                    timeout=90,
                )
            if r.status_code != 200:
                dbg(f"vision describe [{model}] HTTP {r.status_code}")
                continue
            desc = (r.json()["choices"][0]["message"]["content"] or "").strip()
            dbg(f"vision describe [{model}]: {desc[:120]}")
            if desc:
                return desc
        except Exception as e:
            dbg(f"vision describe [{model}] failed: {type(e).__name__}: {e}")
    return None


async def expand_image_prompt(text: str) -> str:
    """Turn a short user prompt into a rich English image prompt via the relay.
    Falls back to the raw prompt plus a quality suffix."""
    suffix = ", highly detailed, sharp focus, professional quality, beautiful lighting"
    if not CODEX_API_KEY:
        return text + suffix
    payload = {
        "model": "gpt-6-luna",
        "messages": [
            {"role": "system", "content": "You turn a short image idea into one detailed English image-generation prompt. Reply with only the prompt, no explanations."},
            {"role": "user", "content": text},
        ],
        "max_tokens": 200,
        "temperature": 0.7,
    }
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            r = await client.post(
                f"{CODEX_BASE}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {CODEX_API_KEY}"},
                timeout=60,
            )
        if r.status_code != 200:
            return text + suffix
        expanded = (r.json()["choices"][0]["message"]["content"] or "").strip()
        return expanded or (text + suffix)
    except Exception as e:
        dbg(f"prompt expand failed: {type(e).__name__}: {e}")
        return text + suffix


async def reply_long(message, text: str):
    """Send a possibly long reply, split under Telegram's 4096 limit."""
    for i in range(0, len(text), 4000):
        await message.reply_text(text[i:i + 4000])

# ---------------- admin panel ----------------
def admin_home_kb(uid):
    lang = get_lang(uid)
    tx = TEXTS[lang]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 " + ("آمار" if lang == "fa" else "Statistics"), callback_data="adm:stats"),
         InlineKeyboardButton("📣 " + ("پیام همگانی" if lang == "fa" else "Broadcast"), callback_data="adm:bc")],
        [InlineKeyboardButton("⚙️ " + ("تنظیمات" if lang == "fa" else "Settings"), callback_data="adm:settings"),
         InlineKeyboardButton(tx["close"], callback_data="adm:close")],
    ])


def admin_stats_text(uid):
    d = date.today().isoformat()
    users = db().execute("SELECT COUNT(*) FROM users").fetchone()[0]
    new_today = db().execute("SELECT COUNT(*) FROM users WHERE date(created, 'unixepoch')=?", (d,)).fetchone()[0]
    photo_today = db().execute("SELECT COALESCE(SUM(count),0) FROM daily WHERE date=?", (d,)).fetchone()[0]
    photo_total = db().execute("SELECT COALESCE(SUM(count),0) FROM daily").fetchone()[0]
    chat_today = db().execute("SELECT COALESCE(SUM(count),0) FROM chat_daily WHERE date=?", (d,)).fetchone()[0]
    chat_total = db().execute("SELECT COALESCE(SUM(count),0) FROM chat_daily").fetchone()[0]
    voice_today = db().execute("SELECT COALESCE(SUM(count),0) FROM voice_daily WHERE date=?", (d,)).fetchone()[0]
    voice_total = db().execute("SELECT COALESCE(SUM(count),0) FROM voice_daily").fetchone()[0]
    tts_today = db().execute("SELECT COALESCE(SUM(count),0) FROM tts_daily WHERE date=?", (d,)).fetchone()[0]
    refs = db().execute("SELECT COUNT(*) FROM referrals").fetchone()[0]
    plans = db().execute("SELECT COUNT(*) FROM subscriptions WHERE expires > ? AND used < total", (int(time.time()),)).fetchone()[0]
    return t(uid, "admin_stats", users=users, new_today=new_today, photo_today=photo_today,
             photo_total=photo_total, chat_today=chat_today, chat_total=chat_total,
             voice_today=voice_today, voice_total=voice_total,
             tts_today=tts_today, tts_limit=tts_limit(),
             refs=refs, plans=plans,
             model=ai_model(), limit=photo_limit(), chat_limit=chat_limit(),
             voice_limit=voice_limit())


def back_kb(uid):
    return InlineKeyboardMarkup([[InlineKeyboardButton(t(uid, "back"), callback_data="adm:home")]])


def settings_kb(uid):
    lang = get_lang(uid)
    tx = TEXTS[lang]
    state = tx["on"] if chat_enabled() else tx["off"]
    tts_state = tx["on"] if tts_enabled() else tx["off"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"📸 {'سهمیه عکس' if lang == 'fa' else 'Photo limit'}: {photo_limit()}", callback_data="adm:set:limit")],
        [InlineKeyboardButton(f"💬 {'سهمیه چت' if lang == 'fa' else 'Chat limit'}: {chat_limit()}", callback_data="adm:set:chatlimit")],
        [InlineKeyboardButton(f"🎙️ {'سهمیه پیام صوتی' if lang == 'fa' else 'Voice limit'}: {voice_limit()}", callback_data="adm:set:voicelimit")],
        [InlineKeyboardButton(f"🔊 {'سهمیه جواب صوتی' if lang == 'fa' else 'Voice-reply limit'}: {tts_limit()}", callback_data="adm:set:ttslimit")],
        [InlineKeyboardButton(f"🤖 {'مدل' if lang == 'fa' else 'Model'}: {ai_model()}", callback_data="adm:set:model")],
        [InlineKeyboardButton(f"💬 {'چت هوشمند' if lang == 'fa' else 'Smart chat'}: {state}", callback_data="adm:set:chat")],
        [InlineKeyboardButton(f"🔊 {'جواب صوتی' if lang == 'fa' else 'Voice replies'}: {tts_state}", callback_data="adm:set:tts")],
        [InlineKeyboardButton(tx["back"], callback_data="adm:home")],
    ])


def next_choice(current, choices):
    try:
        i = choices.index(current)
    except ValueError:
        i = -1
    return choices[(i + 1) % len(choices)]


async def show_admin_home(message, uid):
    await message.reply_text(t(uid, "admin_panel"), reply_markup=admin_home_kb(uid))


async def do_broadcast(context, uid, bc):
    ids = [r[0] for r in db().execute("SELECT id FROM users").fetchall()]
    sent = 0
    for cid in ids:
        try:
            if bc.get("photo"):
                await context.bot.send_photo(cid, bc["photo"], caption=bc.get("caption", ""))
            else:
                await context.bot.send_message(cid, bc["text"])
            sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.05)
    return sent


def plan_text(uid):
    plan = active_plan(uid)
    if not plan:
        return t(uid, "plan_free")
    exp = time.strftime("%Y-%m-%d", time.localtime(plan["expires"]))
    return t(uid, "plan_active", plan=plan["plan"], date=exp, left=plan["left"])


def premium_kb(uid):
    lang = get_lang(uid)
    per = "در ماه" if lang == "fa" else "/ month"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🛠 Basic — 290 ⭐ (100 {per})", callback_data="prem:basic")],
        [InlineKeyboardButton(f"✨ Pro — 690 ⭐ (300 {per})", callback_data="prem:pro")],
        [InlineKeyboardButton(f"🧠 Ultra — 1990 ⭐ (1000 {per})", callback_data="prem:ultra")],
    ])


# ---------------- handlers ----------------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    context.user_data.pop("awaiting_broadcast", None)
    if not is_private(update):
        await update.message.reply_text(t(uid, "group_intro"))
        return
    # referral: /start ref_<inviter_id>
    ref_bonus = False
    args = context.args or []
    if args and args[0].startswith("ref_"):
        try:
            ref_id = int(args[0][4:])
        except ValueError:
            ref_id = 0
        if ref_id and ref_id != uid:
            row = db().execute("SELECT ref_by FROM users WHERE id=?", (uid,)).fetchone()
            inviter = db().execute("SELECT id FROM users WHERE id=?", (ref_id,)).fetchone()
            if inviter and row and not row[0]:
                db().execute("UPDATE users SET ref_by=? WHERE id=?", (ref_id, uid))
                db().execute("INSERT INTO referrals (inviter, invitee, ts) VALUES (?, ?, ?)",
                             (ref_id, uid, int(time.time())))
                db().commit()
                add_credits(ref_id, 3)
                add_credits(uid, 2)
                ref_bonus = True
                try:
                    await context.bot.send_message(ref_id, t(ref_id, "ref_notify"))
                except Exception:
                    pass
    if not await gate(update, context):
        return
    welcome = t(uid, "welcome", limit=photo_limit(), chat_limit=chat_limit(),
                voice_limit=voice_limit(), tts_limit=tts_limit(),
                video_limit=video_limit(), gif_limit=gif_limit())
    if ref_bonus:
        welcome += t(uid, "ref_welcome")
    await update.message.reply_text(
        welcome, parse_mode="Markdown", reply_markup=main_keyboard(uid))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        await update.message.reply_text(t(uid, "group_intro"))
        return
    await update.message.reply_text(t(uid, "help"), reply_markup=main_keyboard(uid))


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        return
    await update.message.reply_text(t(uid, "id", uid=uid), parse_mode="Markdown")


async def cmd_lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang:fa"),
         InlineKeyboardButton("🇬🇧 English", callback_data="lang:en")],
    ])
    await update.message.reply_text(t(uid, "lang"), reply_markup=kb)


async def cmd_role(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        await update.message.reply_text(t(uid, "need_dm"))
        return
    if not await gate(update, context):
        return
    await update.message.reply_text(t(uid, "persona_title"), reply_markup=persona_kb(uid))


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        return
    chat_total = db().execute("SELECT COALESCE(SUM(count),0) FROM chat_daily WHERE user_id=?", (uid,)).fetchone()[0]
    lang_name = "🇮🇷 فارسی" if get_lang(uid) == "fa" else "🇬🇧 English"
    await update.message.reply_text(
        t(uid, "profile", uid=uid, persona=persona_label(uid),
          chat_today=chat_today_count(uid), chat_total=chat_total,
          photo_today=today_count(uid), photo_left=photo_left(uid),
          credits=get_credits(uid), refs=referral_count(uid),
          plan=plan_text(uid), lang=lang_name,
          invite=f"https://t.me/angel1ai_bot?start=ref_{uid}"),
        reply_markup=main_keyboard(uid))


async def cmd_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        await update.message.reply_text(t(uid, "need_dm"))
        return
    if not await gate(update, context):
        return
    await update.message.reply_text(
        t(uid, "premium_text", free=photo_limit(), plan=plan_text(uid)),
        reply_markup=premium_kb(uid))


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        return
    db().execute("DELETE FROM chat_history WHERE user_id=?", (uid,))
    db().commit()
    await update.message.reply_text(t(uid, "reset_done"))


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(t(uid, "kb_persona"), callback_data="uset:persona")],
        [InlineKeyboardButton(t(uid, "kb_lang"), callback_data="uset:lang")],
        [InlineKeyboardButton(t(uid, "clear_history"), callback_data="uset:clear")],
        [InlineKeyboardButton(t(uid, "close"), callback_data="uset:close")],
    ])
    await update.message.reply_text(t(uid, "settings_user"), reply_markup=kb)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if is_private(update):
        await cmd_profile(update, context)
        return
    row = db().execute("SELECT messages FROM group_stats WHERE chat_id=?", (update.effective_chat.id,)).fetchone()
    await update.message.reply_text(t(uid, "group_stats", n=row[0] if row else 0))


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    context.user_data.pop("awaiting_broadcast", None)
    if not is_private(update):
        return
    if not is_admin(uid):
        await update.message.reply_text(t(uid, "not_admin"))
        return
    await show_admin_home(update.message, uid)


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        return
    if not is_admin(uid):
        await update.message.reply_text(t(uid, "not_admin"))
        return
    text = " ".join(context.args) if context.args else ""
    if not text:
        await update.message.reply_text(t(uid, "bc_ask"))
        context.user_data["awaiting_broadcast"] = True
        return
    sent = await do_broadcast(context, uid, {"text": text})
    await update.message.reply_text(t(uid, "bc_sent", n=sent))


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not await gate(update, context):
        return
    # broadcast capture comes first
    if is_admin(uid) and context.user_data.get("awaiting_broadcast"):
        context.user_data["awaiting_broadcast"] = False
        bc = {"photo": update.message.photo[-1].file_id,
              "caption": update.message.caption or ""}
        context.user_data["bc"] = bc
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(t(uid, "send_all"), callback_data="adm:bc:send"),
             InlineKeyboardButton(t(uid, "close"), callback_data="adm:bc:cancel")],
        ])
        await update.message.reply_photo(bc["photo"], caption=(t(uid, "bc_preview") + "\n\n" + bc["caption"])[:1024],
                                         reply_markup=kb)
        return
    photo = update.message.photo[-1]
    context.user_data["photo_file_id"] = photo.file_id
    lang = get_lang(uid)
    rows = []
    for i in range(0, len(STYLE_ORDER), 2):
        row = []
        for key in STYLE_ORDER[i:i + 2]:
            row.append(InlineKeyboardButton(STYLES[key][0 if lang == "fa" else 1], callback_data=f"style:{key}"))
        rows.append(row)
    await update.message.reply_text(t(uid, "choose_style"), reply_markup=InlineKeyboardMarkup(rows))


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not await gate(update, context):
        return
    text = update.message.text.strip()
    if len(text) < 1:
        return
    lang = get_lang(uid)
    tx = TEXTS[lang]
    tx_other = TEXTS["en" if lang == "fa" else "fa"]

    # broadcast capture comes first
    if is_admin(uid) and context.user_data.get("awaiting_broadcast"):
        context.user_data["awaiting_broadcast"] = False
        context.user_data["bc"] = {"text": text}
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(t(uid, "send_all"), callback_data="adm:bc:send"),
             InlineKeyboardButton(t(uid, "close"), callback_data="adm:bc:cancel")],
        ])
        await update.message.reply_text(t(uid, "bc_preview") + "\n\n" + text, reply_markup=kb)
        return

    # keyboard buttons (accept both languages' labels)
    if text in (tx["kb_chat"], tx_other["kb_chat"]):
        set_mode(uid, "chat")
        await update.message.reply_text(t(uid, "mode_chat"))
        return
    if text in (tx["kb_image"], tx_other["kb_image"]):
        set_mode(uid, "image")
        await update.message.reply_text(t(uid, "mode_image"))
        return
    if text in (tx["kb_photo"], tx_other["kb_photo"]):
        set_mode(uid, "photo")
        await update.message.reply_text(t(uid, "mode_photo"))
        return
    if text in (tx["kb_music"], tx_other["kb_music"]):
        set_mode(uid, "music")
        await update.message.reply_text(t(uid, "mode_music"))
        return
    if text in (tx["kb_video"], tx_other["kb_video"]):
        set_mode(uid, "video")
        await update.message.reply_text(t(uid, "mode_video"))
        return
    if text in (tx["kb_persona"], tx_other["kb_persona"]):
        await update.message.reply_text(t(uid, "persona_title"), reply_markup=persona_kb(uid))
        return
    if text in (tx["kb_profile"], tx_other["kb_profile"]):
        await cmd_profile(update, context)
        return
    if text in (tx["kb_premium"], tx_other["kb_premium"]):
        await cmd_premium(update, context)
        return
    if text in (tx["kb_lang"], tx_other["kb_lang"]):
        await cmd_lang(update, context)
        return
    if text in (tx["kb_admin"], tx_other["kb_admin"]):
        await cmd_admin(update, context)
        return

    # "آهنگ ..." / "موزیک ..." works in any mode — the user asked for a song
    query = parse_music_request(text)
    if query is not None:
        await do_music_search(update, context, uid, query)
        return

    # owner-only: "ادمین کن @user" / "ادمین کن 123456" / forward + "ادمین کن"
    if wants_promote(text):
        await do_promote(update, context, uid)
        return

    # "دانلود <لینک>" — video download via the angel627 bridge
    if wants_download(text):
        url = extract_dl_url(text, update.message.reply_to_message)
        if url is not None:
            if not _dl_host_ok(url):
                await update.message.reply_text(t(uid, "dl_only_yt_ig"))
                return
            await do_download(update, context, uid, url)
            return
        if update.message.reply_to_message is not None:
            await update.message.reply_text(t(uid, "dl_no_link"))
            return

    # reply to a voice/audio message + "تبدیل به متن کن": transcribe THAT audio
    replied_media = pick_audio_media(update.message.reply_to_message) if update.message.reply_to_message else None
    if replied_media and wants_transcribe(text):
        await transcribe_audio_message(update, context, uid, replied_media)
        return

    mode = get_mode(uid)
    if mode == "photo":
        await update.message.reply_text(t(uid, "photo_hint"))
        return
    if mode == "music":
        await do_music_search(update, context, uid, text)
        return
    if mode == "image":
        await do_text_to_image(update, context, uid, text)
        return
    if mode == "video":
        await do_video(update, context, uid, text)
        return
    # chat mode (default)
    await do_chat(update, context, uid, text)


def group_should_reply(text, entities, bot_username, replied_to_bot):
    """Decide whether to answer a group message. Returns the text to send
    to the AI, or None to stay silent. Triggers: reply to the bot, an
    @mention of the bot, or the bot's name («انجل») written in the message."""
    if replied_to_bot:
        return text
    for e in (entities or []):
        if e.type == MessageEntity.MENTION:
            if text[e.offset:e.offset + e.length].lower() == f"@{bot_username.lower()}":
                cleaned = text.replace(f"@{bot_username}", "").strip()
                return cleaned if cleaned else text
    if "انجل" in text:
        return text
    return None


def replied_photo_id(message):
    """file_id of the photo in the message being replied to, or None."""
    if message.reply_to_message and message.reply_to_message.photo:
        return message.reply_to_message.photo[-1].file_id
    return None


async def on_group_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """In groups the bot answers when mentioned, replied to, or addressed
    by name. NOTE: this only works if the bot actually receives the
    message — BotFather group privacy must be OFF, otherwise Telegram
    only delivers mentions/replies/commands to the bot."""
    msg = update.message
    uid = update.effective_user.id
    ensure_user(uid)
    text = (msg.text or "").strip()
    if not text:
        return
    bot_username = context.bot.username or ""
    replied = bool(msg.reply_to_message and msg.reply_to_message.from_user
                   and msg.reply_to_message.from_user.id == context.bot.id)
    cleaned = group_should_reply(text, msg.entities, bot_username, replied)
    if cleaned is None:
        return
    if not cleaned.strip():
        await msg.reply_text(t(uid, "group_intro"))
        return
    db().execute("INSERT INTO group_stats (chat_id, title, messages) VALUES (?, ?, 1) "
                 "ON CONFLICT(chat_id) DO UPDATE SET messages = messages + 1, title=excluded.title",
                 (msg.chat_id, msg.chat.title or ""))
    db().commit()
    # owner-only: reply to someone + "انجل ادمین کن" -> they become admin
    if wants_promote(cleaned):
        await do_promote(update, context, uid)
        return
    # "انجل این دانلود کن" (reply to a link) / "انجل دانلود <لینک>"
    if wants_download(cleaned):
        url = extract_dl_url(cleaned, msg.reply_to_message)
        if url is not None:
            if not _dl_host_ok(url):
                await msg.reply_text(t(uid, "dl_only_yt_ig"))
                return
            await do_download(update, context, uid, url)
            return
        if msg.reply_to_message is not None:
            await msg.reply_text(t(uid, "dl_no_link"))
            return
    # a file is attached (or replied to) + "انجل این فایل بررسی کن ویروسی
    # نباشه": download it and check it with VirusTotal.
    doc = _group_doc_to_check(msg)
    if doc is not None and wants_virus_check(cleaned):
        await do_virus_check(update, context, uid, msg, doc)
        return
    # reply to a photo: stylize THAT photo ("انجل این عکس تبدیل به انیمه کن")
    replied_photo = replied_photo_id(msg)
    if replied_photo:
        context.user_data["photo_file_id"] = replied_photo
        style = detect_style(cleaned)
        if style:
            spent = try_spend_photo(uid)
            if not spent:
                await msg.reply_text(t(uid, "limit", limit=photo_limit()))
                return
            await do_stylize(context, uid, msg, replied_photo, style)
            return
        await msg.reply_text(t(uid, "choose_style"), reply_markup=style_kb(uid))
        return
    # reply to a voice/audio message + "انجل تبدیل به متن کن": transcribe THAT audio
    replied_media = pick_audio_media(msg.reply_to_message) if msg.reply_to_message else None
    if replied_media and wants_transcribe(cleaned):
        await transcribe_audio_message(update, context, uid, replied_media)
        return
    # "انجل آهنگ ..." in a group: search the song, like in DMs
    query = parse_music_request(cleaned)
    if query is not None:
        await do_music_search(update, context, uid, query)
        return
    # "انجل ویدئو ..." in a group: make a video, like in DMs
    video_prompt = parse_video_request(cleaned)
    if video_prompt is not None:
        if not video_prompt:
            await msg.reply_text(t(uid, "video_hint"))
            return
        await do_video(update, context, uid, video_prompt)
        return
    # "انجل گیف اسم ..." in a group: make an animated name GIF
    gif_name = parse_gif_request(cleaned)
    if gif_name is not None:
        if not gif_name:
            await msg.reply_text(t(uid, "gif_hint"))
            return
        await do_gif(update, context, uid, gif_name)
        return
    await do_chat(update, context, uid, cleaned)


# ---------------- virus / file check (VirusTotal) ----------------
# A group member sends a file (APK etc.) and asks «انجل این فایل بررسی
# کن ویروسی نباشه». The bot downloads it, hashes it (SHA256) and asks
# VirusTotal. Needs VIRUSTOTAL_API_KEY in env (free key at
# virustotal.com -> profile -> API key; 500 lookups/day). Without a key
# the bot reports the hash + a VirusTotal link for a manual check.
# Files over 20 MB cannot be downloaded via the standard Bot API, so for
# those the bot fetches the file through the local Bot API server on
# Oracle angel627 (LOCAL_BOT_API, cap 2000 MB) — see do_virus_check.
VIRUSTOTAL_API_KEY = _os.environ.get("VIRUSTOTAL_API_KEY", "").strip()
LOCAL_BOT_API = _os.environ.get("LOCAL_BOT_API", "").strip().rstrip("/")
_VT_HASH_URL = "https://www.virustotal.com/api/v3/files/{}"
_VT_UPLOAD_URL = "https://www.virustotal.com/api/v3/files"
_VT_ANALYSIS_URL = "https://www.virustotal.com/api/v3/analyses/{}"
_VT_MAX_UPLOAD = 32 * 1024 * 1024  # free-tier upload cap
_VT_MAX_DOWNLOAD = 20 * 1024 * 1024  # standard Bot API getFile cap
_VT_MAX_LOCAL_DOWNLOAD = 2000 * 1024 * 1024  # local Bot API cap
_VIRUS_WORDS = ("ویروس", "ویروسی", "بررسی", "اسکن", "چک کن", "امن", "مخرب",
                "بدافزار", "تروجان", "آلوده", "virus", "scan", "malware",
                "check", "ویروسه", "خطرناک")


def wants_virus_check(text: str) -> bool:
    t = (text or "").lower()
    return any(w in t for w in _VIRUS_WORDS)


def _vt_verdict(stats: dict) -> str:
    mal = int(stats.get("malicious", 0))
    susp = int(stats.get("suspicious", 0))
    harmless = int(stats.get("harmless", 0))
    undet = int(stats.get("undetected", 0))
    total = mal + susp + harmless + undet
    if mal > 0:
        return ("🔴 خطرناک", f"{mal} موتور از {total} موتور این فایل را مخرب تشخیص دادند"
                + (f" ({susp} مشکوک)" if susp else ""))
    if susp > 0:
        return ("🟡 مشکوک", f"{susp} موتور از {total} موتور این فایل را مشکوک تشخیص دادند")
    if total > 0:
        return ("🟢 تمیز", f"هیچ موتوری از {total} موتور این فایل را مخرب تشخیص نداد")
    return ("⚪ نامشخص", "نتیجه‌ای ثبت نشده است")


async def _vt_lookup(client, sha256: str):
    """Hash lookup. Returns (stats, None) or (None, 'not_found')."""
    r = await client.get(_VT_HASH_URL.format(sha256),
                         headers={"x-apikey": VIRUSTOTAL_API_KEY})
    if r.status_code == 401:
        raise RuntimeError("VirusTotal API key invalid (401)")
    if r.status_code == 403:
        raise RuntimeError("VirusTotal API key forbidden (403)")
    if r.status_code == 404:
        return None, "not_found"
    r.raise_for_status()
    attrs = r.json().get("data", {}).get("attributes", {})
    return attrs.get("last_analysis_stats") or {}, None


async def _vt_upload_and_poll(client, data: bytes, file_name: str):
    """Upload a new file and poll until the analysis completes."""
    files = {"file": (file_name, data)}
    r = await client.post(_VT_UPLOAD_URL, files=files,
                          headers={"x-apikey": VIRUSTOTAL_API_KEY})
    r.raise_for_status()
    analysis_id = r.json()["data"]["id"]
    for _ in range(30):  # up to ~60 s
        await asyncio.sleep(2)
        r = await client.get(_VT_ANALYSIS_URL.format(analysis_id),
                             headers={"x-apikey": VIRUSTOTAL_API_KEY})
        r.raise_for_status()
        attrs = r.json().get("data", {}).get("attributes", {})
        if attrs.get("status") == "completed":
            return attrs.get("stats") or {}
    return {}


async def _local_get_file_path(file_id: str):
    """getFile through the local Bot API (no 20 MB cap on the metadata).
    The local server returns an ABSOLUTE disk path like
    /var/lib/telegram-bot-api/<token>/documents/file_0 — the download URL
    needs the part after the <token>/ directory, so return that."""
    url = f"{LOCAL_BOT_API}/bot{BOT_TOKEN}/getFile"
    async with httpx.AsyncClient(trust_env=False, timeout=60) as client:
        r = await client.post(url, json={"file_id": file_id})
        r.raise_for_status()
        d = r.json()
    if not d.get("ok"):
        return None
    path = (d.get("result") or {}).get("file_path") or ""
    marker = "/" + BOT_TOKEN + "/"
    if marker in path:
        path = path.split(marker, 1)[1]
    return path or None


async def do_virus_check(update, context, uid, msg, document):
    """Download a Telegram document, hash it, check VirusTotal, reply."""
    file_name = document.file_name or "file"
    file_size = document.file_size or 0
    size_mb = file_size / (1024 * 1024)
    dbg(f"virus check start file={file_name} size={file_size} "
        f"vt_key={'yes' if VIRUSTOTAL_API_KEY else 'NO'} "
        f"local_api={'yes' if LOCAL_BOT_API else 'NO'}")
    status = await msg.reply_text(
        f"🔍 دارم «{file_name}» ({size_mb:.1f} مگابایت) را بررسی می‌کنم…")
    try:
        if file_size > _VT_MAX_LOCAL_DOWNLOAD:
            await status.edit_text(
                f"⚠️ فایل «{file_name}» ({size_mb:.1f} مگابایت) خیلی بزرگ است و "
                f"نمی‌توانم دانلودش کنم.")
            return
        if file_size <= _VT_MAX_DOWNLOAD:
            tg_file = await context.bot.get_file(document.file_id)
            data = bytes(await tg_file.download_as_bytearray())
        else:
            # Over the standard Bot API's 20 MB cap: even getFile refuses
            # the file ("File is too big"), so fetch both the file_path
            # and the content through the local Bot API server (cap 2000 MB).
            if not LOCAL_BOT_API or not BOT_TOKEN:
                await status.edit_text(
                    f"⚠️ فایل «{file_name}» ({size_mb:.1f} مگابایت) بزرگ‌تر از حد دانلود ربات "
                    f"(۲۰ مگابایت) است و نمی‌توانم مستقیم اسکنش کنم.")
                return
            await status.edit_text(
                f"📥 فایل «{file_name}» ({size_mb:.1f} مگابایت) بزرگ است؛ "
                f"دارم با سرور محلی دانلودش می‌کنم…")
            file_path = await _local_get_file_path(document.file_id)
            if not file_path:
                raise RuntimeError("could not get file path from local API")
            dbg(f"virus check local file_path ok file={file_name}")
            url = f"{LOCAL_BOT_API}/file/bot{BOT_TOKEN}/{file_path}"
            async with httpx.AsyncClient(trust_env=False, timeout=300) as client:
                r = await client.get(url)
                r.raise_for_status()
                data = r.content
            dbg(f"virus check local download ok file={file_name} bytes={len(data)}")
        sha256 = hashlib.sha256(data).hexdigest()
        if not VIRUSTOTAL_API_KEY:
            await status.edit_text(
                f"📄 فایل «{file_name}» ({size_mb:.1f} مگابایت)\n"
                f"SHA256: `{sha256}`\n\n"
                f"⚠️ کلید اسکن در ربات تنظیم نشده، پس نمی‌توانم خودم اسکن کنم.",
                parse_mode="Markdown")
            return
        async with httpx.AsyncClient(trust_env=False, timeout=60) as client:
            stats, err = await _vt_lookup(client, sha256)
            if err == "not_found":
                if len(data) > _VT_MAX_UPLOAD:
                    await status.edit_text(
                        f"📄 فایل «{file_name}» قبلاً دیده نشده و "
                        f"برای آپلود ({size_mb:.1f} مگابایت) بزرگ است.")
                    return
                await status.edit_text(
                    f"📄 فایل «{file_name}» قبلاً دیده نشده؛ "
                    f"دارم آپلود و اسکنش می‌کنم…")
                stats = await _vt_upload_and_poll(client, data, file_name)
            label, detail = _vt_verdict(stats or {})
            await status.edit_text(
                f"{label} — «{file_name}» ({size_mb:.1f} مگابایت)\n{detail}")
    except Exception as e:
        # Never log the bot token: httpx errors embed the request URL.
        safe = str(e).replace(BOT_TOKEN, "<token>") if BOT_TOKEN else str(e)
        dbg(f"virus check failed file={file_name} size={file_size} err={safe!r}")
        await status.edit_text(
            f"⚠️ بررسی «{file_name}» ناموفق بود. دوباره تلاش کن.")


def _group_doc_to_check(msg):
    """Document to virus-check from a group message: the attached document,
    or the document in the message being replied to. Returns it or None."""
    if msg.document:
        return msg.document
    if msg.reply_to_message and msg.reply_to_message.document:
        return msg.reply_to_message.document
    return None


async def on_group_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A document in a group with no caption (or a caption that did not
    trigger the text handler): check it only if it replies to the bot."""
    msg = update.message
    if not msg or not msg.document:
        return
    if msg.caption:
        return  # captioned documents are handled by on_group_text
    replied = bool(msg.reply_to_message and msg.reply_to_message.from_user
                   and msg.reply_to_message.from_user.id == context.bot.id)
    if not replied:
        return
    uid = update.effective_user.id
    ensure_user(uid)
    await do_virus_check(update, context, uid, msg, msg.document)


async def on_private_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A document in a DM: check it with VirusTotal (no trigger word
    needed — sending a file to the bot is the request)."""
    msg = update.message
    if not msg or not msg.document:
        return
    uid = update.effective_user.id
    ensure_user(uid)
    await do_virus_check(update, context, uid, msg, msg.document)


# ---------------- music finder ----------------
# User: "آهنگ محسن یگانه بگو دوستم داری" -> the bot sends that song.
# Source: YouTube via yt-dlp (android player client works from datacenter
# IPs where the web client is bot-blocked). No legal free API serves full
# Persian songs — Deezer/iTunes only give 30s previews. Downloading from
# YouTube breaks YouTube's ToS and the songs are copyrighted; the same
# risk the downloader bot already carries with yt-dlp. Because titles
# collide ("بگو دوستم داری" is also a Hamid Askari song), the bot shows
# the top 3 matches and lets the user pick instead of auto-downloading.
MUSIC_DAILY_LIMIT = int(_os.environ.get("MUSIC_DAILY_LIMIT", "5"))
MUSIC_MAX_SECONDS = 900  # 15 min; longer videos (DJ mixes) are skipped
MUSIC_MAX_BYTES = 47 * 1024 * 1024  # cloud Bot API file cap is 50 MB
# YouTube bot-checks the Nodaroo panel IP ("Sign in to confirm you're not
# a bot", 2026-11-25) even for the android player client, so yt-dlp used
# to route through a CONNECT proxy on the sam server (177.202.71.55:18080).
# 2026-11-28 Mohammad had that proxy deleted (the sam server will not be
# renewed), so there is no working YouTube egress left: the same proxy was
# copied to the Oracle server (130.61.86.236:18080, still installed as a
# standby) but YouTube bot-checks Oracle's IP too. YT_PROXY is empty, so
# the YouTube fallback below is skipped and music is Radio Javan only.
# To bring YouTube back, point YT_PROXY at a proxy with a clean IP.
YT_PROXY = ""

_music_picks = {}  # uid -> {pick_key: {id, title, duration, uploader, source}}; key is a YouTube video id, 'rj<number>' for Radio Javan, or 'sc<number>' for SoundCloud


def music_limit():
    return int(get_setting("music_limit", MUSIC_DAILY_LIMIT))


def music_today_count(uid):
    row = db().execute("SELECT count FROM music_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def try_spend_music(uid):
    """Consume one music download. Returns 'admin'/'daily' or None."""
    if is_admin(uid):
        return "admin"
    if music_today_count(uid) < music_limit():
        d = date.today().isoformat()
        db().execute(
            "INSERT INTO music_daily (user_id, date, count) VALUES (?, ?, 1) "
            "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
            (uid, d),
        )
        db().commit()
        return "daily"
    return None


def fmt_duration(sec):
    sec = int(sec or 0)
    return f"{sec // 60}:{sec % 60:02d}"


# ---------------------------------------------------------------------------
# Video download via the angel627 bridge (v3.16.0) + owner-only admin promote
# ---------------------------------------------------------------------------
# YouTube bot-checks the Nodaroo IP, so the bot cannot download videos
# itself. The download engine is the dlapi service on angel627
# (http://130.61.86.236:18081), where YouTube (yt-dlp-ejs + Deno +
# cookies) and Instagram both work. The AI bot POSTs the link, streams
# the file back, and sends it to the chat. DL_API_TOKEN comes from the
# Nodaroo env (owner adds it by hand); without it downloads reply that
# they are not set up yet.
DL_API_URL = _os.environ.get("DL_API_URL", "http://130.61.86.236:18081").strip().rstrip("/")
DL_API_TOKEN = _os.environ.get("DL_API_TOKEN", "").strip()
DL_MAX_MB = 100
DL_DAILY_LIMIT = int(_os.environ.get("DL_DAILY_LIMIT", "5"))
DL_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be",
            "instagram.com", "www.instagram.com"}
_URL_RE = re.compile(r"https?://\S+")


def dl_today_count(uid):
    row = db().execute("SELECT count FROM dl_daily WHERE user_id=? AND date=?", (uid, date.today().isoformat())).fetchone()
    return row[0] if row else 0


def try_spend_dl(uid):
    """Consume one video download. Returns 'admin'/'daily' or None."""
    if is_admin(uid):
        return "admin"
    if dl_today_count(uid) < DL_DAILY_LIMIT:
        d = date.today().isoformat()
        db().execute(
            "INSERT INTO dl_daily (user_id, date, count) VALUES (?, ?, 1) "
            "ON CONFLICT(user_id, date) DO UPDATE SET count = count + 1",
            (uid, d),
        )
        db().commit()
        return "daily"
    return None


def _find_url(text):
    m = _URL_RE.search(text or "")
    if not m:
        return None
    return m.group(0).rstrip(".,)]}>\"'\u060c\u061b")


def _dl_host_ok(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in DL_HOSTS


def wants_download(text):
    low = (text or "").lower()
    return "\u062f\u0627\u0646\u0644\u0648\u062f" in low or "download" in low


def wants_promote(text):
    low = (text or "").lower()
    return ("\u0627\u062f\u0645\u06cc\u0646 \u06a9\u0646" in low
            or "\u0627\u062f\u0645\u06cc\u0646\u0634 \u06a9\u0646" in low
            or "admin \u06a9\u0646" in low or "make admin" in low)


def extract_dl_url(text, reply_msg=None):
    """A URL from the message text, else from the replied-to message
    (text or caption). Returns the URL or None."""
    url = _find_url(text)
    if url:
        return url
    if reply_msg is not None:
        return _find_url(reply_msg.text or reply_msg.caption or "")
    return None


async def _send_video_local(msg, path, caption):
    """Send a video through the local Bot API (bypasses the 50 MB cloud cap)."""
    url = f"{LOCAL_BOT_API}/bot{BOT_TOKEN}/sendVideo"
    with open(path, "rb") as f:
        files = {"video": (_os.path.basename(path), f, "video/mp4")}
        data = {"chat_id": str(msg.chat_id), "caption": (caption or "")[:1000],
                "supports_streaming": "true"}
        if msg.message_id:
            data["reply_to_message_id"] = str(msg.message_id)
        async with httpx.AsyncClient(trust_env=False, timeout=600) as client:
            r = await client.post(url, data=data, files=files)
            r.raise_for_status()


async def do_download(update, context, uid, url):
    msg = update.message
    if not DL_API_TOKEN:
        await msg.reply_text(t(uid, "dl_no_token"))
        return
    spent = try_spend_dl(uid)
    if spent is None:
        await msg.reply_text(t(uid, "dl_limit", limit=DL_DAILY_LIMIT))
        return
    status = await msg.reply_text(t(uid, "dl_downloading"))
    tmpdir = tempfile.mkdtemp(prefix="dl_", dir=_music_tmpdir())
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=300) as client:
            async with client.stream("POST", DL_API_URL + "/download",
                                     headers={"X-DL-Token": DL_API_TOKEN},
                                     json={"url": url}) as r:
                if r.status_code != 200:
                    await status.edit_text(t(uid, "dl_error"))
                    return
                title = urllib.parse.unquote(r.headers.get("X-DL-Title", "") or "")
                path = _os.path.join(tmpdir, "video.mp4")
                with open(path, "wb") as f:
                    async for chunk in r.aiter_bytes(1024 * 256):
                        f.write(chunk)
        size = _os.path.getsize(path)
        if size == 0 or size > DL_MAX_MB * 1024 * 1024:
            await status.edit_text(t(uid, "dl_too_big", limit=DL_MAX_MB))
            return
        try:
            if size > 50 * 1024 * 1024 and LOCAL_BOT_API:
                await _send_video_local(msg, path, title[:900])
            else:
                with open(path, "rb") as f:
                    await msg.reply_video(f, caption=title[:900], supports_streaming=True)
        except Exception as e:
            dbg(f"download send failed: {e}")
            await status.edit_text(t(uid, "dl_error"))
            return
        try:
            await status.delete()
        except Exception:
            pass
    except Exception as e:
        dbg(f"download failed: {e}")
        try:
            await status.edit_text(t(uid, "dl_error"))
        except Exception:
            pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def do_promote(update, context, uid):
    """Owner-only: make someone an admin (no limits afterwards).
    Target: the replied-to user, else @username / numeric ID in the text,
    else (DM) the forwarded message's author."""
    msg = update.message
    if not is_owner(uid):
        await msg.reply_text(t(uid, "dl_admin_only_owner"))
        return
    target = None
    rt = msg.reply_to_message
    if rt is not None and rt.from_user is not None and not rt.from_user.is_bot:
        target = rt.from_user
    if target is None and msg.forward_from is not None and not msg.forward_from.is_bot:
        target = msg.forward_from
    if target is None:
        m = re.search(r"@([A-Za-z0-9_]{5,})", msg.text or "")
        if m:
            try:
                target = await context.bot.get_chat("@" + m.group(1))
            except Exception:
                target = None
    if target is None:
        m = re.search(r"(?<![0-9])([0-9]{6,20})(?![0-9])", msg.text or "")
        if m:
            try:
                target = await context.bot.get_chat(int(m.group(1)))
            except Exception:
                target = None
    if target is None:
        await msg.reply_text(t(uid, "dl_admin_no_user"))
        return
    name = getattr(target, "first_name", "") or getattr(target, "username", "") or str(target.id)
    if is_admin(target.id):
        await msg.reply_text(t(uid, "dl_admin_already", name=name))
        return
    promote_admin(target.id, uid)
    await msg.reply_text(t(uid, "dl_admin_done", name=name))


MUSIC_PREFIXES = ("موزیک‌یاب", "آهنگ", "موزیک", "اهنگ", "music")


def parse_music_request(text):
    """'آهنگ X' / 'موزیک X' / 'انجل آهنگ X' -> 'X'; no prefix -> None;
    prefix with nothing after it -> ''. Longest prefix first."""
    s = (text or "").strip()
    low = s.lower()
    for drop in ("انجل", "@angel1ai_bot"):
        if low == drop or low.startswith(drop + " ") or low.startswith(drop + "\u200c"):
            s = s[len(drop):].strip(" \u200c")
            low = s.lower()
    for p in MUSIC_PREFIXES:
        if low == p:
            return ""
        if low.startswith(p):
            rest = s[len(p):]
            if rest and rest[0] in (" ", "\u200c", ":", "،"):
                return rest.strip(" \u200c:،")
    return None


VIDEO_WORDS = ("ویدئو", "ویدیو", "video", "کلیپ")


def parse_video_request(text):
    """'انجل ویدئو X' / 'ویدئو X' -> 'X'; no video word -> None;
    video word with nothing after it -> ''. The video word may sit
    anywhere in the sentence, not just at the start."""
    s = (text or "").strip()
    low = s.lower()
    if not any(w in low for w in VIDEO_WORDS):
        return None
    for drop in ("انجل", "@angel1ai_bot"):
        if drop in low:
            s = re.sub(drop, "", s, flags=re.IGNORECASE).strip(" \u200c")
            low = s.lower()
    for w in VIDEO_WORDS:
        if w in low:
            s = re.sub(w, "", s, flags=re.IGNORECASE).strip(" \u200c")
            low = s.lower()
    # drop a trailing "بساز / بفرست / درست کن" — an instruction, not the scene
    s = re.sub(r"\s*(بساز|بفرست|درست کن|ساخته بشه)\s*$", "", s).strip(" \u200c:،")
    return s


_music_deps_lock = threading.Lock()
_music_deps_ok = False


def _music_tmpdir():
    """Temp dir under the app folder. The panel's /tmp is a tiny tmpfs
    that fills up (pip died with ENOSPC writing there on 2026-11-24),
    while the container home has ~50 GB free."""
    d = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), ".tmp")
    _os.makedirs(d, exist_ok=True)
    return d


def _ensure_music_deps():
    """Import yt-dlp + imageio-ffmpeg + radiojavanapi, installing them first if needed.
    The panel's startup pip step silently skips new requirements (two
    restarts on 2026-11-24 left yt-dlp uninstalled), so the bot heals
    itself on first music use, into the same .local prefix the panel uses.
    Root cause found 2026-11-25: pip dies with ENOSPC — the panel's /tmp
    is a tiny tmpfs, while the container home has ~50 GB free. So the
    install runs with TMPDIR pointed at the app folder and --no-cache-dir,
    and mirrors are tried as a fallback. Full errors go to debug.log.
    Raises the original ImportError if every install fails."""
    global _music_deps_ok
    if _music_deps_ok:
        return
    with _music_deps_lock:
        if _music_deps_ok:
            return
        try:
            import yt_dlp  # noqa: F401
            import imageio_ffmpeg  # noqa: F401
            import radiojavanapi  # noqa: F401
            _music_deps_ok = True
            return
        except ImportError as e:
            # the `as` target is cleared after the except block, so keep it
            first_err = e
        import subprocess
        import sys
        appdir = _os.path.dirname(_os.path.abspath(__file__))
        tmpdir = _music_tmpdir()
        # diagnostics: where is the disk actually full?
        for _p in ("/", "/tmp", appdir):
            try:
                _u = shutil.disk_usage(_p)
                dbg(f"music deps: disk {_p}: free={_u.free // 1048576}MB total={_u.total // 1048576}MB")
            except Exception as e:
                dbg(f"music deps: disk {_p} check failed: {type(e).__name__}: {e}")
        # free the pip HTTP cache (it lives under ~/.cache and is just a cache)
        _cache = _os.path.join(_os.path.expanduser("~"), ".cache", "pip")
        if _os.path.isdir(_cache):
            try:
                shutil.rmtree(_cache, ignore_errors=True)
                dbg("music deps: removed pip cache")
            except Exception as e:
                dbg(f"music deps: pip cache cleanup failed: {e}")
        # diagnostics: is PyPI reachable at all, and does pip itself run?
        try:
            import httpx as _hx
            _r = _hx.get("https://pypi.org/simple/yt-dlp/", timeout=15, follow_redirects=True)
            dbg(f"music deps: pypi.org reachable HTTP {_r.status_code}")
        except Exception as e:
            dbg(f"music deps: pypi.org NOT reachable: {type(e).__name__}: {e}")
        try:
            _v = subprocess.run([sys.executable, "-m", "pip", "--version"],
                                capture_output=True, text=True, timeout=60)
            dbg(f"music deps: pip --version rc={_v.returncode}: {(_v.stdout or _v.stderr or '').strip()[:200]}")
        except Exception as e:
            dbg(f"music deps: pip --version failed: {type(e).__name__}: {e}")
        prefix = _os.path.join(appdir, ".local")
        env = dict(_os.environ, TMPDIR=tmpdir)
        indexes = [None, "https://mirrors.aliyun.com/pypi/simple/",
                   "https://pypi.tuna.tsinghua.edu.cn/simple/"]
        hosts = [None, "mirrors.aliyun.com", "pypi.tuna.tsinghua.edu.cn"]
        installed = False
        for index, host in zip(indexes, hosts):
            cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir",
                   "--disable-pip-version-check", "--prefix", prefix]
            if index:
                cmd += ["--index-url", index, "--trusted-host", host]
            cmd += ["yt-dlp==2026.11.23", "imageio-ffmpeg", "radiojavanapi"]
            dbg(f"music deps missing, running pip install (index={index or 'default'})")
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env)
            except Exception as e:
                dbg(f"music pip install failed to run: {type(e).__name__}: {e}")
                break
            if r.returncode == 0:
                installed = True
                break
            dbg(f"music pip install failed rc={r.returncode} index={index or 'default'}: "
                f"{(r.stderr or r.stdout or '')[:3000]}")
        if not installed:
            raise first_err
        # make the freshly installed prefix importable, then retry
        import glob
        import importlib
        for sp in glob.glob(_os.path.join(prefix, "lib", "python*", "site-packages")):
            if sp not in sys.path:
                sys.path.insert(0, sp)
        importlib.invalidate_caches()
        import yt_dlp  # noqa: F401  (raises if still missing)
        import imageio_ffmpeg  # noqa: F401
        import radiojavanapi  # noqa: F401
        _music_deps_ok = True


# Radio Javan is tried FIRST for music (2026-11-28, at Mohammad's
# request): its own API gives direct mp3-256 links, no YouTube bot-check,
# no proxy needed. SoundCloud is SECOND (added 2026-11-28, at his
# request): yt-dlp's scsearch finds it, no subscription, no DRM — but
# its catalog is user uploads (remixes, unofficial) and downloads are
# slow (~110 KB/s), so it only runs when Radio Javan finds nothing.
# YouTube (via the sam proxy) would be third, but YT_PROXY is empty
# since the sam proxy was deleted, so YouTube is effectively off.
# The RJ API is reached through the radiojavanapi package (Mohammad
# approved using it 2026-11-28); the bot self-installs it on first
# music use, like yt-dlp.
_RJ_FILLERS = {"بگو", "بفرست", "بده", "بذار", "بزن", "پخش", "کن", "برام", "واسم", "لطفا", "لطفاً"}


def _rj_call(fn, timeout=20):
    """Run a radiojavanapi call with a hard timeout. The library issues
    requests with no timeout, so a stalled connection hangs the handler
    forever (seen 2026-11-28: a nonsense query never got any answer).
    A timed-out call raises TimeoutError; the executor is shut down
    without waiting, so the stuck thread can't block the bot."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FuturesTimeout
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        fut = ex.submit(fn)
        try:
            return fut.result(timeout=timeout)
        except _FuturesTimeout:
            raise TimeoutError("radiojavanapi call timed out")
    finally:
        ex.shutdown(wait=False)


def _rj_clean_query(query):
    """Drop request verbs ('بگو', 'بفرست' ...) that Radio Javan's search
    treats as required tokens: 'محسن یگانه بگو دوستم داری' finds nothing,
    'محسن یگانه دوستم داری' finds the song (verified 2026-11-28)."""
    toks = [t for t in (query or "").split() if t not in _RJ_FILLERS]
    return " ".join(toks)


def _rj_search(query, limit=3):
    """Blocking Radio Javan search. Returns [{id, rj_id, title, duration,
    uploader, source}] with id 'rj<number>' for the pick-list keys, or []
    when nothing matches. Tries the raw query, then the cleaned one."""
    _ensure_music_deps()
    from radiojavanapi import Client
    client = Client()
    variants = []
    for q in (query, _rj_clean_query(query)):
        if q and q not in variants:
            variants.append(q)
    for q in variants:
        res = None
        for attempt in range(2):
            try:
                res = _rj_call(lambda q=q: client.search(q))
                break
            except Exception as e:
                dbg(f"music RJ search variant FAILED {type(e).__name__}: {e} (attempt {attempt + 1}/2)")
                if attempt < 1:
                    time.sleep(1)
        if res is None:
            continue
        out = []
        for s in (res.songs or [])[:limit]:
            try:
                full = _rj_call(lambda s=s: client.get_song_by_id(s.id))
            except Exception:
                continue
            dur = int(float(full.duration or 0))
            if dur and dur > MUSIC_MAX_SECONDS:
                continue
            out.append({"id": f"rj{full.id}", "rj_id": int(full.id),
                        "title": f"{full.artist} - {full.name}",
                        "duration": dur, "uploader": full.artist or "",
                        "source": "rj"})
        if out:
            return out
    return []


def _rj_download_mp3(rj_id):
    """Blocking: download a Radio Javan song's direct mp3-256 link
    (falls back to the aac-256 link, converted to mp3 128k).
    Returns (tmpdir, mp3_path, title, duration, performer).
    Caller deletes tmpdir; on failure tmpdir is removed here."""
    _ensure_music_deps()
    from radiojavanapi import Client
    import imageio_ffmpeg
    tmpdir = tempfile.mkdtemp(prefix="music_", dir=_music_tmpdir())
    try:
        full = _rj_call(lambda: Client().get_song_by_id(int(rj_id)))
        url = str(full.link) if full.link else ""
        ext = ".mp3"
        if not url:
            url = str(full.hq_link) if full.hq_link else ""
            ext = ".m4a"
        if not url:
            raise RuntimeError("no downloadable link from Radio Javan")
        title = f"{full.artist} - {full.name}"
        duration = int(float(full.duration or 0))
        raw = _os.path.join(tmpdir, f"rj{rj_id}{ext}")
        import httpx
        with httpx.Client(trust_env=False, follow_redirects=True, timeout=180) as hx:
            with hx.stream("GET", url) as r:
                r.raise_for_status()
                size = 0
                with open(raw, "wb") as f:
                    for chunk in r.iter_bytes(65536):
                        size += len(chunk)
                        if size > MUSIC_MAX_BYTES:
                            raise RuntimeError("too big for the Bot API")
                        f.write(chunk)
        if ext == ".mp3":
            return tmpdir, raw, title, duration, full.artist or ""
        dst = _os.path.join(tmpdir, f"rj{rj_id}.mp3")
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run([ffmpeg, "-y", "-i", raw, "-vn", "-codec:a", "libmp3lame",
                        "-b:a", "128k", dst], check=True, capture_output=True, timeout=300)
        return tmpdir, dst, title, duration, full.artist or ""
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise


def _yt_search(query, limit=3):
    """Blocking yt-dlp search. Returns [{id, title, duration, uploader}]."""
    _ensure_music_deps()
    from yt_dlp import YoutubeDL
    opts = {
        "format": "18",
        "proxy": YT_PROXY or None,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extractor_args": {"youtube": {"player_client": ["android"]}},
        # Prefer the system CA bundle over certifi's: certifi's bundle
        # lacks some egress MITM CAs, which breaks verification on hosts
        # behind such a proxy; system certs work everywhere else too.
        "compat_opts": {"no-certifi"},
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    out = []
    for e in (info or {}).get("entries") or []:
        if not e or not e.get("id"):
            continue
        dur = int(e.get("duration") or 0)
        if dur and dur > MUSIC_MAX_SECONDS:
            continue
        out.append({"id": e["id"], "title": (e.get("title") or "").strip(),
                    "duration": dur, "uploader": e.get("uploader") or "",
                    "source": "yt"})
    return out


def _yt_download_mp3(video_id):
    """Blocking: download format 18, convert to mp3 128k.
    Returns (tmpdir, mp3_path, title, duration, performer).
    Caller deletes tmpdir; on failure tmpdir is removed here."""
    _ensure_music_deps()
    from yt_dlp import YoutubeDL
    import imageio_ffmpeg
    tmpdir = tempfile.mkdtemp(prefix="music_", dir=_music_tmpdir())
    try:
        outtmpl = _os.path.join(tmpdir, video_id + ".%(ext)s")
        opts = {"format": "18", "proxy": YT_PROXY or None, "noplaylist": True, "quiet": True,
                "no_warnings": True, "outtmpl": outtmpl,
                "extractor_args": {"youtube": {"player_client": ["android"]}},
                "compat_opts": {"no-certifi"}}  # system CA bundle, see _yt_search
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
        src = None
        for name in _os.listdir(tmpdir):
            if name.startswith(video_id + "."):
                src = _os.path.join(tmpdir, name)
                break
        if not src:
            raise RuntimeError("download produced no file")
        dst = _os.path.join(tmpdir, video_id + ".mp3")
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run([ffmpeg, "-y", "-i", src, "-vn", "-codec:a", "libmp3lame",
                        "-b:a", "128k", dst], check=True, capture_output=True, timeout=300)
        info = info or {}
        return tmpdir, dst, info.get("title") or video_id, int(info.get("duration") or 0), info.get("uploader") or ""
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise


def _sc_search(query, limit=3):
    """Blocking SoundCloud search via yt-dlp (scsearch, flat extraction).
    Returns [{id, sc_id, sc_url, title, duration, uploader, source}]
    with id 'sc<number>' (the SoundCloud track id) for the pick-list
    keys, or [] when nothing matches. Tries the raw query, then the
    cleaned one (same filler-strip as Radio Javan)."""
    _ensure_music_deps()
    from yt_dlp import YoutubeDL
    opts = {"noplaylist": True, "quiet": True, "no_warnings": True,
            "skip_download": True, "extract_flat": True,
            "compat_opts": {"no-certifi"}}  # system CA bundle, see _yt_search
    variants = []
    for q in (query, _rj_clean_query(query)):
        if q and q not in variants:
            variants.append(q)
    for q in variants:
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"scsearch{limit}:{q}", download=False)
        except Exception as e:
            dbg(f"music SC search FAILED {type(e).__name__}: {e}")
            continue
        out = []
        for e in (info or {}).get("entries") or []:
            if not e or not e.get("id"):
                continue
            dur = int(float(e.get("duration") or 0))
            if dur and dur > MUSIC_MAX_SECONDS:
                continue
            out.append({"id": f"sc{e['id']}", "sc_id": str(e["id"]),
                        "sc_url": e.get("webpage_url") or e.get("url") or "",
                        "title": (e.get("title") or "").strip(),
                        "duration": dur, "uploader": e.get("uploader") or "",
                        "source": "sc"})
        if out:
            return out
    return []


def _sc_download_mp3(sc_id, sc_url=None):
    """Blocking: download a SoundCloud track's best audio via yt-dlp
    (by its permalink URL — the soundcloud.com/tracks/<id> form 404s),
    convert to mp3 128k. Returns (tmpdir, mp3_path, title, duration,
    performer). Caller deletes tmpdir; on failure tmpdir is removed
    here. SoundCloud is slow (~110 KB/s), so a 5 MB song takes ~45 s."""
    _ensure_music_deps()
    from yt_dlp import YoutubeDL
    import imageio_ffmpeg
    tmpdir = tempfile.mkdtemp(prefix="music_", dir=_music_tmpdir())
    try:
        url = sc_url or ""
        if not url:
            raise RuntimeError("no SoundCloud URL for this track")
        outtmpl = _os.path.join(tmpdir, "sc" + sc_id + ".%(ext)s")
        opts = {"format": "bestaudio/best", "noplaylist": True, "quiet": True,
                "no_warnings": True, "outtmpl": outtmpl,
                "compat_opts": {"no-certifi"}}  # system CA bundle, see _yt_search
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        src = None
        for name in _os.listdir(tmpdir):
            if name.startswith("sc" + sc_id + "."):
                src = _os.path.join(tmpdir, name)
                break
        if not src:
            raise RuntimeError("download produced no file")
        dst = _os.path.join(tmpdir, "sc" + sc_id + ".mp3")
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run([ffmpeg, "-y", "-i", src, "-vn", "-codec:a", "libmp3lame",
                        "-b:a", "128k", dst], check=True, capture_output=True, timeout=300)
        info = info or {}
        return tmpdir, dst, info.get("title") or sc_id, int(info.get("duration") or 0), info.get("uploader") or ""
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise


async def do_music_search(update, context, uid, query):
    if not query:
        await update.message.reply_text(t(uid, "music_hint"))
        return
    status = await update.message.reply_text(t(uid, "music_searching", q=query))
    results = []
    try:
        results = await asyncio.to_thread(_rj_search, query)
    except Exception as e:
        dbg(f"music RJ search FAILED {type(e).__name__}: {e}")
    if not results:
        try:
            results = await asyncio.to_thread(_sc_search, query)
        except Exception as e:
            dbg(f"music SC search FAILED {type(e).__name__}: {e}")
    if not results and YT_PROXY:
        try:
            results = await asyncio.to_thread(_yt_search, query)
        except Exception as e:
            dbg(f"music search FAILED {type(e).__name__}: {e}")
            await status.edit_text(t(uid, "music_error"))
            return
    if not results:
        await status.edit_text(t(uid, "music_no_results", q=query))
        return
    _music_picks[uid] = {r["id"]: r for r in results}
    rows = [[InlineKeyboardButton(f"🎵 {r['title'][:40]} ({fmt_duration(r['duration'])})",
                                  callback_data=f"music:{r['id']}")] for r in results]
    rows.append([InlineKeyboardButton("✖️", callback_data="music:close")])
    await status.edit_text(t(uid, "music_pick"), reply_markup=InlineKeyboardMarkup(rows))


async def pollinations_balance(client: httpx.AsyncClient):
    """Pollen balance of the Pollinations key, or None when it cannot be
    read (unknown shape, network error). Never blocks video on a guess:
    the caller only refuses when a balance is read AND is too low."""
    if not POLLINATIONS_API_KEY:
        return None
    try:
        r = await client.get(POLLINATIONS_BALANCE,
                             headers={"Authorization": f"Bearer {POLLINATIONS_API_KEY}"},
                             timeout=30)
        dbg(f"pollinations balance HTTP {r.status_code} body={r.text[:200]}")
        if r.status_code != 200:
            return None
        data = r.json()
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            data = data["data"]
        if isinstance(data, dict):
            for key in ("balance", "pollen", "available", "amount", "total"):
                v = data.get(key)
                if isinstance(v, (int, float)):
                    return float(v)
        if isinstance(data, (int, float)):
            return float(data)
    except Exception as e:
        dbg(f"pollinations balance check failed: {type(e).__name__}: {e}")
    return None


async def _safe_delete(msg):
    """Delete a status message; ignore it if it is already gone."""
    try:
        await msg.delete()
    except Exception:
        pass


def _ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def _ken_burns_mp4(img_bytes: bytes, duration=5) -> bytes:
    """Slow zoom-in on a still image -> vertical mp4 (ffmpeg zoompan)."""
    tmpdir = tempfile.mkdtemp(prefix="kb_", dir=_music_tmpdir())
    try:
        src = _os.path.join(tmpdir, "in.jpg")
        dst = _os.path.join(tmpdir, "out.mp4")
        with open(src, "wb") as f:
            f.write(img_bytes)
        frames = duration * 25
        subprocess.run(
            [_ffmpeg_exe(), "-y", "-v", "error", "-loop", "1", "-framerate", "25",
             "-i", src, "-vf",
             f"zoompan=z='min(zoom+0.0015,1.18)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=720x1280:fps=25",
             "-t", str(duration), "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", dst],
            check=True, capture_output=True, timeout=120)
        with open(dst, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def animated_image_video(prompt: str) -> bytes:
    """Free video fallback: generate a still image (Gemini Nano Banana
    first, then Cloudflare, then imagefree, then Pollinations), then Ken Burns it into
    a 5 s vertical mp4. No Pollen is spent."""
    rich_prompt = await expand_image_prompt(prompt)
    raw = None
    async with httpx.AsyncClient(trust_env=False) as client:
        if GEMINI_API_KEY:
            try:
                raw = await gemini_generate_image(rich_prompt, client, aspect="9:16")
                dbg(f"video fallback gemini returned {len(raw)} bytes")
            except Exception as e:
                dbg(f"video fallback gemini failed ({type(e).__name__}: {e}); trying cloudflare")
        if raw is None:
            if CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID:
                try:
                    raw = await cloudflare_generate(rich_prompt, client)
                except Exception as e:
                    dbg(f"video fallback cloudflare failed ({type(e).__name__}: {e}); trying imagefree")
                    try:
                        raw = await imagefree_generate(rich_prompt, client, aspect="9:16")
                        dbg(f"video fallback imagefree returned {len(raw)} bytes")
                    except Exception as e2:
                        dbg(f"video fallback imagefree failed ({type(e2).__name__}: {e2}); trying pollinations")
                        raw = await pollinations_retry(rich_prompt, None, client)
            else:
                try:
                    raw = await imagefree_generate(rich_prompt, client, aspect="9:16")
                    dbg(f"video fallback imagefree returned {len(raw)} bytes")
                except Exception as e:
                    dbg(f"video fallback imagefree failed ({type(e).__name__}: {e}); trying pollinations")
                    raw = await pollinations_retry(rich_prompt, None, client)
    img = crop_watermark(raw)
    return await asyncio.to_thread(_ken_burns_mp4, img)


async def gemini_generate_image(prompt: str, client: httpx.AsyncClient, aspect="1:1") -> bytes:
    """Nano Banana image via the Gemini API (generateContent). Returns raw
    image bytes. Raises RuntimeError on any failure (no key, billing not
    enabled, model 404, no image in the response). Callers must fall back."""
    if not GEMINI_API_KEY:
        raise RuntimeError("no gemini key")
    last_err = "unknown"
    for model in (GEMINI_IMAGE_MODEL, GEMINI_IMAGE_MODEL_FALLBACK):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"],
                                     "imageConfig": {"aspectRatio": aspect, "imageSize": "1K"}}}
        try:
            r = await client.post(url, json=body,
                                  headers={"x-goog-api-key": GEMINI_API_KEY,
                                           "Content-Type": "application/json"},
                                  timeout=180)
        except Exception as e:
            raise RuntimeError(f"gemini request failed: {e}")
        dbg(f"gemini image [{model}] HTTP {r.status_code} bytes={len(r.content)}")
        if r.status_code == 404 and model == GEMINI_IMAGE_MODEL:
            last_err = "404 model"
            continue
        if r.status_code != 200:
            dbg(f"gemini image error body: {r.text[:300]}")
            raise RuntimeError(f"gemini HTTP {r.status_code}: {r.text[:200]}")
        try:
            data = r.json()
        except Exception:
            raise RuntimeError("gemini bad json")
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                inline = part.get("inlineData") or {}
                if inline.get("data"):
                    return base64.b64decode(inline["data"])
        raise RuntimeError("gemini returned no image")
    raise RuntimeError(f"gemini failed: {last_err}")


async def pollinations_video(prompt: str, client: httpx.AsyncClient) -> bytes:
    """Text-to-video via Pollinations gen endpoint. Returns MP4 bytes.
    Raises RuntimeError("busy") on 429 (rate limit), "no_balance" on a
    plain 402 (paid Pollen ran out), "quest_only" when the key may only
    spend Quest balance (all video models are paid_only), and
    RuntimeError("no_key") on 401/403 (key rejected for this model)."""
    url = POLLINATIONS_VIDEO + "/" + urllib.parse.quote(prompt)
    params = {
        "model": VIDEO_MODEL,
        "duration": VIDEO_DURATION,
        "aspectRatio": "9:16",
        "resolution": "720p",
        "quality": "medium",
        "audio": "false",
        "seed": str(random.randint(1, 999999)),
    }
    headers = {}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"
    r = await client.get(url, params=params, headers=headers, timeout=300)
    dbg(f"pollinations video [{VIDEO_MODEL}] HTTP {r.status_code} bytes={len(r.content)} ct={r.headers.get('content-type')}")
    if r.status_code != 200:
        try:
            dbg(f"pollinations video error body: {r.text[:300]}")
        except Exception:
            pass
    if r.status_code == 402:
        body = r.text or ""
        if "QUEST_POLLEN_ONLY" in body:
            raise RuntimeError("quest_only")
        raise RuntimeError("no_balance")
    if r.status_code == 429:
        raise RuntimeError("busy")
    if r.status_code in (401, 403):
        raise RuntimeError("no_key")
    r.raise_for_status()
    if "video" not in r.headers.get("content-type", ""):
        raise RuntimeError("bad response from video API")
    return r.content


async def do_video(update, context, uid, prompt):
    if not is_admin(uid) and video_today_count(uid) >= video_limit():
        await update.message.reply_text(t(uid, "video_limit", limit=video_limit()))
        return
    status = await update.message.reply_text(t(uid, "video_generating"))
    video = None
    fallback = False
    err_kind = None
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            balance = await pollinations_balance(client)
            if balance is not None and balance < VIDEO_MIN_BALANCE:
                raise RuntimeError("no_balance")
            video = await pollinations_video(prompt, client)
            dbg(f"video uid={uid} generated {len(video)} bytes")
    except RuntimeError as e:
        err_kind = str(e)
        dbg(f"video pollinations failed: {err_kind}")
    except Exception as e:
        err_kind = "error"
        dbg(f"video pollinations FAILED {type(e).__name__}: {e}")
    if video is None and err_kind in ("busy", "no_balance", "quest_only", "no_key"):
        # Free fallback: animate a generated still image (no Pollen spent).
        try:
            video = await animated_image_video(prompt)
            fallback = True
            dbg(f"video uid={uid} fallback clip {len(video)} bytes")
        except Exception as e:
            dbg(f"video fallback FAILED {type(e).__name__}: {e}")
    if video is None:
        await _safe_delete(status)
        if err_kind == "busy":
            msg = t(uid, "busy")
        elif err_kind == "no_key":
            msg = t(uid, "video_no_key")
        elif err_kind == "quest_only":
            msg = t(uid, "video_quest_only")
        elif err_kind == "no_balance":
            msg = t(uid, "video_no_balance")
        else:
            msg = t(uid, "error")
        await update.message.reply_text(msg)
        return
    try:
        if len(video) > 45 * 1024 * 1024:  # cloud Bot API cap is ~49 MB
            raise RuntimeError("video too big")
        bump_video_count(uid)  # spent only on success, unlike photos
        buf = io.BytesIO(video)
        buf.name = "video.mp4"
        await _safe_delete(status)
        caption = t(uid, "video_done_fallback") if fallback else t(uid, "video_done")
        await update.message.reply_video(buf, caption=caption, supports_streaming=True)
    except Exception as e:
        dbg(f"video send FAILED {type(e).__name__}: {e}")
        log.exception("video send failed")
        await _safe_delete(status)
        await update.message.reply_text(t(uid, "error"))


async def cmd_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        await update.message.reply_text(t(uid, "need_dm"))
        return
    if not await gate(update, context):
        return
    prompt = " ".join(context.args or []).strip()
    if not prompt:
        await update.message.reply_text(t(uid, "video_hint"))
        return
    await do_video(update, context, uid, prompt)


# ---------------- name GIFs ----------------
GIF_WORDS = ("گیف", "gif")
GIF_DROP_TOKENS = {"اسم", "بساز", "بفرست", "درست", "کن", "بده", "گیف", "gif", "انجل", "@angel1ai_bot"}
GIF_PALETTES = [((124, 58, 237), (219, 39, 119)), ((8, 145, 178), (34, 197, 94)),
                ((234, 88, 12), (250, 204, 21)), ((37, 99, 235), (6, 182, 212))]
# AI backgrounds for name GIFs (free: Cloudflare flux, Pollinations backup).
# No text in the image — the name is drawn crisply on top in PIL.
GIF_BG_PROMPTS = [
    "Beautiful abstract wallpaper background, deep purple and magenta gradient with soft glowing bokeh lights and golden sparkles, dreamy, smooth, no text, no letters, no people",
    "Beautiful abstract wallpaper background, deep blue and cyan gradient with soft glowing bokeh lights and white sparkles, dreamy, smooth, no text, no letters, no people",
    "Beautiful abstract wallpaper background, dark teal and emerald gradient with soft glowing bokeh lights and golden sparkles, dreamy, smooth, no text, no letters, no people",
    "Beautiful abstract wallpaper background, deep indigo and violet gradient with soft glowing bokeh lights and pink sparkles, dreamy, smooth, no text, no letters, no people",
]


def parse_gif_request(text):
    """«انجل گیف اسم صام بساز» -> 'صام'. None when not a GIF request."""
    s = (text or "").strip()
    if not s:
        return None
    words = re.split(r"[\s\u200c]+", s)
    if not any(w == "گیف" or w.lower() == "gif" for w in words):
        return None
    name = [w for w in words if w.lower() not in GIF_DROP_TOKENS]
    return " ".join(name[:2])


def _shape_text(text):
    """Persian shaping + bidi so PIL draws joined letters in order."""
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(text))
    except Exception:
        return text


def _ensure_gif_font():
    """Download Vazirmatn Bold once into fonts/ (runtime, not deploy)."""
    if _os.path.exists(GIF_FONT_PATH):
        return
    try:
        _os.makedirs(_os.path.dirname(GIF_FONT_PATH), exist_ok=True)
        import urllib.request
        urllib.request.urlretrieve(GIF_FONT_URL, GIF_FONT_PATH)
        dbg("gif font downloaded")
    except Exception as e:
        dbg(f"gif font download failed: {e}")


def _load_gif_font(size):
    from PIL import ImageFont
    try:
        if _os.path.exists(GIF_FONT_PATH):
            return ImageFont.truetype(GIF_FONT_PATH, size)
    except Exception:
        pass
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            if _os.path.exists(path):
                return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _make_name_gif(name, size=480, frames=20, fps=10):
    """Blocking: render a 2 s animated name GIF (gradient + glow + shine)."""
    from PIL import Image, ImageDraw, ImageFilter
    _ensure_gif_font()
    seed = int(hashlib.md5(name.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)
    top0, bot0 = GIF_PALETTES[seed % len(GIF_PALETTES)]
    top1, bot1 = GIF_PALETTES[(seed + 1) % len(GIF_PALETTES)]
    accent = tuple((top0[i] + bot0[i]) // 2 for i in range(3))
    disp = _shape_text(name)
    font_size = 200
    while font_size > 30:
        font = _load_gif_font(font_size)
        probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        bbox = probe.textbbox((0, 0), disp, font=font)
        if bbox[2] - bbox[0] <= size - 60:
            break
        font_size -= 8
    dots = [(rng.uniform(0, size), rng.uniform(0, size),
             rng.uniform(0.4, 1.4), rng.uniform(2, 5)) for _ in range(14)]
    out = []
    for f in range(frames):
        t = f / frames
        top = tuple(int(top0[i] + (top1[i] - top0[i]) * (0.5 + 0.5 * math.sin(2 * math.pi * t))) for i in range(3))
        bot = tuple(int(bot0[i] + (bot1[i] - bot0[i]) * (0.5 + 0.5 * math.sin(2 * math.pi * t + 1.0))) for i in range(3))
        grad = Image.new("RGB", (1, size))
        px = grad.load()
        for y in range(size):
            px[0, y] = tuple(int(top[i] + (bot[i] - top[i]) * y / size) for i in range(3))
        img = grad.resize((size, size)).convert("RGBA")
        ov = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        for (x, y, sp, r) in dots:
            yy = (y - f * sp * 3) % size
            od.ellipse([x - r, yy - r, x + r, yy + r], fill=(255, 255, 255, 70))
        bx = -140 + f * (size + 280) / frames
        od.polygon([(bx, 0), (bx + 40, 0), (bx - 30, size), (bx - 70, size)],
                   fill=(255, 255, 255, 60))
        img = Image.alpha_composite(img, ov)
        d = ImageDraw.Draw(img, "RGBA")
        tw = d.textbbox((0, 0), disp, font=font)
        tw, th = tw[2] - tw[0], tw[3] - tw[1]
        cx, cy = (size - tw) // 2, (size - th) // 2 - 10
        glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.text((cx, cy), disp, font=font, fill=accent + (255,))
        glow = glow.filter(ImageFilter.GaussianBlur(12))
        img = Image.alpha_composite(img, glow)
        d = ImageDraw.Draw(img, "RGBA")
        d.text((cx, cy), disp, font=font, fill=(255, 255, 255, 255))
        out.append(img.convert("P", palette=Image.ADAPTIVE, colors=256))
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:],
                duration=int(1000 / fps), loop=0, optimize=True)
    return buf.getvalue()


def _animate_image_gif(img_bytes, size=480, frames=20, fps=10):
    """Blocking: animate a square AI image into a GIF — slow zoom-in,
    moving shine band and drifting dots (no text overlay; the image
    already carries the name)."""
    from PIL import Image, ImageDraw
    img0 = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = img0.size
    side = min(w, h)
    img0 = img0.crop(((w - side) // 2, (h - side) // 2,
                      (w + side) // 2, (h + side) // 2)).resize((size, size), Image.LANCZOS)
    rng = random.Random(int(hashlib.md5(img_bytes[:64]).hexdigest()[:8], 16))
    dots = [(rng.uniform(0, size), rng.uniform(0, size),
             rng.uniform(0.4, 1.4), rng.uniform(2, 5)) for _ in range(12)]
    out = []
    for f in range(frames):
        zoom = 1.0 + 0.08 * f / frames
        zw, zh = int(size / zoom), int(size / zoom)
        x0, y0 = (size - zw) // 2, (size - zh) // 2
        frame = img0.crop((x0, y0, x0 + zw, y0 + zh)).resize((size, size), Image.LANCZOS).convert("RGBA")
        ov = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        for (x, y, sp, r) in dots:
            yy = (y - f * sp * 3) % size
            od.ellipse([x - r, yy - r, x + r, yy + r], fill=(255, 255, 255, 70))
        bx = -140 + f * (size + 280) / frames
        od.polygon([(bx, 0), (bx + 40, 0), (bx - 30, size), (bx - 70, size)],
                   fill=(255, 255, 255, 55))
        frame = Image.alpha_composite(frame, ov)
        out.append(frame.convert("P", palette=Image.ADAPTIVE, colors=256))
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:],
                duration=int(1000 / fps), loop=0, optimize=True)
    return buf.getvalue()


async def _gif_background(name, client) -> bytes:
    """Free AI background for a name GIF (Cloudflare flux first,
    imagefree backup, Pollinations last). Raises on failure — caller falls back."""
    seed = int(hashlib.md5(name.encode("utf-8")).hexdigest()[:8], 16)
    prompt = GIF_BG_PROMPTS[seed % len(GIF_BG_PROMPTS)]
    if CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID:
        try:
            raw = await cloudflare_generate(prompt, client)
            dbg(f"gif bg cloudflare returned {len(raw)} bytes")
            return crop_watermark(raw)
        except Exception as e:
            dbg(f"gif bg cloudflare failed ({type(e).__name__}: {e}); trying imagefree")
    try:
        raw = await imagefree_generate(prompt, client)
        dbg(f"gif bg imagefree returned {len(raw)} bytes")
        return crop_watermark(raw)
    except Exception as e:
        dbg(f"gif bg imagefree failed ({type(e).__name__}: {e}); trying pollinations")
    raw = await pollinations_retry(prompt, None, client)
    dbg(f"gif bg pollinations returned {len(raw)} bytes")
    return crop_watermark(raw)


def _make_name_gif_ai(name, bg_bytes, size=480, frames=20, fps=10):
    """Blocking: AI background + the name drawn crisply on top in PIL
    (Vazirmatn + glow), slow background zoom, shine band, drifting dots."""
    from PIL import Image, ImageDraw, ImageFilter
    _ensure_gif_font()
    bg0 = Image.open(io.BytesIO(bg_bytes)).convert("RGB")
    w, h = bg0.size
    side = min(w, h)
    bg0 = bg0.crop(((w - side) // 2, (h - side) // 2,
                    (w + side) // 2, (h + side) // 2)).resize((520, 520), Image.LANCZOS)
    seed = int(hashlib.md5(name.encode("utf-8")).hexdigest()[:8], 16)
    accent = tuple((GIF_PALETTES[seed % len(GIF_PALETTES)][0][i]
                    + GIF_PALETTES[seed % len(GIF_PALETTES)][1][i]) // 2 for i in range(3))
    disp = _shape_text(name)
    font_size = 200
    while font_size > 30:
        font = _load_gif_font(font_size)
        probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        bbox = probe.textbbox((0, 0), disp, font=font)
        if bbox[2] - bbox[0] <= size - 60:
            break
        font_size -= 8
    rng = random.Random(seed)
    dots = [(rng.uniform(0, size), rng.uniform(0, size),
             rng.uniform(0.4, 1.4), rng.uniform(2, 5)) for _ in range(12)]
    out = []
    for f in range(frames):
        zoom = 1.0 + 0.06 * f / frames
        zw = int(520 / zoom)
        x0 = (520 - zw) // 2
        y0 = (520 - zw) // 2
        frame = bg0.crop((x0, y0, x0 + zw, y0 + zw)).resize((size, size), Image.LANCZOS).convert("RGBA")
        d0 = ImageDraw.Draw(frame, "RGBA")
        tw = d0.textbbox((0, 0), disp, font=font)
        tw, th = tw[2] - tw[0], tw[3] - tw[1]
        cx, cy = (size - tw) // 2, (size - th) // 2 - 10
        ov = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        # dark pill behind the text so it reads on any background
        od.rounded_rectangle([cx - 28, cy - 18, cx + tw + 28, cy + th + 18],
                             radius=40, fill=(0, 0, 0, 80))
        for (x, y, sp, r) in dots:
            yy = (y - f * sp * 3) % size
            od.ellipse([x - r, yy - r, x + r, yy + r], fill=(255, 255, 255, 70))
        bx = -140 + f * (size + 280) / frames
        od.polygon([(bx, 0), (bx + 40, 0), (bx - 30, size), (bx - 70, size)],
                   fill=(255, 255, 255, 55))
        frame = Image.alpha_composite(frame, ov)
        glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.text((cx, cy), disp, font=font, fill=accent + (255,))
        glow = glow.filter(ImageFilter.GaussianBlur(12))
        frame = Image.alpha_composite(frame, glow)
        d = ImageDraw.Draw(frame, "RGBA")
        d.text((cx, cy), disp, font=font, fill=(255, 255, 255, 255))
        out.append(frame.convert("P", palette=Image.ADAPTIVE, colors=256))
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:],
                duration=int(1000 / fps), loop=0, optimize=True)
    return buf.getvalue()


async def do_gif(update, context, uid, name):
    name = " ".join((name or "").split())[:40]
    if not name:
        await update.message.reply_text(t(uid, "gif_hint"))
        return
    if not is_admin(uid) and gif_today_count(uid) >= gif_limit():
        await update.message.reply_text(t(uid, "gif_limit", limit=gif_limit()))
        return
    status = await update.message.reply_text(t(uid, "gif_generating"))
    try:
        data = None
        if GEMINI_API_KEY:
            # Beautiful name art first; falls back to the free routes below.
            safe_name = name.replace("'", "").replace('"', "")
            art_prompt = (f"Stunning name art: the name '{safe_name}' written in elegant glowing "
                          "Persian calligraphy, large golden 3D letters with neon glow, centered on a "
                          "dark purple and blue gradient background with soft sparkles and bokeh lights, "
                          "luxurious, no other text, no watermark")
            try:
                async with httpx.AsyncClient(trust_env=False) as client:
                    art = await gemini_generate_image(art_prompt, client, aspect="1:1")
                data = await asyncio.to_thread(_animate_image_gif, art)
                dbg(f"gif uid={uid} gemini art {len(data)} bytes")
            except Exception as e:
                dbg(f"gif gemini art failed ({type(e).__name__}: {e}); trying AI background")
        if data is None:
            # Free AI background + the name drawn crisply on top in PIL.
            try:
                async with httpx.AsyncClient(trust_env=False) as client:
                    bg = await _gif_background(name, client)
                data = await asyncio.to_thread(_make_name_gif_ai, name, bg)
                dbg(f"gif uid={uid} ai-bg {len(data)} bytes")
            except Exception as e:
                dbg(f"gif ai-bg failed ({type(e).__name__}: {e}); falling back to gradient")
        if data is None:
            data = await asyncio.to_thread(_make_name_gif, name)
        bump_gif_count(uid)
        buf = io.BytesIO(data)
        buf.name = "name.gif"
        await _safe_delete(status)
        await update.message.reply_animation(buf, caption=t(uid, "gif_done"))
    except Exception as e:
        dbg(f"gif FAILED {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log.exception("gif failed")
        await _safe_delete(status)
        await update.message.reply_text(t(uid, "error"))


async def cmd_gif(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not is_private(update):
        await update.message.reply_text(t(uid, "need_dm"))
        return
    if not await gate(update, context):
        return
    name = " ".join(context.args or []).strip()
    await do_gif(update, context, uid, name)


async def do_text_to_image(update, context, uid, prompt):
    spent = try_spend_photo(uid)
    if not spent:
        await update.message.reply_text(t(uid, "limit", limit=photo_limit()))
        return
    status = await update.message.reply_text(t(uid, "generating"))
    try:
        # Expand the short prompt into a rich one via the relay (like the
        # image API's paid enhance, but with his own key); falls back to raw.
        rich_prompt = await expand_image_prompt(prompt)
        async with httpx.AsyncClient(trust_env=False) as client:
            if CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID:
                try:
                    raw = await cloudflare_generate(rich_prompt, client)
                    dbg(f"text2image uid={uid} cloudflare returned {len(raw)} bytes")
                except Exception as e:
                    dbg(f"text2image cloudflare failed ({type(e).__name__}: {e}); trying imagefree")
                    try:
                        raw = await imagefree_generate(rich_prompt, client)
                        dbg(f"text2image uid={uid} imagefree returned {len(raw)} bytes")
                    except Exception as e2:
                        dbg(f"text2image imagefree failed ({type(e2).__name__}: {e2}); falling back to pollinations")
                        raw = await pollinations_retry(rich_prompt, None, client)
                        dbg(f"text2image uid={uid} pollinations returned {len(raw)} bytes")
            else:
                try:
                    raw = await imagefree_generate(rich_prompt, client)
                    dbg(f"text2image uid={uid} imagefree returned {len(raw)} bytes")
                except Exception as e:
                    dbg(f"text2image imagefree failed ({type(e).__name__}: {e}); falling back to pollinations")
                    raw = await pollinations_retry(rich_prompt, None, client)
                    dbg(f"text2image uid={uid} pollinations returned {len(raw)} bytes")
        img = crop_watermark(raw)
        await status.delete()
        await update.message.reply_photo(io.BytesIO(img), caption=t(uid, "done_text"))
    except RuntimeError as e:
        dbg(f"text2image RuntimeError: {e}")
        await status.delete()
        msg = t(uid, "busy") if str(e) == "busy" else t(uid, "error")
        await update.message.reply_text(msg)
    except Exception as e:
        dbg(f"text2image FAILED {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log.exception("text2image failed")
        await status.delete()
        await update.message.reply_text(t(uid, "error"))


async def do_chat(update, context, uid, text):
    if not chat_enabled() and not is_admin(uid):
        await update.message.reply_text(t(uid, "chat_off"))
        return
    if not CODEX_API_KEY:
        await update.message.reply_text(t(uid, "chat_no_key"))
        return
    if not is_admin(uid) and chat_today_count(uid) >= chat_limit():
        await update.message.reply_text(t(uid, "chat_limit", limit=chat_limit()))
        return
    # Voice on request only (DMs and groups): "سلام ویس بده" -> voice reply;
    # plain text -> text reply. A bare "ویس بده" / "این ویس بده" speaks the
    # replied-to message, or the bot's last reply here.
    want_voice = False
    text, want_voice = parse_voice_request(text)
    if want_voice and (not text or text in BARE_WORDS):
        target = None
        rt = getattr(update.message, "reply_to_message", None)
        if rt is not None:
            target = rt.text or rt.caption
        if not target:
            target = (last_assistant_reply(uid) if is_private(update)
                      else _last_group_reply.get(update.effective_chat.id))
        if target:
            sent = await maybe_send_voice_reply(update, context, uid, target, force=True)
            if sent:
                return
            if not is_admin(uid) and tts_today_count(uid) >= tts_limit():
                await update.message.reply_text(t(uid, "tts_limit", limit=tts_limit()))
            else:
                await update.message.reply_text(t(uid, "tts_error"))
            return
        text, want_voice = "سلام", True
    # When the user replies to a message and asks about it («انجل اینو بررسی
    # کن منظورش چیه»), the AI never saw the replied-to message: relay_chat
    # only gets the user's own words, so it guesses and hallucinates an
    # unrelated topic (e.g. Tataloo/Sasy). Quote the replied-to message into
    # the prompt so «اینو» / «منظورش» has something to refer to.
    rt = getattr(update.message, "reply_to_message", None)
    prompt = text
    if rt is not None:
        rt_text = (rt.text or rt.caption or "").strip()
        if rt_text:
            if len(rt_text) > 1500:
                rt_text = rt_text[:1500] + "…"
            rt_name = ""
            if rt.from_user is not None:
                rt_name = (rt.from_user.first_name or "").strip()
                if rt.from_user.username:
                    rt_name = (rt_name + " @" + rt.from_user.username).strip()
            who = (" از " + rt_name) if rt_name else ""
            prompt = f"پیام ریپلای‌شده{who}:\n«{rt_text}»\n\nسؤال/دستور کاربر درباره‌ی همین پیام: {text}"
    status = await update.message.reply_text(t(uid, "thinking"))
    try:
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        bump_chat_count(uid)
        reply = await relay_chat(uid, prompt)
        await status.delete()
        await reply_long(update.message, reply)
        if not is_private(update):
            _last_group_reply[update.effective_chat.id] = reply
        await maybe_send_voice_reply(update, context, uid, reply, force=want_voice)
    except RuntimeError as e:
        dbg(f"chat RuntimeError: {e}")
        await status.delete()
        if str(e) == "balance":
            await update.message.reply_text(t(uid, "chat_balance"))
        elif str(e) in ("auth", "no_key"):
            await update.message.reply_text(t(uid, "chat_no_key"))
        elif str(e) == "busy":
            await update.message.reply_text(t(uid, "busy"))
        else:
            await update.message.reply_text(t(uid, "chat_error"))
    except Exception as e:
        dbg(f"chat FAILED {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log.exception("chat failed")
        await status.delete()
        await update.message.reply_text(t(uid, "chat_error"))


async def deepgram_transcribe(data: bytes, client: httpx.AsyncClient, content_type: str = "audio/ogg") -> str:
    """Transcribe raw audio bytes with Deepgram Nova-3 (Persian `fa`).
    Returns the transcript (possibly empty). Raises RuntimeError with a
    "dg_" prefix on setup/auth/rate problems so the caller can tell
    Deepgram errors apart from relay (chat) errors."""
    if not DEEPGRAM_API_KEY:
        raise RuntimeError("dg_no_key")
    params = {"model": "nova-3", "language": "fa", "smart_format": "true"}
    headers = {"Authorization": f"Token {DEEPGRAM_API_KEY}", "Content-Type": content_type}
    for _attempt in range(2):
        r = await client.post(DEEPGRAM_LISTEN, params=params, headers=headers,
                              content=data, timeout=120)
        if r.status_code in (401, 403):
            raise RuntimeError("dg_auth")
        if r.status_code == 429 or r.status_code >= 500:
            raise RuntimeError("dg_busy")
        if r.status_code != 200:
            dbg(f"deepgram listen HTTP {r.status_code}: {r.text[:200]}")
            raise RuntimeError("dg_transcribe")
        try:
            alt = r.json()["results"]["channels"][0]["alternatives"][0]
            text = (alt.get("transcript") or "").strip()
        except Exception:
            text = ""
        if text:
            return text
        # empty transcript: retry once with automatic language detection
        params = {"model": "nova-3", "detect_language": "true", "smart_format": "true"}
    return ""


async def elevenlabs_tts(text: str, client: httpx.AsyncClient) -> bytes:
    """Text -> Persian voice audio (Opus) via ElevenLabs.
    Raises RuntimeError with a "tts_" prefix; the caller treats any
    failure as "text reply only" so a TTS problem never blocks chat."""
    if not ELEVENLABS_API_KEY:
        raise RuntimeError("tts_no_key")
    r = await client.post(
        f"{ELEVENLABS_TTS}/{ELEVENLABS_VOICE_ID}",
        params={"output_format": "opus_48000_128"},
        json={"text": text, "model_id": ELEVENLABS_MODEL},
        headers={"xi-api-key": ELEVENLABS_API_KEY, "Content-Type": "application/json"},
        timeout=120,
    )
    dbg(f"elevenlabs tts HTTP {r.status_code} chars={len(text)} model={ELEVENLABS_MODEL}")
    if r.status_code == 401:
        raise RuntimeError("tts_auth")
    if r.status_code in (402, 403):
        dbg(f"elevenlabs tts HTTP {r.status_code}: {r.text[:200]}")
        raise RuntimeError("tts_quota")
    if r.status_code == 429:
        raise RuntimeError("tts_busy")
    if r.status_code != 200:
        dbg(f"elevenlabs tts HTTP {r.status_code}: {r.text[:200]}")
        raise RuntimeError("tts_failed")
    if not r.content:
        raise RuntimeError("tts_empty")
    return bytes(r.content)


def speakable_excerpt(reply: str) -> str:
    """First ~TTS_MAX_CHARS of a reply, cut at a sentence boundary so the
    spoken version sounds complete. Strips markdown markers the voice
    would otherwise read out loud."""
    text = reply.replace("**", "").replace("`", "").strip()
    if len(text) <= TTS_MAX_CHARS:
        return text
    cut = text[:TTS_MAX_CHARS]
    for mark in (".\n", "!\n", "؟", "?", ". ", "! "):
        i = cut.rfind(mark)
        if i > TTS_MAX_CHARS // 2:
            return cut[:i + len(mark)].strip()
    return cut.strip()


# Phrases that ask for a spoken reply. Longest first so "با صدا بگو" is
# matched (and stripped) before its parts. "ویس" is matched as a whole word
# only — otherwise "بنویس" (write) would falsely trigger voice.
VOICE_REQUEST_PHRASES = [
    "با صدا جواب بده", "با ویس جواب بده", "با صدا بگو", "باصدا بگو",
    "ویس بفرست", "ویس بده", "صدا بده", "صوتی بگو", "ویس بگو",
    "با صدا", "باصدا", "با ویس", "ویس", "صوتی",
    "read aloud", "say it out loud", "with voice", "in voice",
    "say it", "speak", "voice",
]


def parse_voice_request(text: str) -> tuple:
    """Detect a voice request in a message and strip it out.
    Returns (cleaned_text, want_voice). "سلام ویس بده" -> ("سلام", True);
    "ویس بده" alone -> ("", True); "بنویس برام" -> ("بنویس برام", False)."""
    low = " " + re.sub(r"[^\w\u200c]+", " ", text.lower()) + " "
    want = False
    for ph in VOICE_REQUEST_PHRASES:
        if f" {ph} " in low:
            want = True
            low = low.replace(f" {ph} ", " ")
    if not want:
        return text, False
    cleaned = re.sub(r"[\s؟?!.،,]+", " ", low).strip()
    return cleaned, True


# After stripping a voice request, these leftovers mean "speak THAT"
# (the replied-to message, or the bot's last reply here).
BARE_WORDS = {"این", "اینو", "همین", "این را", "این رو", "اون", "اونو", "همون"}
_last_group_reply = {}  # chat_id -> last bot chat reply in that group (memory only)


def last_assistant_reply(uid):
    """The bot's most recent chat reply to this user, or None."""
    row = db().execute(
        "SELECT content FROM chat_history WHERE user_id=? AND role='assistant' "
        "ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    return row[0] if row else None


async def maybe_send_voice_reply(update, context, uid, reply: str, force: bool = False) -> bool:
    """After a text chat reply in a DM, also send a short voice version.
    Voice is sent ONLY when force=True: the user asked for it in the message
    ("ویس بده" etc.) or sent a voice message. Plain text gets a text reply.
    Works in DMs and groups alike.
    Returns True if a voice message was sent. Silent no-op (False) when TTS
    is off, the key is missing, the quota is spent, or the TTS call fails —
    in the normal chat flow the text reply already delivered is enough."""
    if not force:
        return False
    if update.effective_chat.type not in ("private", "group", "supergroup"):
        return False
    if not tts_enabled() or not ELEVENLABS_API_KEY:
        return False
    if not is_admin(uid) and tts_today_count(uid) >= tts_limit():
        return False
    text = speakable_excerpt(reply)
    if not text:
        return False
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            audio = await elevenlabs_tts(text, client)
        bio = io.BytesIO(audio)
        bio.name = "reply.ogg"
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="record_voice")
        await update.message.reply_voice(voice=bio)
        bump_tts_count(uid)
        dbg(f"tts sent uid={uid} chars={len(text)} bytes={len(audio)}")
        return True
    except RuntimeError as e:
        dbg(f"tts skipped: {e}")
        return False
    except Exception as e:
        dbg(f"tts FAILED {type(e).__name__}: {e}")
        return False


def pick_audio_media(msg):
    """The transcribable audio in a message: voice note, audio file, or
    an audio file sent as a document. Returns the media object or None."""
    if getattr(msg, "voice", None):
        return msg.voice
    if getattr(msg, "audio", None):
        return msg.audio
    doc = getattr(msg, "document", None)
    if doc and (getattr(doc, "mime_type", "") or "").startswith("audio/"):
        return doc
    return None


TRANSCRIBE_PHRASES = (
    "تبدیل به متن", "به متن تبدیل", "متن کن", "متنش کن", "متن بده",
    "رونویسی", "transcrib", "به متن", "convert to text", "to text",
)


def wants_transcribe(text):
    """Does this message ask to turn audio into text? ("انجل تبدیل به متن کن")"""
    low = (text or "").lower()
    return any(p in low for p in TRANSCRIBE_PHRASES)


async def transcribe_audio_message(update, context, uid, media):
    """Shared core for voice/audio transcription: a DM voice note, a DM
    audio file, or a voice/audio message replied to in a group or DM.
    Deepgram -> echo transcript -> AI text reply. In a private chat the
    reply is also spoken (like a voice message); in a group it stays text.
    Returns True when the media was handled (even on failure)."""
    if not DEEPGRAM_API_KEY:
        await update.message.reply_text(t(uid, "voice_no_key"))
        return True
    dur = getattr(media, "duration", None)
    if dur and dur > VOICE_MAX_SECONDS:
        await update.message.reply_text(t(uid, "voice_too_long"))
        return True
    size = getattr(media, "file_size", None)
    if size and size > 20 * 1024 * 1024:
        await update.message.reply_text(t(uid, "audio_too_big"))
        return True
    if not is_admin(uid) and voice_today_count(uid) >= voice_limit():
        await update.message.reply_text(t(uid, "voice_limit", limit=voice_limit()))
        return True
    status = await update.message.reply_text(t(uid, "voice_listening"))
    try:
        vf = await media.get_file()
        raw = bytes(await vf.download_as_bytearray())
        dbg(f"voice uid={uid} duration={dur}s bytes={len(raw)}")
        async with httpx.AsyncClient(trust_env=False) as client:
            text = await deepgram_transcribe(raw, client, getattr(media, "mime_type", None) or "audio/ogg")
        if not text:
            await status.delete()
            await update.message.reply_text(t(uid, "voice_empty"))
            return True
        dbg(f"voice uid={uid} transcript={text[:120]!r}")
        bump_voice_count(uid)
        await status.delete()
        await update.message.reply_text(t(uid, "voice_heard", text=text[:500]))
        if not chat_enabled() and not is_admin(uid):
            return True
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        reply = await relay_chat(uid, text)
        await reply_long(update.message, reply)
        if is_private(update):
            await maybe_send_voice_reply(update, context, uid, reply, force=True)
    except RuntimeError as e:
        dbg(f"voice RuntimeError: {e}")
        await status.delete()
        code = str(e)
        if code in ("dg_no_key", "dg_auth"):
            await update.message.reply_text(t(uid, "voice_no_key"))
        elif code == "dg_busy":
            await update.message.reply_text(t(uid, "busy"))
        elif code == "balance":
            await update.message.reply_text(t(uid, "chat_balance"))
        elif code in ("auth", "no_key"):
            await update.message.reply_text(t(uid, "chat_no_key"))
        elif code == "busy":
            await update.message.reply_text(t(uid, "busy"))
        else:
            await update.message.reply_text(t(uid, "voice_error"))
    except Exception as e:
        dbg(f"voice FAILED {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log.exception("voice failed")
        await status.delete()
        await update.message.reply_text(t(uid, "voice_error"))
    return True


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """DM voice message / audio file -> transcription (shared core)."""
    uid = update.effective_user.id
    ensure_user(uid)
    if not await gate(update, context):
        return
    media = pick_audio_media(update.message)
    if not media:
        return
    if not chat_enabled() and not is_admin(uid):
        await update.message.reply_text(t(uid, "chat_off"))
        return
    await transcribe_audio_message(update, context, uid, media)

STYLE_KEYWORDS = {
    "anime": ["انیمه", "anime"],
    "cartoon": ["کارتون", "cartoon", "سه‌بعدی", "3d"],
    "painting": ["نقاشی", "painting"],
    "cyberpunk": ["سایبر", "cyberpunk"],
    "sketch": ["مداد", "طراحی", "sketch"],
    "popart": ["پاپ", "pop"],
}


def detect_style(text):
    """Pick a style from words in a caption (e.g. «انیمه» -> anime)."""
    low = (text or "").lower()
    for key in STYLE_ORDER:
        for kw in STYLE_KEYWORDS[key]:
            if kw in low:
                return key
    return None


def style_kb(uid):
    lang = get_lang(uid)
    rows = []
    for i in range(0, len(STYLE_ORDER), 2):
        row = []
        for key in STYLE_ORDER[i:i + 2]:
            row.append(InlineKeyboardButton(STYLES[key][0 if lang == "fa" else 1], callback_data=f"style:{key}"))
        rows.append(row)
    return InlineKeyboardMarkup(rows)


async def do_stylize(context, uid, message, file_id, style, status_message=None):
    """Generate a stylized version of file_id and reply it to `message`.
    If status_message is given it is edited to 'generating' and deleted at
    the end; otherwise a fresh status reply is sent and deleted."""
    if status_message is not None:
        try:
            await status_message.edit_text(t(uid, "generating"))
            status = status_message
        except Exception:
            status = await message.reply_text(t(uid, "generating"))
    else:
        status = await message.reply_text(t(uid, "generating"))
    try:
        tg_file = await context.bot.get_file(file_id)
        photo_bytes = await tg_file.download_as_bytearray()
        dbg(f"style:{style} uid={uid} downloaded {len(photo_bytes)} bytes")
        photo_bytes = downscale_jpeg(bytes(photo_bytes))
        dbg(f"style:{style} downscaled {len(photo_bytes)} bytes")
        async with httpx.AsyncClient(trust_env=False) as client:
            public_url = await upload_public(photo_bytes, client)
            dbg(f"style:{style} public url host={urllib.parse.urlparse(public_url).netloc}")
            # Vision: describe the real person first, so img2img keeps the
            # same gender/age/face/clothes instead of inventing someone new.
            desc = await vision_describe(public_url)
            if desc:
                prompt = (
                    f"Transform this exact photo into {STYLES[style][2]}. "
                    f"The person in the photo: {desc} "
                    f"Keep the same person: same gender, same age, same face, same hair, "
                    f"same clothes, same pose, same background. "
                    f"Do not change them into a different person."
                )
            else:
                prompt = (
                    "Single portrait of the person in this photo, same face, same hair, "
                    "head and shoulders, centered, " + STYLES[style][2]
                )
            w, h = Image.open(io.BytesIO(photo_bytes)).size
            tw, th = target_size(w, h)
            raw = await stylize(prompt, public_url, client, tw, th)
        dbg(f"style:{style} pollinations returned {len(raw)} bytes")
        img = crop_watermark(raw)
        dbg(f"style:{style} cropped {len(img)} bytes, sending")
        label = STYLES[style][0 if get_lang(uid) == "fa" else 1]
        await message.reply_photo(io.BytesIO(img), caption=t(uid, "done_photo", style=label))
        try:
            await status.delete()
        except Exception:
            pass
        return True
    except RuntimeError as e:
        dbg(f"style:{style} RuntimeError: {e}")
        msg = t(uid, "busy") if str(e) == "busy" else t(uid, "error")
        try:
            await status.delete()
        except Exception:
            pass
        await message.reply_text(msg)
        return False
    except Exception as e:
        dbg(f"style:{style} FAILED {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log.exception("style generation failed")
        try:
            await status.delete()
        except Exception:
            pass
        await message.reply_text(t(uid, "error"))
        return False


async def on_group_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Photos in groups: only when the caption mentions the bot, replies
    to it, or contains «انجل». A style word in the caption (e.g. انیمه)
    generates that style directly; otherwise the style picker is shown."""
    msg = update.message
    uid = update.effective_user.id
    ensure_user(uid)
    caption = (msg.caption or "").strip()
    bot_username = context.bot.username or ""
    replied = bool(msg.reply_to_message and msg.reply_to_message.from_user
                   and msg.reply_to_message.from_user.id == context.bot.id)
    mentioned = False
    for e in (msg.caption_entities or []):
        if e.type == MessageEntity.MENTION:
            if caption[e.offset:e.offset + e.length].lower() == f"@{bot_username.lower()}":
                mentioned = True
    if not (mentioned or replied or "انجل" in caption):
        return
    file_id = msg.photo[-1].file_id
    context.user_data["photo_file_id"] = file_id
    style = detect_style(caption)
    if style:
        spent = try_spend_photo(uid)
        if not spent:
            await msg.reply_text(t(uid, "limit", limit=photo_limit()))
            return
        await do_stylize(context, uid, msg, file_id, style)
        return
    await msg.reply_text(t(uid, "choose_style"), reply_markup=style_kb(uid))


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    ensure_user(uid)
    data = q.data

    if data.startswith("lang:"):
        lang = data.split(":", 1)[1]
        set_lang(uid, lang)
        await q.answer()
        await q.edit_message_text(t(uid, "lang_set"))
        await q.message.reply_text(t(uid, "mode_chat") if get_mode(uid) == "chat" else t(uid, "mode_photo"),
                                   reply_markup=main_keyboard(uid))
        return

    if data == "join:check":
        if await is_member(context.bot, uid):
            await q.answer()
            await q.edit_message_text(t(uid, "joined_ok"))
        else:
            await q.answer(t(uid, "not_joined"), show_alert=True)
        return

    if data.startswith("persona:"):
        key = data.split(":", 1)[1]
        if key == "close":
            await q.answer()
            await q.edit_message_text("🎭")
            return
        if key == "none":
            set_persona(uid, "")
            await q.answer()
            await q.edit_message_text(t(uid, "persona_default_set"))
            return
        if key in PERSONAS:
            set_persona(uid, key)
            await q.answer()
            label = PERSONAS[key][0 if get_lang(uid) == "fa" else 1]
            await q.edit_message_text(t(uid, "persona_set", name=label))
        return

    if data.startswith("prem:"):
        key = data.split(":", 1)[1]
        if key not in PLANS:
            await q.answer()
            return
        stars, imgs, name = PLANS[key]
        await q.answer()
        try:
            await context.bot.send_invoice(
                chat_id=uid,
                title=t(uid, "invoice_title", plan=name, imgs=imgs),
                description=t(uid, "invoice_desc", plan=name, imgs=imgs),
                payload=f"plan:{key}:{uid}",
                provider_token="", currency="XTR",
                prices=[LabeledPrice(f"{name} — {imgs} images", stars)],
            )
        except Exception as e:
            dbg(f"invoice failed: {type(e).__name__}: {e}")
            await q.message.reply_text(t(uid, "error"))
        return

    if data.startswith("uset:"):
        action = data.split(":", 1)[1]
        if action == "persona":
            await q.answer()
            await q.edit_message_text(t(uid, "persona_title"), reply_markup=persona_kb(uid))
        elif action == "lang":
            await q.answer()
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang:fa"),
                 InlineKeyboardButton("🇬🇧 English", callback_data="lang:en")],
            ])
            await q.edit_message_text(t(uid, "lang"), reply_markup=kb)
        elif action == "clear":
            db().execute("DELETE FROM chat_history WHERE user_id=?", (uid,))
            db().commit()
            await q.answer()
            await q.edit_message_text(t(uid, "reset_done"))
        elif action == "close":
            await q.answer()
            await q.edit_message_text("⚙️")
        return

    if data.startswith("adm:"):
        await on_admin_callback(update, context, uid, data)
        return

    if data.startswith("music:"):
        if not await gate(update, context):
            return
        key = data.split(":", 1)[1]
        await q.answer()
        if key == "close":
            await q.edit_message_text("🎵")
            return
        pick = _music_picks.get(uid, {}).get(key)
        if not pick:
            await q.edit_message_text(t(uid, "music_need_pick"))
            return
        spent = try_spend_music(uid)
        if not spent:
            await q.message.reply_text(t(uid, "music_limit", limit=music_limit()))
            return
        await q.edit_message_text(t(uid, "music_downloading", title=pick["title"]))
        tmpdir = None
        try:
            if pick.get("source") == "rj":
                tmpdir, path, title, duration, performer = await asyncio.to_thread(_rj_download_mp3, pick["rj_id"])
            elif pick.get("source") == "sc":
                tmpdir, path, title, duration, performer = await asyncio.to_thread(_sc_download_mp3, pick["sc_id"], pick.get("sc_url"))
            else:
                tmpdir, path, title, duration, performer = await asyncio.to_thread(_yt_download_mp3, key)
            if _os.path.getsize(path) > MUSIC_MAX_BYTES:
                raise RuntimeError("too big for the Bot API")
            with open(path, "rb") as f:
                await q.message.reply_audio(audio=f, title=title, performer=performer,
                                            duration=duration,
                                            caption=t(uid, "music_caption", title=title))
            dbg(f"music sent uid={uid} video={key} bytes={_os.path.getsize(path)}")
        except Exception as e:
            dbg(f"music download FAILED {type(e).__name__}: {e}")
            await q.message.reply_text(t(uid, "music_error"))
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
        return

    if data.startswith("style:"):
        if not await gate(update, context):
            return
        style = data.split(":", 1)[1]
        if style not in STYLES:
            await q.answer()
            return
        file_id = context.user_data.get("photo_file_id")
        if not file_id:
            await q.answer(t(uid, "need_photo"), show_alert=True)
            return
        spent = try_spend_photo(uid)
        if not spent:
            await q.answer()
            await q.message.reply_text(t(uid, "limit", limit=photo_limit()))
            return
        await q.answer()
        await do_stylize(context, uid, q.message, file_id, style, status_message=q.message)


async def on_admin_callback(update, context, uid, data):
    q = update.callback_query
    if not is_admin(uid):
        await q.answer(t(uid, "not_admin"), show_alert=True)
        return
    await q.answer()
    if data == "adm:home":
        await q.edit_message_text(t(uid, "admin_panel"), reply_markup=admin_home_kb(uid))
    elif data == "adm:stats":
        await q.edit_message_text(admin_stats_text(uid), reply_markup=back_kb(uid))
    elif data == "adm:settings":
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:close":
        await q.edit_message_text("👑")
    elif data == "adm:bc":
        context.user_data["awaiting_broadcast"] = True
        await q.edit_message_text(t(uid, "bc_ask"), reply_markup=back_kb(uid))
    elif data == "adm:bc:send":
        bc = context.user_data.pop("bc", None)
        if not bc:
            await q.edit_message_text(t(uid, "bc_cancel"), reply_markup=back_kb(uid))
            return
        sent = await do_broadcast(context, uid, bc)
        await q.edit_message_text(t(uid, "bc_sent", n=sent), reply_markup=back_kb(uid))
    elif data == "adm:bc:cancel":
        context.user_data.pop("bc", None)
        context.user_data.pop("awaiting_broadcast", None)
        await q.edit_message_text(t(uid, "bc_cancel"), reply_markup=back_kb(uid))
    elif data == "adm:set:limit":
        set_setting("daily_limit", next_choice(photo_limit(), LIMIT_CHOICES))
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:set:chatlimit":
        set_setting("chat_limit", next_choice(chat_limit(), CHAT_LIMIT_CHOICES))
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:set:voicelimit":
        set_setting("voice_limit", next_choice(voice_limit(), VOICE_LIMIT_CHOICES))
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:set:ttslimit":
        set_setting("tts_limit", next_choice(tts_limit(), TTS_LIMIT_CHOICES))
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:set:tts":
        set_setting("tts_enabled", "0" if tts_enabled() else "1")
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:set:model":
        set_setting("ai_model", next_choice(ai_model(), AI_MODELS))
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))
    elif data == "adm:set:chat":
        set_setting("chat_enabled", "0" if chat_enabled() else "1")
        await q.edit_message_text(t(uid, "admin_settings"), reply_markup=settings_kb(uid))


async def precheckout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payload = update.pre_checkout_query.invoice_payload or ""
    parts = payload.split(":")
    ok = len(parts) == 3 and parts[0] == "plan" and parts[1] in PLANS
    await update.pre_checkout_query.answer(ok=ok)


async def successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    pay = update.message.successful_payment
    payload = pay.invoice_payload or ""
    parts = payload.split(":")
    if len(parts) == 3 and parts[0] == "plan" and parts[1] in PLANS:
        key = parts[1]
        grant_plan(uid, key)
        plan = active_plan(uid)
        exp = time.strftime("%Y-%m-%d", time.localtime(plan["expires"]))
        await update.message.reply_text(
            t(uid, "premium_bought", plan=PLANS[key][2], date=exp, left=plan["left"]))
        for admin in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    admin, f"⭐ فروش پلن {PLANS[key][2]}: کاربر {uid} — {pay.total_amount} ⭐")
            except Exception:
                pass


def main():
    db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("lang", cmd_lang))
    app.add_handler(CommandHandler("role", cmd_role))
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler("premium", cmd_premium))
    app.add_handler(CommandHandler("video", cmd_video))
    app.add_handler(CommandHandler("gif", cmd_gif))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(MessageHandler(filters.PHOTO & filters.ChatType.PRIVATE, on_photo))
    app.add_handler(MessageHandler(filters.VOICE & filters.ChatType.PRIVATE, on_voice))
    app.add_handler(MessageHandler((filters.AUDIO | filters.Document.AUDIO) & filters.ChatType.PRIVATE, on_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, on_text))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.GROUPS, on_group_text))
    app.add_handler(MessageHandler(filters.PHOTO & filters.ChatType.GROUPS, on_group_photo))
    app.add_handler(MessageHandler(filters.Document.ALL & filters.ChatType.GROUPS, on_group_document))
    app.add_handler(MessageHandler(filters.Document.ALL & ~filters.Document.AUDIO & filters.ChatType.PRIVATE, on_private_document))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment))
    log.info("Angel AI bot v3.16.0 started; admins=%s channels=%s model=%s codex=%s deepgram=%s elevenlabs=%s gemini=%s",
             sorted(ADMIN_IDS), FORCE_CHANNELS, ai_model(), bool(CODEX_API_KEY),
             bool(DEEPGRAM_API_KEY), bool(ELEVENLABS_API_KEY), bool(GEMINI_API_KEY))
    dbg(f"bot v3.16.0 started; gemini key present={bool(GEMINI_API_KEY)}")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
