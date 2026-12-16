"""Static checks for the marketing site (served via GitHub Pages)."""
from pathlib import Path

SITE_INDEX = Path(__file__).resolve().parent / "index.html"


def test_contact_email_present():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert "mailto:yaw2558@gmail.com" in html


def test_lang_toggle_present():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert 'id="langbtn"' in html
  assert "data-i18n=" in html
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert "tc-lang" in js  # localStorage persistence key
  assert "Frequently asked questions" in js  # EN strings embedded


def test_chinese_present():
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert "常见问题" in js  # ZH strings embedded
  assert "nextLang" in js  # 3-way toggle


def test_homepage_links_blog():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert html.count('href="blog/"') >= 2  # top nav + footer
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert 'nav_blog: "Blog"' in js
  assert 'nav_blog: "博客"' in js


ARTICLES = [
  "hs-code-lookup-guide.html",
  "import-duty-guide.html",
  "form-e-guide.html",
  "rcep-vs-acfta.html",
  "advance-ruling-guide.html",
  "bluetooth-speaker-hs-code.html",
  "power-bank-hs-code.html",
]


def test_blog_index_lists_articles():
  html = (SITE_INDEX.parent / "blog" / "index.html").read_text(
    encoding="utf-8"
  )
  assert "<h1>บทความ</h1>" in html
  for slug in ARTICLES:
    assert slug in html
  assert "gateway-1008099094873.asia-southeast1.run.app" in html  # CTA
  assert "mailto:yaw2558@gmail.com" in html
  assert "../styles.css" in html  # shared brand stylesheet


def test_article_seo_and_cta():
  for slug in ARTICLES:
    html = (SITE_INDEX.parent / "blog" / slug).read_text(encoding="utf-8")
    assert "<h1>" in html, slug
    assert '<meta name="description"' in html, slug
    assert 'property="og:type" content="article"' in html, slug
    assert "application/ld+json" in html, slug  # Article schema
    assert "gateway-1008099094873.asia-southeast1.run.app" in html, slug  # CTA
    assert "<details" in html, slug  # FAQ accordions
    assert "../styles.css" in html, slug
  first = (SITE_INDEX.parent / "blog" / ARTICLES[0]).read_text(
    encoding="utf-8"
  )
  assert "HS Code" in first
  assert "customs.go.th" in first  # official-source link


def test_sitemap_lists_all_pages():
  xml = (SITE_INDEX.parent / "sitemap.xml").read_text(encoding="utf-8")
  assert "<urlset" in xml
  assert "Weerayuth/</loc>" in xml  # homepage
  assert "Weerayuth/blog/</loc>" in xml  # blog index
  for slug in ARTICLES:
    assert f"blog/{slug}</loc>" in xml


def test_robots_allows_and_points_to_sitemap():
  txt = (SITE_INDEX.parent / "robots.txt").read_text(encoding="utf-8")
  assert "User-agent: *" in txt
  assert "Allow: /" in txt
  assert "sitemap.xml" in txt.lower()


def test_search_console_verification_file():
  txt = (SITE_INDEX.parent / "google7afe2f2864abf11a.html").read_text(
    encoding="utf-8"
  )
  assert "google-site-verification: google7afe2f2864abf11a.html" in txt


def test_visionassist_privacy_page():
  html = (SITE_INDEX.parent / "visionassist-privacy.html").read_text(
    encoding="utf-8"
  )
  assert "<h1>นโยบายความเป็นส่วนตัว" in html  # Thai section
  assert "Privacy Policy" in html  # English section
  assert "ไม่เก็บไฟล์รูปไว้" in html  # photos not stored
  assert "ไม่ส่งพิกัดขึ้นเซิร์ฟเวอร์" in html  # location on-device
  assert "mailto:yaw2558@gmail.com" in html  # contact
  xml = (SITE_INDEX.parent / "sitemap.xml").read_text(encoding="utf-8")
  assert "visionassist-privacy.html</loc>" in xml


def test_homepage_links_privacy():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert 'href="visionassist-privacy.html"' in html  # footer link
  assert 'data-i18n="foot_privacy"' in html
  assert "นโยบายความเป็นส่วนตัว VisionAssist" in html  # TH default
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert 'foot_privacy: "VisionAssist Privacy Policy"' in js
  assert 'foot_privacy: "VisionAssist 隐私政策"' in js


def test_visionassist_delete_page():
  html = (SITE_INDEX.parent / "visionassist-delete.html").read_text(
    encoding="utf-8"
  )
  assert "ขอลบข้อมูล VisionAssist" in html  # Thai steps
  assert "data deletion request" in html  # English steps
  assert "30 วัน" in html  # retention promise
  assert "mailto:yaw2558@gmail.com" in html
  xml = (SITE_INDEX.parent / "sitemap.xml").read_text(encoding="utf-8")
  assert "visionassist-delete.html</loc>" in xml


def test_homepage_links_web_privacy():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert 'href="https://gateway-1008099094873.asia-southeast1.run.app/privacy"' in html
  assert 'data-i18n="foot_privacy_web"' in html
  assert ">นโยบายความเป็นส่วนตัว</a>" in html  # TH default
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert 'foot_privacy_web: "Privacy Policy"' in js
  assert 'foot_privacy_web: "隐私政策"' in js


def test_thaicustoms_privacy_page():
  html = (SITE_INDEX.parent / "thaicustoms-privacy.html").read_text(
    encoding="utf-8"
  )
  assert "<h1>นโยบายความเป็นส่วนตัว" in html  # Thai section
  assert "Privacy Policy" in html  # English section
  assert "ไม่เก็บเนื้อหาไฟล์" in html  # attachments processed in memory
  assert "Google Play" in html  # in-app billing disclosure
  assert "mailto:yaw2558@gmail.com" in html  # contact
  xml = (SITE_INDEX.parent / "sitemap.xml").read_text(encoding="utf-8")
  assert "thaicustoms-privacy.html</loc>" in xml


def test_thaicustoms_delete_page():
  html = (SITE_INDEX.parent / "thaicustoms-delete.html").read_text(
    encoding="utf-8"
  )
  assert "ขอลบข้อมูล ThaiCustoms" in html  # Thai steps
  assert "data deletion request" in html  # English steps
  assert "30 วัน" in html  # retention promise
  assert "mailto:yaw2558@gmail.com" in html
  xml = (SITE_INDEX.parent / "sitemap.xml").read_text(encoding="utf-8")
  assert "thaicustoms-delete.html</loc>" in xml


def test_homepage_links_thaicustoms_app_privacy():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert 'href="thaicustoms-privacy.html"' in html  # footer link
  assert 'data-i18n="foot_privacy_tcapp"' in html
  assert "นโยบายความเป็นส่วนตัว ThaiCustoms (แอพ)" in html  # TH default
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert 'foot_privacy_tcapp: "ThaiCustoms App Privacy Policy"' in js
  assert 'foot_privacy_tcapp: "ThaiCustoms 应用隐私政策"' in js


def test_homepage_unofficial_notice():
  html = SITE_INDEX.read_text(encoding="utf-8")
  assert 'data-i18n-html="notice_unofficial"' in html
  assert "ไม่ใช่แอปทางการของกรมศุลกากร" in html  # TH default
  assert 'href="https://www.customs.go.th"' in html  # official source
  js = (SITE_INDEX.parent / "script.js").read_text(encoding="utf-8")
  assert "not an official app of the Thai Customs Department" in js
  assert "非泰国海关官方应用" in js
