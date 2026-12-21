"""Google Ads offline conversions for Google Play credit purchases.

Why: the Google tag on the web counts sign-ups and Stripe top-ups, but credit
packs bought inside the Android app (Play Billing) never reach Google Ads.
The server already verifies every Play purchase (payments/{orderId},
provider "play"), so it can report them as offline click conversions.

How:
  1. The web app saves the ad click id (gclid) from the landing URL and
     posts it once after sign-in:  POST /ads/click {"gclid": "..."}
     -> users/{uid}.gclid + gclid_ts (latest click wins).
  2. GET /admin/ads/play-conversions.csv (X-Admin-Key) lists live Play
     purchases by users whose saved click is at most 90 days older than the
     purchase, in Google Ads' "conversions from clicks" columns. Upload it in
     Google Ads (Goals > Conversions > Uploads, or a Data Manager Google
     Sheets connection). Order ID = Play orderId, so re-uploading the same
     rows does not double count.

Web Stripe top-ups are left out on purpose: the Google tag already counts
them (conversion label nLmRCITz35YdEJ6u0ccD).

Config: ADS_PLAY_CONVERSION_NAME env = the exact name of the Google Ads
conversion action (default "ThaiCustoms Play purchase").
"""

import csv
import io
import os
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

CLICK_WINDOW_DAYS = 90  # Google Ads max click-through window
BANGKOK = timezone(timedelta(hours=7))
GCLID_RE = re.compile(r"^[A-Za-z0-9_\-]{10,200}$")
CSV_HEADER = [
  "Google Click ID",
  "Conversion Name",
  "Conversion Time",
  "Conversion Value",
  "Conversion Currency",
  "Order ID",
]

router = APIRouter()

_main = None  # gateway.main, set by mount()


class ClickIn(BaseModel):
  gclid: str


def mount(app) -> None:
  """Attach the ads router (call once, from gateway.main)."""
  global _main
  if _main is not None:
    return
  from gateway import main as main_mod
  _main = main_mod
  app.include_router(router)


def conversion_name() -> str:
  return os.environ.get("ADS_PLAY_CONVERSION_NAME", "ThaiCustoms Play purchase")


def _save_click(uid: str, gclid: str) -> None:
  """Store the latest ad click on the user doc. Tests patch this seam."""
  from firebase_admin import firestore

  _main._user_ref(uid).set(
    {"gclid": gclid, "gclid_ts": firestore.SERVER_TIMESTAMP}, merge=True
  )


def _load() -> tuple[list[tuple[str, dict]], dict[str, dict]]:
  """(payments items, users by uid). Tests patch this seam."""
  payments = _main._collection_items("payments")
  users = dict(_main._collection_items("users"))
  return payments, users


def _as_utc(v):
  if not isinstance(v, datetime):
    return None
  return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def play_conversion_rows(
  payments: list[tuple[str, dict]],
  users: dict[str, dict],
  now: datetime,
  days: int = CLICK_WINDOW_DAYS,
  name: str | None = None,
) -> list[list[str]]:
  """Rows (CSV_HEADER order) for live Play purchases that follow an ad click."""
  name = name or conversion_name()
  since = now - timedelta(days=days)
  rows = []
  for order_id, p in payments:
    if p.get("provider") != "play" or p.get("status") != "succeeded":
      continue
    if not p.get("livemode"):  # license-tester sandbox purchases
      continue
    paid = _as_utc(p.get("ts"))
    if paid is None or paid < since or paid > now:
      continue
    u = users.get(str(p.get("user_id", ""))) or {}
    gclid = u.get("gclid")
    clicked = _as_utc(u.get("gclid_ts"))
    if not gclid or clicked is None:
      continue
    if clicked > paid or paid - clicked > timedelta(days=CLICK_WINDOW_DAYS):
      continue
    rows.append(
      [
        gclid,
        name,
        paid.astimezone(BANGKOK).strftime("%Y-%m-%d %H:%M:%S+0700"),
        f"{float(p.get('amount_thb', 0)):.2f}",
        "THB",
        order_id,
      ]
    )
  rows.sort(key=lambda r: r[2])
  return rows


@router.post("/ads/click")
def ads_click(body: ClickIn, authorization: str | None = Header(default=None)):
  claims = _main._verify(authorization)
  gclid = body.gclid.strip()
  if not GCLID_RE.match(gclid):
    raise HTTPException(400, "bad gclid")
  _save_click(claims["uid"], gclid)
  return {"ok": True}


@router.get("/admin/ads/play-conversions.csv")
def play_conversions_csv(
  x_admin_key: str = Header(default=""), days: int = CLICK_WINDOW_DAYS
):
  if x_admin_key != _main.ADMIN_KEY:
    raise HTTPException(403, "bad admin key")
  days = max(1, min(days, CLICK_WINDOW_DAYS))
  payments, users = _load()
  rows = play_conversion_rows(payments, users, datetime.now(timezone.utc), days)
  buf = io.StringIO()
  w = csv.writer(buf, lineterminator="\n")
  w.writerow(CSV_HEADER)
  w.writerows(rows)
  return Response(
    buf.getvalue(),
    media_type="text/csv; charset=utf-8",
    headers={
      "Content-Disposition": 'attachment; filename="play-conversions.csv"'
    },
  )
