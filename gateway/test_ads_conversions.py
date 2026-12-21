"""Google Ads offline conversions for Play purchases.

Firestore is faked at the ads_conversions._save_click / _load seams.
Run from thai-customs/: ..\\.venv\\Scripts\\python -m pytest gateway/test_ads_conversions.py
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

import gateway.ads_conversions as ads
import gateway.main as main

client = TestClient(main.app)
AUTH = {"Authorization": "Bearer [REDACTED]"}
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)
GCLID = "Cj0KCQiA_test-gclid_123"


def _pay(days_ago, **over):
  p = {"user_id": "u1", "provider": "play", "status": "succeeded",
       "livemode": True, "amount_thb": 450, "credits": 500,
       "ts": NOW - timedelta(days=days_ago)}
  p.update(over)
  return p


def _users(click_days_ago=10, gclid=GCLID):
  return {"u1": {"gclid": gclid, "gclid_ts": NOW - timedelta(days=click_days_ago)}}


def test_row_for_play_purchase_after_click():
  rows = ads.play_conversion_rows([("GPA.1", _pay(2))], _users(), NOW, name="Buy")
  assert rows == [[GCLID, "Buy", "2026-12-19 10:00:00+0700", "450.00", "THB", "GPA.1"]]


def test_skips_stripe_failed_sandbox_and_no_click():
  pays = [
    ("cs_1", _pay(1, provider="stripe")),   # web: Google tag counts it
    ("GPA.2", _pay(1, status="failed")),
    ("GPA.3", _pay(1, livemode=False)),     # license tester
    ("GPA.4", _pay(1, user_id="nobody")),   # no saved click
  ]
  assert ads.play_conversion_rows(pays, _users(), NOW) == []


def test_click_must_precede_purchase_within_90_days():
  assert ads.play_conversion_rows([("GPA.5", _pay(5))], _users(click_days_ago=1), NOW) == []
  assert ads.play_conversion_rows([("GPA.6", _pay(1))], _users(click_days_ago=95), NOW) == []
  assert len(ads.play_conversion_rows([("GPA.7", _pay(1))], _users(click_days_ago=89), NOW)) == 1


def test_days_limits_purchase_age():
  pays = [("GPA.8", _pay(20)), ("GPA.9", _pay(3))]
  rows = ads.play_conversion_rows(pays, _users(click_days_ago=30), NOW, days=7)
  assert [r[5] for r in rows] == ["GPA.9"]


def test_naive_timestamps_read_as_utc():
  p = _pay(2)
  p["ts"] = p["ts"].replace(tzinfo=None)
  u = _users()
  u["u1"]["gclid_ts"] = u["u1"]["gclid_ts"].replace(tzinfo=None)
  assert len(ads.play_conversion_rows([("GPA.10", p)], u, NOW)) == 1


def test_click_requires_auth():
  r = client.post("/ads/click", json={"gclid": GCLID})
  assert r.status_code == 401


def test_click_saves_gclid(monkeypatch):
  saved = []
  monkeypatch.setattr(main, "_verify", lambda auth: {"uid": "u1"})
  monkeypatch.setattr(ads, "_save_click", lambda uid, g: saved.append((uid, g)))
  r = client.post("/ads/click", json={"gclid": " " + GCLID + " "}, headers=AUTH)
  assert r.status_code == 200
  assert saved == [("u1", GCLID)]


def test_click_rejects_bad_gclid(monkeypatch):
  monkeypatch.setattr(main, "_verify", lambda auth: {"uid": "u1"})
  monkeypatch.setattr(ads, "_save_click", lambda uid, g: None)
  r = client.post("/ads/click", json={"gclid": "<script>"}, headers=AUTH)
  assert r.status_code == 400


def test_csv_needs_admin_key():
  r = client.get("/admin/ads/play-conversions.csv", headers={"x-admin-key": "wrong"})
  assert r.status_code == 403


def test_csv_download(monkeypatch):
  recent = datetime.now(timezone.utc) - timedelta(days=1)
  monkeypatch.setattr(ads, "_load", lambda: (
    [("GPA.11", _pay(0, ts=recent)), ("cs_9", _pay(0, ts=recent, provider="stripe"))],
    {"u1": {"gclid": GCLID, "gclid_ts": recent - timedelta(hours=2)}},
  ))
  r = client.get("/admin/ads/play-conversions.csv",
                 headers={"x-admin-key": main.ADMIN_KEY})
  assert r.status_code == 200
  assert r.headers["content-type"].startswith("text/csv")
  lines = r.text.strip().split("\n")
  assert lines[0] == ",".join(ads.CSV_HEADER)
  assert len(lines) == 2 and lines[1].startswith(GCLID + ",ThaiCustoms Play purchase,")
  assert lines[1].endswith(",450.00,THB,GPA.11")


def test_web_app_sends_saved_gclid():
  html = client.get("/").text
  assert "tc_gclid" in html
  assert "'/ads/click'" in html
