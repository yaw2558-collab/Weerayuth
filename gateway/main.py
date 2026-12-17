"""thai-customs product gateway (Phase 2).

- Firebase ID token auth (all endpoints except /healthz, /, /privacy, /billing/packages, /billing/webhook)
- Flat-rate credits: 10 credits/query, 1 credit = 1 THB
- New users get 30 bonus credits (3 trial queries)
- Consent required before first chat (POST /consent)
- File attachments: images (vision) + xlsx/pdf/docx/csv/txt (text extract)
- Stripe top-up: GET /billing/packages, POST /billing/checkout, POST /billing/webhook
  (card + PromptPay; webhook also handles async payment events)
- Play Billing: GET /billing/play/products, POST /billing/play/verify (Android app top-ups)
- POST /chat streams SSE when Accept: text/event-stream, else returns JSON
- Text-only answers are cached in answer_cache (30d TTL) for instant repeats
- Vague questions get a free template clarification (no model call, no charge)
- Runs stop after MAX_GROUNDING_QUERIES unique searches (breaker fallback)
- Serves minimal chat frontend at /
- VisionAssist: POST /vision/describe|ask|scan (same auth/credits; rows tagged feature="vision")

Run locally from thai-customs/ (reads gateway/.env if present):
    ..\\.venv\\Scripts\\uvicorn gateway.main:app --port 8001
"""

import hashlib
import io
import json
import os
import re
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

import firebase_admin
from firebase_admin import auth as fb_auth
from firebase_admin import firestore

import stripe

from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types as genai_types

from thai_customs_agent.agent import enrich_agent
from thai_customs_agent.agent import root_agent
from thai_customs_agent.tariff_tools import attachment_code_verdicts
from thai_customs_agent.tariff_tools import extract_hs_codes
from thai_customs_agent.tariff_tools import format_candidates
from thai_customs_agent.tariff_tools import format_lookup_lines
from thai_customs_agent.tariff_tools import format_verify_box
from thai_customs_agent.tariff_tools import retrieve_context
from thai_customs_agent.hs_proposer import propose_hs
from thai_customs_agent.tariff_tools import code_family
from thai_customs_agent.tariff_tools import public_search

APP_NAME = "thai_customs_agent"
PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "glowing-magnet-330507")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "dev-admin-key")
APP_URL = os.environ.get("APP_URL", "http://127.0.0.1:8001").rstrip("/")

STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
# Test-mode price IDs (created 2026-10-08). Override with STRIPE_PRICES_JSON
# ({"price_...": {"credits": N, "thb": N, "label": "..."}}) for live prices.
STRIPE_PRICES = {
  "price_1UO6WNBJq5csWDqWBVufHz2a": {"credits": 100, "thb": 100, "label": "100 เครดิต"},
  "price_1UO6WNBJq5csWDqW7DJFvWkp": {"credits": 500, "thb": 450, "label": "500 เครดิต"},
  "price_1UO6WOBJq5csWDqWNSk9iBup": {"credits": 1000, "thb": 800, "label": "1000 เครดิต"},
}
if os.environ.get("STRIPE_PRICES_JSON"):
  STRIPE_PRICES = json.loads(os.environ["STRIPE_PRICES_JSON"])

CREDITS_PER_QUERY = 10  # flat rate; true cost ~2 THB avg (Phase 0 measured)
NEW_USER_BONUS = 30  # 3 free trial queries
RATE_LIMIT_S = 20
MAX_FILE_MB = 20
MAX_TEXT_CHARS = 100_000
CACHE_VERSION = "v10"  # v10: model-proposed HS families + leftmost-longest lexicon
CACHE_TTL_S = 30 * 24 * 3600  # cached answers stay servable for 30 days

# Guardrails (2026-10-12): vague questions used to spiral into dozens of
# server-side searches (~$1/query vs 10-credit revenue). Vague input now gets
# a free template clarification; real runs are breaker-capped by unique
# search queries (built-in tools run server-side, so no callback can cap them).
MAX_GROUNDING_QUERIES = 15  # unique web_search_queries per chat turn, then stop
MIN_ANSWER_CHARS = 100  # below this after a breaker trip, use _breaker_fallback
_REFUSAL_MARKERS = (
  "ดูที่กล่องตรวจสอบ",
  "ไม่ปรากฏ",
  "ไม่สามารถระบุ",
  "ไม่พบข้อมูลอัตร",
  "ไม่พบพิกัด",
  "see the verification box below",  # canonical EN refusal (see _LANG_DIRECTIVE)
  "见下方验证框",  # canonical ZH refusal (see _LANG_DIRECTIVE)
)
MAX_SOURCES = 8  # verifiable reference links appended per answer

# User-facing templates follow the UI language (th/en/zh). Every disclaimer
# must contain the literal "Advance Ruling" — _finalize_answer uses it as
# the backstop check, so a missing marker would double-append.
DISCLAIMER = {
  "th": (
    "*ข้อมูลนี้เพื่อประกอบการพิจารณาเบื้องต้น ไม่ใช่คำวินิจฉัยทางการ "
    "หากต้องการผลผูกพันทางกฎหมายให้ยื่นขอคำวินิจฉัยพิกัดล่วงหน้า "
    "(Advance Ruling) ต่อกรมศุลกากร หรือโทร 1164*"
  ),
  "en": (
    "*This information is for preliminary reference only, not an official "
    "ruling. For a legally binding result, apply for an Advance Ruling "
    "from Thai Customs, or call 1164.*"
  ),
  "zh": (
    "*本信息仅供初步参考，不构成官方裁定。如需具有法律效力的结论，"
    "请向泰国海关申请预裁定 (Advance Ruling)，或致电1164。*"
  ),
}

# Tokens stripped to find the "core" of a question. Generic customs nouns +
# question scaffolding / politeness particles (Thai + English).
_VAGUE_STRIP = frozenset([
  "กรมศุลกากร", "ศุลกากร", "พิกัดอัตรา", "พิกัด", "อากรขาเข้า", "อากร",
  "ขาเข้า", "นำเข้า", "ส่งออก", "ภาษี", "hs code", "hscode", "import duty",
  "duties", "duty", "tariffs", "tariff", "customs", "import", "export",
  "form e", "forme", "rcep", "atiga", "jtepa", "tafta", "fta", "hs", "code",
  "อัตรา",
  "อยากทราบ", "อยากรู้", "คืออะไร", "เท่าไหร่", "เท่าไร", "อย่างไร",
  "ยังไง", "หรือไม่", "หรือเปล่า", "เมื่อไหร่", "เพราะอะไร", "ทำไม",
  "ที่ไหน", "หน่อยครับ", "หน่อยค่ะ", "หน่อยคะ", "หน่อย", "ครับผม",
  "ครับ", "ค่ะ", "คะ", "ช่วยหน่อย", "ช่วย", "ให้หน่อย", "ให้ที", "ถามหน่อย",
  "บอกหน่อย", "ตอบหน่อย", "ขอ", "หา", "ให้", "บอก", "ถาม", "ตอบ", "เช็ค",
  "เชค", "ตรวจสอบ", "ดูให้", "ดู", "อะไร", "คือ", "ได้ไหม", "ได้มั้ย",
  "ไหม", "มั้ย", "ที", "นะ", "น่ะ", "จ๊ะ", "จ้ะ", "ของ", "กับ", "ว่า", "กี่",
  "please", "what", "with", "from", "that", "this", "which", "much",
  "many", "how", "why", "when", "where", "the", "for", "and", "are",
  "does", "did", "can", "could", "would", "should", "you", "your",
  "want", "know", "rate", "rates", "price", "cost",
])
# Interrogative markers: with enough length, the message is a complete
# question even if its core is short ("Form E ใช้ยังไง").
_VAGUE_INTERROGATIVE = frozenset([
  "ไหม", "มั้ย", "หรือเปล่า", "หรือไม่", "ยังไง", "อย่างไร", "เท่าไหร่",
  "เท่าไร", "คืออะไร", "กี่", "เมื่อไหร่", "ที่ไหน", "ทำไม", "?",
  "how", "what", "why", "when", "where", "which",
])
_VAGUE_GREETINGS = frozenset([
  "hi", "hello", "hey", "yo", "สวัสดี", "หวัดดี", "ดีครับ", "ดีค่ะ",
  "ดีคะ", "good morning", "good afternoon",
])

CLARIFY = {
  "th": (
    "**ขอข้อมูลเพิ่มนิดนึง เพื่อหาพิกัดให้ตรงนะครับ**\n\n"
    "พิมพ์สินค้าที่จะนำเข้ามาให้ชัดกว่านี้หน่อย เช่น\n"
    "- สินค้าคืออะไร (เช่น ลำโพงบลูทูธ, เสื้อยืดผ้าฝ้าย)\n"
    "- วัสดุ/ส่วนประกอบหลัก และหน้าที่ใช้งาน\n"
    "- สภาพ: สำเร็จรูป / ชิ้นส่วน / วัตถุดิบ\n"
    "- ประเทศต้นทาง (เช่น จีน) — มีผลต่อสิทธิ FTA\n\n"
    "ตัวอย่าง: \"นำเข้าลำโพงบลูทูธจากจีน เสียอากรเท่าไหร่\"\n\n"
    "*ข้อความนี้ไม่ตัดเครดิตครับ ถามต่อได้เลย*"
  ),
  "en": (
    "**A bit more detail so I can find the right code**\n\n"
    "Tell me more clearly what you will import, e.g.\n"
    "- What is the product (e.g. Bluetooth speaker, cotton T-shirt)\n"
    "- Main material/components and function\n"
    "- Condition: finished good / part / raw material\n"
    "- Country of origin (e.g. China) — affects FTA benefits\n\n"
    "Example: \"How much duty to import Bluetooth speakers from China?\"\n\n"
    "*This message is free — ask away*"
  ),
  "zh": (
    "**请补充一点信息，以便找准编码**\n\n"
    "请把要进口的产品说清楚一点，例如\n"
    "- 产品是什么（如蓝牙音箱、纯棉T恤）\n"
    "- 主要材质/成分和用途\n"
    "- 状态：成品 / 零部件 / 原材料\n"
    "- 原产国（如中国）——影响FTA优惠\n\n"
    "示例：\"从中国进口蓝牙音箱要交多少关税？\"\n\n"
    "*本条消息免费，请继续提问*"
  ),
}

CAPPED = {
  "th": (
    "**ค้นข้อมูลหลายรอบแล้วยังสรุปไม่ได้**\n\n"
    "ผมค้นจากแหล่งทางการหลายรอบแล้วแต่ยังฟันธงพิกัดไม่ได้ "
    "ลองถามใหม่ให้เฉพาะเจาะจงขึ้น (เช่น ชื่อสินค้า + พิกัดที่สงสัย ถ้ามี) "
    "หรือทัก LINE OA ให้ช่วยดูครับ"
  ),
  "en": (
    "**Searched several rounds but could not conclude**\n\n"
    "I searched official sources several times but still cannot pin down "
    "the code. Try asking again more specifically (e.g. product name + "
    "suspected code, if any), or message our LINE OA for help."
  ),
  "zh": (
    "**多次查询仍无法确定**\n\n"
    "我已多次查询官方来源，但仍无法确定编码。请换个更具体的问法重试"
    "（如产品名称＋疑似编码），或联系我们的LINE OA寻求帮助。"
  ),
}

FOOTER = {
  "th": (
    "\n\n---\nสนใจใช้บริการนำเข้า/ปรึกษาพิกัดเพิ่มเติม ติดต่อเรา: "
    "[LINE OA](https://lin.ee/Z55Jn7C) | "
    "[Facebook](https://www.facebook.com/profile.php?id=61595424853789) | "
    "[yaw2558@gmail.com](mailto:yaw2558@gmail.com)"
  ),
  "en": (
    "\n\n---\nFor import services / HS advice, contact us: "
    "[LINE OA](https://lin.ee/Z55Jn7C) | "
    "[Facebook](https://www.facebook.com/profile.php?id=61595424853789) | "
    "[yaw2558@gmail.com](mailto:yaw2558@gmail.com)"
  ),
  "zh": (
    "\n\n---\n如需进口服务或HS编码咨询，请联系我们："
    "[LINE OA](https://lin.ee/Z55Jn7C) | "
    "[Facebook](https://www.facebook.com/profile.php?id=61595424853789) | "
    "[yaw2558@gmail.com](mailto:yaw2558@gmail.com)"
  ),
}

SOURCES_HDR = {
  "th": "**ลิงก์อ้างอิงที่ตรวจสอบได้:**",
  "en": "**Verifiable reference links:**",
  "zh": "**可验证的参考链接：**",
}

STAGE = {
  "th": "กำลังค้นข้อมูลจากแหล่งทางการ…",
  "en": "Searching official sources…",
  "zh": "正在查询官方来源…",
}

BREAKER_HDR = {
  "th": (
    "**ค้นจากแหล่งทางการหลายรอบแล้วยังฟันธงไม่ได้ — "
    "นี่คือตัวเลือกจากฐานพิกัดทางการ (ITD HS2022):**"
  ),
  "en": (
    "**Searched official sources several rounds without a firm conclusion — "
    "here are candidates from the official tariff base (ITD HS2022):**"
  ),
  "zh": (
    "**多次查询官方来源仍无法确定——"
    "以下为官方税则库 (ITD HS2022) 的候选编码：**"
  ),
}

# Per-message answer-language directives (Thai needs none — it is the model
# default). Codes, rates, and ITD text are copied verbatim, never
# translated; the refusal sentence in each directive doubles as the enrich
# trigger in _REFUSAL_MARKERS.
_LANG_DIRECTIVE = {
  "en": (
    "[Answer language: English — write the ENTIRE answer in English "
    "(GRI reasoning, duty rates, permits, references). Copy HS codes, "
    "rates, and ITD base text verbatim — never translate codes or numbers. "
    "If a cited code's rate or permit is missing from the attached text, "
    "write exactly: see the verification box below. End with this "
    "disclaimer: *This information is for preliminary reference only, not "
    "an official ruling. For a legally binding result, apply for an "
    "Advance Ruling from Thai Customs, or call 1164.*]"
  ),
  "zh": (
    "[回答语言：简体中文——整篇回答用简体中文（GRI归类理由、税率、许可证、"
    "参考链接）。HS编码、税率和ITD原文逐字照抄，不得翻译或改动数字。"
    "若所引编码的税率或许可证在附带文本中没有，请写：见下方验证框。"
    "结尾附上本免责声明：*本信息仅供初步参考，不构成官方裁定。"
    "如需具有法律效力的结论，请向泰国海关申请预裁定 (Advance Ruling)，"
    "或致电1164。*]"
  ),
}

# Keeps the enrich rewrite in the original answer's language (the enrich
# agent's own instruction is Thai and would otherwise convert EN/ZH
# answers back to Thai).
_ENRICH_DIRECTIVE = {
  "en": (
    "[Rewrite in English. Keep the original answer's structure and "
    "language — fill only the missing rates/permits.]"
  ),
  "zh": (
    "[用简体中文改写。保持原回答的结构和语言——只补充缺失的税率/许可证。]"
  ),
}


def _normalize_lang(value: str | None) -> str:
  v = (value or "").strip().lower()
  return v if v in ("th", "en", "zh") else "th"

# Pricing in USD (published Gemini pricing) - telemetry estimate only.
IN_PER_1M = 1.25
OUT_PER_1M = 10.00
GROUND_PER_1K = 35.00

firebase_admin.initialize_app(options={"projectId": PROJECT})
db = firestore.client()
session_service = InMemorySessionService()
runner = Runner(agent=root_agent, app_name=APP_NAME, session_service=session_service)
enrich_runner = Runner(
  agent=enrich_agent, app_name=APP_NAME, session_service=session_service
)
# SSE mode yields partial text chunks (typewriter) + final aggregated events.
_STREAM_CONFIG = RunConfig(streaming_mode=StreamingMode.SSE)

app = FastAPI(title="thai-customs gateway")
_last_call: dict[str, float] = {}


class GrantIn(BaseModel):
  uid: str
  credits: int


def _verify(authorization: str | None) -> dict:
  if not authorization or not authorization.startswith("Bearer "):
    raise HTTPException(401, "missing bearer token")
  try:
    return fb_auth.verify_id_token(authorization[7:])
  except Exception:
    raise HTTPException(401, "invalid token")


def _user_ref(uid: str):
  return db.collection("users").document(uid)


def _get_or_create_user(uid: str, email: str | None) -> dict:
  ref = _user_ref(uid)
  snap = ref.get()
  if snap.exists:
    return snap.to_dict()
  data = {
    "email": email,
    "credits": NEW_USER_BONUS,
    "created": firestore.SERVER_TIMESTAMP,
    "consent_ts": None,
  }
  ref.set(data)
  db.collection("credits_ledger").add(
    {
      "user_id": uid,
      "ts": firestore.SERVER_TIMESTAMP,
      "delta": NEW_USER_BONUS,
      "reason": "bonus:new_user",
    }
  )
  data["credits"] = NEW_USER_BONUS
  return data


def _check_rate(uid: str) -> None:
  now = time.time()
  if now - _last_call.get(uid, 0) < RATE_LIMIT_S:
    raise HTTPException(429, "too fast, wait a moment")
  _last_call[uid] = now


def _extract_text(filename: str, data: bytes) -> tuple[str, str]:
  name = filename.lower()
  if name.endswith(".xls"):
    # openpyxl cannot read legacy BIFF .xls at all — fail fast with a fix
    # hint instead of a 500 from load_workbook.
    raise HTTPException(
      400,
      f"เปิดไฟล์ {filename} ไม่ได้: เป็น Excel รุ่นเก่า (.xls) "
      "กรุณาเปิดใน Excel แล้ว Save As เป็น .xlsx แล้วแนบใหม่",
    )
  if name.endswith(".xlsx"):
    import openpyxl

    try:
      wb = openpyxl.load_workbook(
        io.BytesIO(data), read_only=True, data_only=True
      )
      parts = []
      for ws in wb.worksheets:
        parts.append(f"[sheet: {ws.title}]")
        for row in ws.iter_rows(values_only=True):
          parts.append(
            " | ".join("" if c is None else str(c) for c in row).rstrip(" |")
          )
    except Exception:
      raise HTTPException(
        400,
        f"เปิดไฟล์ {filename} ไม่ได้: ไฟล์อาจเสีย "
        "กรุณาตรวจสอบแล้วแนบใหม่",
      )
    return "\n".join(parts)[:MAX_TEXT_CHARS], "xlsx"
  if name.endswith(".pdf"):
    from pypdf import PdfReader

    try:
      reader = PdfReader(io.BytesIO(data))
      text = "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
      raise HTTPException(
        400,
        f"เปิดไฟล์ {filename} ไม่ได้: ไฟล์อาจเสีย "
        "กรุณาตรวจสอบแล้วแนบใหม่",
      )
    return text[:MAX_TEXT_CHARS], "pdf"
  if name.endswith(".docx"):
    import docx

    try:
      doc = docx.Document(io.BytesIO(data))
      text = "\n".join(p.text for p in doc.paragraphs)
    except Exception:
      raise HTTPException(
        400,
        f"เปิดไฟล์ {filename} ไม่ได้: ไฟล์อาจเสีย "
        "กรุณาตรวจสอบแล้วแนบใหม่",
      )
    return text[:MAX_TEXT_CHARS], "docx"
  if name.endswith((".csv", ".txt", ".md")):
    return data.decode("utf-8-sig", errors="replace")[:MAX_TEXT_CHARS], "text"
  raise HTTPException(400, f"unsupported file type: {filename}")


@app.get("/healthz")
def healthz():
  return {"ok": True}


# Free HS search box: deterministic ITD lookups, no login, no model, no
# credits. A per-IP window keeps scrapers from hammering the instance.
_TARIFF_RATE = 40  # requests per IP per minute
_tariff_hits: dict[str, list[float]] = {}


def _tariff_rate(request: Request) -> None:
  ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
  ip = ip or (request.client.host if request.client else "?")
  now_ts = time.time()
  hits = [t for t in _tariff_hits.get(ip, []) if now_ts - t < 60]
  if len(hits) >= _TARIFF_RATE:
    raise HTTPException(429, "too_many_requests")
  hits.append(now_ts)
  _tariff_hits[ip] = hits
  if len(_tariff_hits) > 5000:
    _tariff_hits.clear()


@app.get("/tariff/search")
def tariff_search(request: Request, q: str = "", limit: int = 20):
  _tariff_rate(request)
  return public_search(q, limit)


@app.get("/tariff/family/{code}")
def tariff_family(code: str, request: Request):
  _tariff_rate(request)
  r = code_family(code)
  if "error" in r:
    raise HTTPException(400, r["error"])
  return r


@app.get("/")
def index():
  return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/admin")
def admin_page():
  return FileResponse(Path(__file__).parent / "static" / "admin.html")


@app.get("/privacy")
def privacy_page():
  return FileResponse(Path(__file__).parent / "static" / "privacy.html")


@app.get("/logo.svg")
def logo():
  return FileResponse(
    Path(__file__).parent / "static" / "logo.svg", media_type="image/svg+xml"
  )


@app.get("/me")
def me(authorization: str | None = Header(default=None)):
  claims = _verify(authorization)
  user = _get_or_create_user(claims["uid"], claims.get("email"))
  return {
    "uid": claims["uid"],
    "email": claims.get("email"),
    "credits": user.get("credits", 0),
    "consent_ts": user.get("consent_ts"),
  }


@app.post("/consent")
def consent(authorization: str | None = Header(default=None)):
  claims = _verify(authorization)
  _get_or_create_user(claims["uid"], claims.get("email"))
  _user_ref(claims["uid"]).update({"consent_ts": firestore.SERVER_TIMESTAMP})
  return {"ok": True}


HISTORY_LIMIT = 30


def _user_usage(uid: str) -> list[dict]:
  """usage_logs rows for one user (single-field query — no index needed;
  sorted in Python). Fails open to [] so a DB hiccup never breaks the page."""
  try:
    docs = db.collection("usage_logs").where("user_id", "==", uid).stream()
    return [d.to_dict() or {} for d in docs]
  except Exception:
    return []


class FeedbackIn(BaseModel):
  vote: str
  question: str = ""
  correct_hs: str = ""
  comment: str = ""
  log_id: str = ""
  session_id: str = ""


@app.post("/feedback")
def feedback(body: FeedbackIn, authorization: str | None = Header(default=None)):
  """User rating for an AI answer (P0 accuracy loop).

  Free (no credits). log_id links fresh answers to their usage_logs row;
  history replays send question text only. correct_hs is free text —
  reviewers validate it against the tariff book.
  """
  claims = _verify(authorization)
  if body.vote not in ("up", "down"):
    raise HTTPException(400, "vote must be 'up' or 'down'")
  try:
    db.collection("feedback").add(
      {
        "user_id": claims["uid"],
        "ts": firestore.SERVER_TIMESTAMP,
        "vote": body.vote,
        "question": (body.question or "")[:2000],
        "correct_hs": (body.correct_hs or "")[:64],
        "comment": (body.comment or "")[:2000],
        "log_id": (body.log_id or "")[:64],
        "session_id": (body.session_id or "")[:64],
      }
    )
  except Exception:
    raise HTTPException(502, "feedback store unavailable")
  return {"ok": True}


@app.get("/admin/feedback")
def admin_feedback(x_admin_key: str = Header(default=""), limit: int = 50):
  """Recent feedback for the weekly accuracy review (newest first)."""
  if x_admin_key != ADMIN_KEY:
    raise HTTPException(403, "bad admin key")
  limit = max(1, min(limit, 200))
  items = []
  for fid, r in _collection_items("feedback"):
    items.append(
      {
        "id": fid,
        "user_id": r.get("user_id"),
        "ts": _iso(r.get("ts")),
        "vote": r.get("vote"),
        "question": r.get("question", ""),
        "correct_hs": r.get("correct_hs", ""),
        "comment": r.get("comment", ""),
        "log_id": r.get("log_id", ""),
        "session_id": r.get("session_id", ""),
      }
    )
  items.sort(key=lambda e: e["ts"] or "", reverse=True)
  return {"feedback": items[:limit]}


@app.get("/history")
def history(authorization: str | None = Header(default=None)):
  claims = _verify(authorization)
  items = []
  for r in _user_usage(claims["uid"]):
    if r.get("free_reason"):
      continue  # free clarifications never had a real answer
    if r.get("feature") == "vision":
      continue  # VisionAssist rows live in the app, not customs history
    items.append(
      {
        "question": r.get("question", ""),
        "answer": r.get("answer", ""),  # "" for pre-history rows
        "ts": _iso(r.get("ts")),
        "cached": bool(r.get("cached", False)),
      }
    )
  items.sort(key=lambda e: e["ts"] or "", reverse=True)
  return {"history": items[:HISTORY_LIMIT]}


def _grant_credits(uid: str, credits: int, reason: str) -> int:
  """Add credits to a user (transactional) + ledger entry. Returns new balance."""

  @firestore.transactional
  def _txn(txn):
    ref = _user_ref(uid)
    snap = ref.get(transaction=txn)
    bal = (snap.to_dict() or {}).get("credits", 0) if snap.exists else 0
    txn.set(
      ref,
      {"credits": bal + credits, "consent_ts": None}
      if not snap.exists
      else {"credits": bal + credits},
      merge=True,
    )
    txn.set(
      db.collection("credits_ledger").document(),
      {
        "user_id": uid,
        "ts": firestore.SERVER_TIMESTAMP,
        "delta": credits,
        "reason": reason,
      },
    )
    return bal + credits

  return _txn(db.transaction())


def _payment_exists(session_id: str) -> bool:
  return db.collection("payments").document(session_id).get().exists


def _record_payment(session_id: str, data: dict) -> None:
  data = dict(data)
  data["ts"] = firestore.SERVER_TIMESTAMP
  db.collection("payments").document(session_id).set(data)


def _collection_docs(name: str) -> list[dict]:
  return [d.to_dict() or {} for d in db.collection(name).stream()]


def _collection_items(name: str) -> list[tuple[str, dict]]:
  return [(d.id, d.to_dict() or {}) for d in db.collection(name).stream()]


def _iso(v):
  if v is None:
    return None
  if hasattr(v, "isoformat"):
    try:
      return v.isoformat()
    except Exception:
      return None
  return str(v)


@app.get("/admin/stats")
def stats(x_admin_key: str = Header(default="")):
  if x_admin_key != ADMIN_KEY:
    raise HTTPException(403, "bad admin key")
  users = _collection_docs("users")
  feedback = _collection_docs("feedback")
  payments = _collection_docs("payments")
  # Exclude P0 cost-measurement probes (user_id "measure-*") from prod stats.
  usage = [
    u
    for u in _collection_docs("usage_logs")
    if not str(u.get("user_id", "")).startswith("measure-")
  ]
  ok = [p for p in payments if p.get("status") == "succeeded"]
  live = [p for p in ok if p.get("livemode")]
  return {
    "users": len(users),
    "credits_outstanding": sum(u.get("credits", 0) for u in users),
    "payments_succeeded": len(ok),
    "payments_failed": len(payments) - len(ok),
    "revenue_thb": round(sum(p.get("amount_thb", 0) for p in ok), 2),
    "revenue_live_thb": round(sum(p.get("amount_thb", 0) for p in live), 2),
    "credits_sold": sum(p.get("credits", 0) for p in ok),
    "queries": len(usage),
    "est_cost_usd": round(sum(u.get("est_cost_usd", 0) for u in usage), 4),
    "grounding_calls": sum(u.get("grounding_calls", 0) for u in usage),
    "feedback_up": sum(1 for f in feedback if f.get("vote") == "up"),
    "feedback_down": sum(1 for f in feedback if f.get("vote") == "down"),
  }


@app.get("/admin/users")
def admin_users(x_admin_key: str = Header(default="")):
  if x_admin_key != ADMIN_KEY:
    raise HTTPException(403, "bad admin key")
  per: dict[str, dict] = {}
  for uid, u in _collection_items("users"):
    per[uid] = {
      "uid": uid,
      "email": u.get("email"),
      "credits": u.get("credits", 0),
      "created": _iso(u.get("created")),
      "queries": 0,
      "est_cost_usd": 0.0,
      "grounding_calls": 0,
      "last_ts": None,
    }
  _src: dict[str, set] = {}
  for row in _collection_docs("usage_logs"):
    uid = str(row.get("user_id", ""))
    if uid.startswith("measure-"):
      continue
    e = per.setdefault(
      uid,
      {
        "uid": uid,
        "email": None,
        "credits": 0,
        "created": None,
        "queries": 0,
        "est_cost_usd": 0.0,
        "grounding_calls": 0,
        "last_ts": None,
      },
    )
    e["queries"] += 1
    _src.setdefault(uid, set()).add("app" if row.get("feature") == "vision" else "web")
    e["est_cost_usd"] = round(
      e["est_cost_usd"] + (row.get("est_cost_usd") or 0), 4
    )
    e["grounding_calls"] += row.get("grounding_calls") or 0
    ts = _iso(row.get("ts"))
    if ts and (e["last_ts"] is None or ts > e["last_ts"]):
      e["last_ts"] = ts
  for uid, e in per.items():
    f = _src.get(uid, set())
    e["source"] = "both" if len(f) > 1 else (next(iter(f)) if f else "")
  act = sorted(
    (e for e in per.values() if e["last_ts"]),
    key=lambda e: e["last_ts"],
    reverse=True,
  )
  idle = [e for e in per.values() if not e["last_ts"]]
  return {"users": act + idle}


@app.post("/admin/grant")
def grant(body: GrantIn, x_admin_key: str = Header(default="")):
  if x_admin_key != ADMIN_KEY:
    raise HTTPException(403, "bad admin key")
  if body.credits <= 0:
    raise HTTPException(400, "credits must be positive")
  return {"uid": body.uid, "credits": _grant_credits(body.uid, body.credits, "topup:admin")}


class CheckoutIn(BaseModel):
  price_id: str


@app.get("/billing/packages")
def packages():
  return {
    "packages": [
      {"price_id": pid, **info} for pid, info in STRIPE_PRICES.items()
    ]
  }


@app.post("/billing/checkout")
def checkout(body: CheckoutIn, authorization: str | None = Header(default=None)):
  claims = _verify(authorization)
  uid = claims["uid"]
  if body.price_id not in STRIPE_PRICES:
    raise HTTPException(400, "unknown price_id")
  if not STRIPE_SECRET_KEY:
    raise HTTPException(500, "stripe not configured")
  stripe.api_key = STRIPE_SECRET_KEY
  info = STRIPE_PRICES[body.price_id]
  try:
    session = stripe.checkout.Session.create(
      mode="payment",
      allowed_payment_method_types=["card", "promptpay"],
      line_items=[{"price": body.price_id, "quantity": 1}],
      metadata={"uid": uid, "credits": info["credits"], "price_id": body.price_id},
      success_url=f"{APP_URL}/?topup=success&thb={info['thb']}",
      cancel_url=f"{APP_URL}/?topup=cancel",
    )
  except Exception as e:
    raise HTTPException(502, f"stripe error: {e}")
  return {"url": session.url}


def _handle_completed_session(sess) -> dict:
  """Grant credits for a checkout.session.completed object (idempotent)."""
  if hasattr(sess, "to_dict"):  # stripe-python resource -> plain dict
    sess = sess.to_dict()
  session_id = sess["id"]
  if _payment_exists(session_id):
    return {"duplicate": True}
  meta = sess.get("metadata") or {}
  uid = meta.get("uid")
  try:
    credits = int(meta.get("credits", 0))
  except (TypeError, ValueError):
    credits = 0
  live = bool(sess.get("livemode", False))
  if sess.get("payment_status") != "paid" or not uid or credits <= 0:
    _record_payment(
      session_id,
      {
        "user_id": uid,
        "provider": "stripe",
        "livemode": live,
        "amount_thb": (sess.get("amount_total") or 0) / 100,
        "credits": 0,
        "status": "failed",
        "reason": "unpaid_or_missing_metadata",
      },
    )
    return {"granted": False}
  balance = _grant_credits(uid, credits, f"topup:stripe:{session_id}")
  _record_payment(
    session_id,
    {
      "user_id": uid,
      "provider": "stripe",
      "livemode": live,
      "amount_thb": (sess.get("amount_total") or 0) / 100,
      "credits": credits,
      "status": "succeeded",
    },
  )
  return {"granted": True, "uid": uid, "credits": credits, "balance": balance}


@app.post("/billing/webhook")
async def billing_webhook(request: Request):
  payload = await request.body()
  sig = request.headers.get("stripe-signature", "")
  if not STRIPE_WEBHOOK_SECRET:
    raise HTTPException(500, "webhook not configured")
  try:
    event = stripe.Webhook.construct_event(payload, sig, STRIPE_WEBHOOK_SECRET)
  except Exception:
    raise HTTPException(400, "bad signature")
  # PromptPay pays asynchronously: succeeded arrives via async_payment_succeeded,
  # failed via async_payment_failed (payment_status != paid -> recorded failed).
  if event["type"] in (
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
  ):
    _handle_completed_session(event["data"]["object"])
  return {"received": True}


def _normalize_question(text: str) -> str:
  return " ".join(text.strip().lower().split())


def _cache_key(normalized: str, lang: str = "th") -> str:
  raw = f"{CACHE_VERSION}:{lang}:{normalized}".encode("utf-8")
  return hashlib.sha256(raw).hexdigest()


def _cache_get(key: str) -> dict | None:
  """Return cached {"answer", "usage"} if fresh, else None. Fails open."""
  try:
    snap = db.collection("answer_cache").document(key).get()
  except Exception:
    return None
  if not snap.exists:
    return None
  data = snap.to_dict() or {}
  if not data.get("answer"):
    return None
  if time.time() - data.get("ts", 0) > CACHE_TTL_S:
    return None
  return data


def _cache_put(key: str, answer: str, usage: dict) -> None:
  try:
    db.collection("answer_cache").document(key).set(
      {"answer": answer, "usage": usage, "ts": time.time()}
    )
  except Exception:
    pass


def _new_acc() -> dict:
  return {"prompt": 0, "cand": 0, "think": 0, "seen": set(), "sources": []}


def _accumulate_usage(event, acc: dict) -> None:
  um = getattr(event, "usage_metadata", None)
  if um is not None:
    acc["prompt"] += getattr(um, "prompt_token_count", 0) or 0
    acc["cand"] += getattr(um, "candidates_token_count", 0) or 0
    acc["think"] += getattr(um, "thoughts_token_count", 0) or 0
  # Billable metric: unique Google Search queries across the run. (Counting
  # events with grounding_metadata is wrong both ways: SSE repeats the same
  # metadata on many partial chunks, while one round can hold many queries.)
  gm = getattr(event, "grounding_metadata", None)
  if gm is not None:
    for q in (getattr(gm, "web_search_queries", None) or []):
      if q:
        acc["seen"].add(q)
    for chunk in (getattr(gm, "grounding_chunks", None) or []):
      # google_search results arrive as .web, url_context reads as
      # .retrieved_context — collect both.
      for part in (
        getattr(chunk, "web", None),
        getattr(chunk, "retrieved_context", None),
      ):
        uri = getattr(part, "uri", None) if part is not None else None
        if not uri or len(acc["sources"]) >= MAX_SOURCES:
          continue
        if all(s[1] != uri for s in acc["sources"]):
          title = getattr(part, "title", None) or uri
          acc["sources"].append((title, uri))


def _event_texts(event) -> list[str]:
  out: list[str] = []
  content = getattr(event, "content", None)
  if content is not None:
    for part in getattr(content, "parts", []) or []:
      if getattr(part, "text", None):
        out.append(part.text)
  return out


def _usage_dict(acc: dict, latency: float, capped: bool = False) -> dict:
  grounding = len(acc["seen"])
  est_cost = (
    acc["prompt"] / 1e6 * IN_PER_1M
    + (acc["cand"] + acc["think"]) / 1e6 * OUT_PER_1M
    + grounding / 1000 * GROUND_PER_1K
  )
  return {
    "prompt_tokens": acc["prompt"],
    "candidates_tokens": acc["cand"],
    "thoughts_tokens": acc["think"],
    "grounding_calls": grounding,
    "latency_s": round(latency, 1),
    "est_cost_usd": round(est_cost, 4),
    "capped": capped,
    "free": False,
  }


def _finalize_answer(answer: str, acc: dict, lang: str = "th") -> str:
  """Strip broken [n] citation markers, append verifiable links + disclaimer."""
  out = re.sub(r"\[[\d,\s]+\]", "", answer)
  out = re.sub(r"\n{3,}", "\n\n", out).strip()
  box = format_verify_box(extract_hs_codes(out), lang)
  if box:
    out += "\n\n" + box
  if acc.get("sources"):
    links = "\n".join(
      f"- [{t.replace('[', '(').replace(']', ')')}]({u})"
      for t, u in acc["sources"]
    )
    out += "\n\n" + SOURCES_HDR[lang] + "\n" + links
  if "Advance Ruling" not in out:
    out += "\n\n" + DISCLAIMER[lang]
  return out


def _is_vague_question(message: str) -> bool:
  """True when the message has no product/question substance to search on.

  Errs toward vague: a free clarification beats a $1 search spiral.
  """
  t = " ".join(message.strip().lower().split())
  if len(t) < 2:
    return True
  if t in _VAGUE_GREETINGS:
    return True
  if any(ch.isdigit() for ch in t):
    return False  # HS codes / amounts are specific
  if len(t) >= 8 and any(m in t for m in _VAGUE_INTERROGATIVE):
    return False  # complete question shape
  core = t
  for tok in sorted(_VAGUE_STRIP, key=len, reverse=True):
    core = core.replace(tok, "")
  core = "".join(ch for ch in core if ch.isalnum())
  if core in _VAGUE_GREETINGS:
    return True
  # Note: Thai above/below vowels and tone marks are not alnum, so a short
  # product word like "เสื้อผ้า" counts as 5. Below that, ask back for free.
  return len(core) < 5


def _log_free_query(uid, sid, message, answer):
  """Log a $0 served query (vague clarification). Never charges. Fails open."""
  try:
    ref, _ = db.collection("usage_logs").add(
      {
        "user_id": uid,
        "ts": firestore.SERVER_TIMESTAMP,
        "session_id": sid,
        "question": message,
        "answer": answer,
        "answer_chars": len(answer),
        "prompt_tokens": 0,
        "candidates_tokens": 0,
        "thoughts_tokens": 0,
        "grounding_calls": 0,
        "latency_s": 0.0,
        "est_cost_usd": 0.0,
        "cached": False,
        "attachment": None,
        "capped": False,
        "free_reason": "vague_clarify",
      }
    )
    return ref.id
  except Exception:
    return ""


def _usage_row(uid, sid, message, answer, usage, attachment, cached=False, extra=None) -> dict:
  """usage_logs row (pure builder so the persisted shape is testable)."""
  row = {
    "user_id": uid,
    "ts": firestore.SERVER_TIMESTAMP,
    "session_id": sid,
    "question": message,
    "answer": answer,
    "answer_chars": len(answer),
    "prompt_tokens": usage["prompt_tokens"],
    "candidates_tokens": usage["candidates_tokens"],
    "thoughts_tokens": usage["thoughts_tokens"],
    "grounding_calls": usage["grounding_calls"],
    "latency_s": usage["latency_s"],
    "est_cost_usd": usage["est_cost_usd"],
    "cached": cached,
    "attachment": attachment,
    "capped": bool(usage.get("capped", False)),
  }
  if extra:
    row.update(extra)
  return row


def _charge_and_log(uid, sid, message, answer, usage, attachment, cached=False, credits=CREDITS_PER_QUERY, reason_prefix="chat", extra=None):
  """Deduct flat-rate credits + write ledger/usage rows.

  Returns (balance, log_id) or None when credits are insufficient (log_id
  links user feedback to this exact Q&A row). VisionAssist passes its
  own credits/reason_prefix/extra.
  """
  usage_ref = db.collection("usage_logs").document()
  ledger_ref = db.collection("credits_ledger").document()

  @firestore.transactional
  def _txn(txn):
    ref = _user_ref(uid)
    snap = ref.get(transaction=txn)
    bal = (snap.to_dict() or {}).get("credits", 0)
    if bal < credits:
      return None
    txn.update(ref, {"credits": bal - credits})
    txn.set(
      ledger_ref,
      {
        "user_id": uid,
        "ts": firestore.SERVER_TIMESTAMP,
        "delta": -credits,
        "reason": f"{reason_prefix}:{usage_ref.id}",
      },
    )
    txn.set(
      usage_ref,
      _usage_row(uid, sid, message, answer, usage, attachment, cached, extra),
    )
    return bal - credits, usage_ref.id

  return _txn(db.transaction())


def _sse(payload_event: str, payload: dict) -> str:
  return f"event: {payload_event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _ensure_session(uid: str, sid: str) -> None:
  try:
    sess = await session_service.get_session(
      app_name=APP_NAME, user_id=uid, session_id=sid
    )
  except Exception:
    sess = None
  if sess is None:
    await session_service.create_session(
      app_name=APP_NAME, user_id=uid, session_id=sid
    )


def _breaker_fallback(message: str, lang: str = "th", file_text: str = "") -> str:
  """Deterministic degradation when the model burns its search budget.

  Vague questions never reach here (the free path filters them first), so
  asking for more details is always wrong — return ITD candidates instead.
  $0, no model call. Never cached (caller clears the cache key).
  """
  cands = format_candidates(message, lang=lang, file_text=file_text)
  if cands:
    return (
      BREAKER_HDR[lang] + "\n\n" + cands + "\n\n" + DISCLAIMER[lang]
    )
  return CAPPED[lang] + "\n\n" + DISCLAIMER[lang]


async def _maybe_enrich(uid, sid, message, answer, acc, lang="th") -> str:
  """Second pass: fill refused rates/permits with base data (no grounding).

  Runs only when the answer refuses numbers it cited codes for; fails open
  to the original answer. Pass-2 tokens accumulate into acc (honest cost).
  """
  if not any(m in answer for m in _REFUSAL_MARKERS):
    return answer
  block = format_lookup_lines(extract_hs_codes(answer))
  if not block:
    return answer
  prompt = (
    f"[คำถาม]\n{message}\n\n[คำตอบเดิม]\n{answer}\n\n"
    "[ข้อมูลพิกัดจากฐาน ITD — คัดลอกตัวเลขตรงตัว]\n" + block
  )
  if lang in _ENRICH_DIRECTIVE:
    prompt += "\n\n" + _ENRICH_DIRECTIVE[lang]
  try:
    sid2 = f"{sid}-enrich"
    await _ensure_session(uid, sid2)
    msg2 = genai_types.Content(
      role="user", parts=[genai_types.Part(text=prompt)]
    )
    texts: list[str] = []
    async for event in enrich_runner.run_async(
      user_id=uid, session_id=sid2, new_message=msg2
    ):
      _accumulate_usage(event, acc)
      if not getattr(event, "partial", False):
        texts.extend(_event_texts(event))
    final = "".join(texts).strip()
    return final if len(final) >= MIN_ANSWER_CHARS else answer
  except Exception:
    return answer


async def _chat_once_payload(uid, sid, msg, cache_key, message, lang="th", file_text=""):
  """Run the agent to completion; returns (raw_answer, usage)."""
  t0 = time.time()
  acc = _new_acc()
  texts: list[str] = []
  capped = False
  async for event in runner.run_async(
    user_id=uid, session_id=sid, new_message=msg, run_config=_STREAM_CONFIG
  ):
    _accumulate_usage(event, acc)
    if not getattr(event, "partial", False):
      texts.extend(_event_texts(event))
    if len(acc["seen"]) >= MAX_GROUNDING_QUERIES:
      capped = True
      break
  latency = time.time() - t0
  answer = "".join(texts)
  if capped and len(answer.strip()) < MIN_ANSWER_CHARS:
    answer = _breaker_fallback(message, lang, file_text)
    cache_key = None  # never cache the fallback
  else:
    answer = await _maybe_enrich(uid, sid, message, answer, acc, lang)
    answer = _finalize_answer(answer, acc, lang)
  usage = _usage_dict(acc, latency, capped)
  if cache_key:
    _cache_put(cache_key, answer, usage)
  return answer, usage


async def _chat_sse_gen(uid, sid, message, msg, attachment, cache_key, lang="th", file_text=""):
  # Immediate sign of life: the model searches official sources before
  # the first token arrives, so tell the client what is happening.
  yield _sse("stage", {"text": STAGE[lang]})
  t0 = time.time()
  acc = _new_acc()
  texts: list[str] = []
  capped = False
  try:
    async for event in runner.run_async(
      user_id=uid, session_id=sid, new_message=msg, run_config=_STREAM_CONFIG
    ):
      _accumulate_usage(event, acc)
      for text in _event_texts(event):
        if getattr(event, "partial", False):
          yield _sse("token", {"text": text})
        else:
          texts.append(text)
      if len(acc["seen"]) >= MAX_GROUNDING_QUERIES:
        capped = True
        break
  except Exception as e:
    yield _sse("error", {"error": str(e)[:200]})
    return
  latency = time.time() - t0
  answer = "".join(texts)
  if capped and len(answer.strip()) < MIN_ANSWER_CHARS:
    answer = _breaker_fallback(message, lang, file_text)
    cache_key = None  # never cache the fallback
  else:
    answer = await _maybe_enrich(uid, sid, message, answer, acc, lang)
    answer = _finalize_answer(answer, acc, lang)
  usage = _usage_dict(acc, latency, capped)
  if cache_key:
    _cache_put(cache_key, answer, usage)
  full = answer + FOOTER[lang]
  charged = _charge_and_log(uid, sid, message, full, usage, attachment)
  if charged is None:
    yield _sse("error", {"error": "insufficient_credits"})
    return
  remaining, log_id = charged
  yield _sse(
    "done",
    {
      "answer": full,
      "session_id": sid,
      "credits_left": remaining,
      "log_id": log_id,
      "usage": usage,
    },
  )


@app.post("/chat")
async def chat(
  message: str = Form(...),
  session_id: str | None = Form(default=None),
  file: UploadFile | None = File(default=None),
  lang: str = Form(default="th"),
  authorization: str | None = Header(default=None),
  accept: str | None = Header(default=None),
):
  claims = _verify(authorization)
  uid = claims["uid"]
  user = _get_or_create_user(uid, claims.get("email"))
  if not user.get("consent_ts"):
    raise HTTPException(403, "consent_required")
  _check_rate(uid)
  if user.get("credits", 0) < CREDITS_PER_QUERY:
    raise HTTPException(402, "insufficient_credits")
  lang = _normalize_lang(lang)

  parts: list = []
  attachment = None
  text = message
  file_text = ""
  if file is not None and file.filename:
    data = await file.read()
    if len(data) > MAX_FILE_MB * 1024 * 1024:
      raise HTTPException(400, f"file too large (max {MAX_FILE_MB}MB)")
    mime = file.content_type or ""
    if mime.startswith("image/"):
      parts.append(genai_types.Part.from_bytes(data=data, mime_type=mime))
      attachment = {
        "name": file.filename,
        "size": len(data),
        "kind": "image",
      }
    else:
      extracted, kind = _extract_text(file.filename, data)
      file_text = extracted
      text = (
        f"[ไฟล์แนบ {file.filename}]\n{extracted}\n\n[คำถาม]\n{message}"
      )
      attachment = {
        "name": file.filename,
        "size": len(data),
        "kind": kind,
      }
  # Attachment runs used to skip retrieval entirely, so the model grounded
  # blindly on file-only questions (fixture xlsx spirals). file_text feeds
  # Thai-keyword phases only (no digit/EN mining — prices and company names).
  # Supplier files often carry foreign HS codes the model would headline
  # as the Thai answer — ban fakes with a deterministic per-code verdict.
  verdicts = attachment_code_verdicts(file_text) if file_text else ""
  question_text = text

  def _build_msg(hints=()):
    ctx = retrieve_context(message, file_text=file_text, hint_codes=hints)
    if verdicts:
      ctx = f"{ctx}\n\n{verdicts}" if ctx else verdicts
    body = question_text
    if ctx:
      body = ctx + "\n\n" + (
        body if attachment is not None else "[คำถาม]\n" + body
      )
    directive = _LANG_DIRECTIVE.get(lang)
    if directive:
      body = directive + "\n\n" + body
    return ctx, genai_types.Content(
      role="user", parts=parts + [genai_types.Part(text=body)]
    )

  tctx, msg = _build_msg()

  sid = session_id or f"web-{uuid.uuid4().hex[:12]}"
  await _ensure_session(uid, sid)

  wants_sse = bool(accept and "text/event-stream" in accept)

  # Free path: vague questions get a template clarification (no model call,
  # no charge). Before cache: never serve a paid spiral answer for these.
  # A text-file attachment only exempts a vague question when the file
  # yields usable context (retrieval lines or code verdicts) — a 2-word
  # question + a foreign-language sheet otherwise burns ~$1 of grounding
  # and ends in the generic capped fallback. Images always run (vision).
  if _is_vague_question(message) and (
    attachment is None
    or (attachment.get("kind") != "image" and not tctx)
  ):
    full = CLARIFY[lang] + FOOTER[lang]
    usage = {
      "prompt_tokens": 0,
      "candidates_tokens": 0,
      "thoughts_tokens": 0,
      "grounding_calls": 0,
      "latency_s": 0.0,
      "est_cost_usd": 0.0,
      "cached": False,
      "free": True,
      "capped": False,
    }
    log_id = _log_free_query(uid, sid, message, full)
    payload = {
      "answer": full,
      "session_id": sid,
      "credits_left": user.get("credits", 0),
      "log_id": log_id,
      "usage": usage,
    }
    if wants_sse:

      async def _free_only():
        yield _sse("done", payload)

      return StreamingResponse(_free_only(), media_type="text/event-stream")
    return payload

  # Instant path: text-only repeats are served from cache (still charged).
  # Keyed on the raw message + lang: retrieval context is deterministic
  # per message, but the answer language is not.
  cache_key = (
    _cache_key(_normalize_question(message), lang)
    if attachment is None
    else None
  )
  if cache_key:
    hit = _cache_get(cache_key)
    if hit is not None:
      full = hit["answer"] + FOOTER[lang]
      usage = {
        "prompt_tokens": 0,
        "candidates_tokens": 0,
        "thoughts_tokens": 0,
        "grounding_calls": 0,
        "latency_s": 0.0,
        "est_cost_usd": 0.0,
        "cached": True,
        "free": False,
        "capped": False,
      }
      charged = _charge_and_log(
        uid, sid, message, full, usage, attachment, cached=True
      )
      if charged is None:
        raise HTTPException(402, "insufficient_credits")
      remaining, log_id = charged
      payload = {
        "answer": full,
        "session_id": sid,
        "credits_left": remaining,
        "log_id": log_id,
        "usage": usage,
      }
      if wants_sse:

        async def _done_only():
          yield _sse("done", payload)

        return StreamingResponse(_done_only(), media_type="text/event-stream")
      return payload

  # Paid model run ahead: let a fast model name the product's HS families
  # so retrieval reaches goods the lexicon does not know (hs_proposer.py).
  # Proposals are checked against the base; on any failure nothing changes.
  hints = await propose_hs(message, file_text)
  if hints:
    tctx, msg = _build_msg(tuple(hints))

  if wants_sse:
    return StreamingResponse(
      _chat_sse_gen(uid, sid, message, msg, attachment, cache_key, lang, file_text),
      media_type="text/event-stream",
      headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

  raw, usage = await _chat_once_payload(uid, sid, msg, cache_key, message, lang, file_text)
  full = raw + FOOTER[lang]
  charged = _charge_and_log(uid, sid, message, full, usage, attachment)
  if charged is None:
    raise HTTPException(402, "insufficient_credits")
  remaining, log_id = charged

  return {
    "answer": full,
    "session_id": sid,
    "credits_left": remaining,
    "log_id": log_id,
    "usage": usage,
  }


# VisionAssist lives in its own module (imported last so vision can reuse
# the helpers above; mount() defers its own main import, so order is safe).
from gateway.vision import mount as _mount_vision

_mount_vision(app)

from gateway.play_billing import mount as _mount_play

_mount_play(app)
