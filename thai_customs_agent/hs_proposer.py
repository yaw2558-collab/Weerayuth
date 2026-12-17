"""Model-proposed HS families for retrieval (recall beyond the lexicon).

The lexicon (lexicon.py) only knows the words it lists. Measured on a fresh
set of 102 real-style questions written after it (2026-12-18), retrieval put
a right family in the context for only 65; long, everyday phrasing ("ขาตั้ง
โน้ตบุ๊ก", "ผ้าคลุมรถยนต์", "ปูอัด") either matched nothing or matched the
wrong noun. A small fast model knows the HS structure at the 6-digit level
for almost any product, so it proposes families and the tariff base turns
them into real 8-digit lines. The model never supplies a final code or a
rate: proposals that are not real HS2022 subheadings in the ITD base are
dropped, and the answering model still chooses among real lines.

Fail-safe: any error, timeout or empty answer returns [] and retrieval runs
exactly as before. Disable with HS_PROPOSER=0.
"""

import asyncio
import json
import os
import re
from collections import OrderedDict

from .tariff_tools import known_subheading

_MODEL = os.environ.get("HS_PROPOSER_MODEL", "gemini-2.5-flash")
_TIMEOUT_S = float(os.environ.get("HS_PROPOSER_TIMEOUT_S", "8"))
_MAX = 4
_CACHE_MAX = 512
_cache: "OrderedDict[str, list[str]]" = OrderedDict()
_client = None

_PROMPT = (
  "You classify goods in the Harmonized System (HS 2022, WCO). Read the "
  "importer's question (Thai, English or Chinese) and name the product "
  "being imported. Thai puts the head noun first: 'ขาตั้งโน้ตบุ๊ก' is a "
  "stand (for a laptop), 'เคสโทรศัพท์' is a case, not a phone. Apply the "
  "General Interpretative Rules. Return up to 4 candidate 6-digit HS 2022 "
  "subheadings, most likely first. Give two or more only when the facts "
  "in the question genuinely leave the choice open (material, use, "
  "power). Digits only, no dots. If the text names no product, return an "
  "empty list.\n\nQuestion:\n"
)

_SCHEMA = {
  "type": "OBJECT",
  "properties": {
    "product": {"type": "STRING"},
    "hs6": {"type": "ARRAY", "items": {"type": "STRING"}},
  },
  "required": ["hs6"],
}


def enabled() -> bool:
  return os.environ.get("HS_PROPOSER", "1") != "0"


def _get_client():
  global _client
  if _client is None:
    from google.genai import Client

    _client = Client(vertexai=True, location="global")
  return _client


def parse_codes(payload: str) -> list[str]:
  """Real HS2022 6-digit subheadings from the model's JSON, in order."""
  try:
    data = json.loads(payload or "{}")
  except ValueError:
    return []
  raw = data.get("hs6") if isinstance(data, dict) else None
  if not isinstance(raw, list):
    return []
  out: list[str] = []
  for item in raw:
    digits = re.sub(r"\D", "", str(item))[:6]
    if len(digits) == 6 and digits not in out and known_subheading(digits):
      out.append(digits)
    if len(out) >= _MAX:
      break
  return out


async def _ask_model(text: str) -> str:
  from google.genai import types

  resp = await _get_client().aio.models.generate_content(
    model=_MODEL,
    contents=_PROMPT + text,
    config=types.GenerateContentConfig(
      temperature=0,
      max_output_tokens=256,
      response_mime_type="application/json",
      response_schema=_SCHEMA,
      thinking_config=types.ThinkingConfig(thinking_budget=0),
    ),
  )
  return resp.text or ""


async def propose_hs(message: str, file_text: str = "") -> list[str]:
  """Up to 4 real 6-digit HS families for the product in the question."""
  if not enabled():
    return []
  text = (message or "").strip()
  if file_text:
    text = f"{text}\n\n[attached file excerpt]\n{file_text[:1500]}"
  if len(text) < 2:
    return []
  key = text[:2000]
  if key in _cache:
    _cache.move_to_end(key)
    return list(_cache[key])
  try:
    payload = await asyncio.wait_for(_ask_model(key), timeout=_TIMEOUT_S)
  except Exception:  # timeout, quota, auth, network: retrieval goes on alone
    return []
  codes = parse_codes(payload)
  _cache[key] = codes
  if len(_cache) > _CACHE_MAX:
    _cache.popitem(last=False)
  return list(codes)
