"""Frontend regression tests for the served index.html.

Leading/trailing spaces in the email box (mobile autocomplete, copy-paste)
make Firebase reject signup/login with auth/invalid-email, so the page must
trim the email before calling Firebase Auth.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

import gateway.main as main

client = TestClient(main.app)


def _index_html():
  r = client.get("/")
  assert r.status_code == 200
  return r.text


def test_email_auth_trims_email():
  html = _index_html()
  assert "email.value.trim()" in html
  assert "signInWithEmailAndPassword(email.value" not in html
  assert "createUserWithEmailAndPassword(email.value" not in html


def test_google_tag_present():
  html = _index_html()
  assert "googletagmanager.com/gtag/js?id=AW-955537182" in html
  assert "gtag('config','AW-955537182')" in html


def test_signup_conversion_events():
  html = _index_html()
  assert html.count("AW-955537182/h2sSCOXF4JYdEJ6u0ccD") == 2  # email + google
  assert "isNewUser" in html  # google login fires only for new users


def test_purchase_conversion_reads_thb_param():
  html = _index_html()
  assert "AW-955537182/nLmRCITz35YdEJ6u0ccD" in html
  assert "p.get('thb')" in html


def test_chat_uses_sse_streaming():
  html = _index_html()
  assert "Accept:'text/event-stream'" in html
  assert "getReader" in html
  assert "event:done" not in html  # events parsed, not hardcoded


def test_promptpay_mentioned():
  html = _index_html()
  assert html.count("PromptPay") >= 2  # topup sub + how-to steps


def test_contact_email_present():
  html = _index_html()
  assert "mailto:yaw2558@gmail.com" in html


def test_chat_markdown_linkifies_mailto():
  html = _index_html()
  assert "|mailto:)" in html  # md() link regex accepts mailto: (AI answer footer)


def test_lang_toggle_present():
  html = _index_html()
  assert 'id="langbtn"' in html
  assert "data-i18n=" in html
  assert "tc-lang" in html  # localStorage persistence key
  assert "Thai Customs Adviser" in html  # EN strings embedded


def test_chinese_present():
  html = _index_html()
  assert "泰国海关顾问" in html  # ZH strings embedded
  assert "nextLang" in html  # 3-way toggle


def test_chat_sends_ui_language():
  html = _index_html()
  assert "f.append('lang',lang())" in html  # AI answers follow tc-lang


def test_history_card_present():
  html = _index_html()
  assert 'id="histcard"' in html
  assert 'id="histlist"' in html
  assert "loadHistory()" in html
  assert "histCache" in html  # clicked items render from cache, no refetch
  assert "hist_t" in html and "hist_empty" in html  # i18n keys


def test_feedback_buttons_present():
  html = _index_html()
  assert "sendVote" in html and "sendDown" in html
  assert "/feedback" in html
  assert "correct_hs" in html
  assert "fb_thanks" in html and "fb_hs_ph" in html  # i18n keys
  assert "dataset.logId" in html  # fresh answers link to their log row


def test_privacy_page_served():
  r = client.get("/privacy")
  assert r.status_code == 200
  assert "นโยบายความเป็นส่วนตัว" in r.text  # Thai section
  assert "Privacy Policy" in r.text  # English section
  assert "mailto:yaw2558@gmail.com" in r.text  # contact
  assert "Stripe" in r.text  # payments via Stripe, no card storage
  assert "asia-southeast1" in r.text  # storage region


def test_index_links_privacy_policy():
  html = _index_html()
  assert html.count('href="/privacy"') == 2  # footer + consent box
  assert html.count('data-i18n="privacy_link"') == 2
  assert "EN.privacy_link='Privacy policy'" in html
  assert "ZH.privacy_link='隐私政策'" in html


def test_signed_out_welcome_explains_service():
  # Signed-out visitors used to see an empty main column with only the
  # login card; the welcome block says what the service does.
  html = _index_html()
  assert 'id="welcome"' in html
  assert "ITD HS2022" in html
  assert "goLogin()" in html
  assert "getElementById('welcome').style.display=on?'none':'block'" in html
  for key in ("wel_t", "wel_1", "wel_2", "wel_3", "wel_cta"):
    assert f"EN.{key}=" in html and f"ZH.{key}=" in html, key


def test_markdown_renders_tables_and_hs_codes():
  # Answers often come as markdown tables (code | description | rate).
  html = _index_html()
  assert "function mdTable(" in html
  assert '<div class="tbl"><table>' in html
  assert 'class="hs"' in html  # HS codes highlighted in answers
  assert ".tbl{overflow-x:auto" in html  # wide tables scroll on phones


def test_mobile_layout_rules():
  html = _index_html()
  assert "@media (max-width:560px)" in html
  assert "env(safe-area-inset-bottom)" in html
  assert 'for="msg"' in html  # the question box has a label
