"""Local tariff-book tools: exact rates from the official ITD master files.

Free (no model/search cost) and deterministic. The agent must consult these
before quoting any duty rate, so numbers come from the tariff book — not blogs.
Data: tariff_data/tariff_slim.json (see SOURCE.md for provenance).
"""

import json
import re
from functools import lru_cache
from pathlib import Path

from .lexicon import GENERIC as _LEX_GENERIC
from .lexicon import LEXICON as _LEXICON
from .lexicon import NOT_PRODUCT as _NOT_PRODUCT

_DATA = Path(__file__).parent / "tariff_data" / "tariff_slim.json"
_EN_TITLES = Path(__file__).parent / "tariff_data" / "hs2022_en.json"
_MAX_HITS = 20

_HS_RE = re.compile(r"\b(\d{4})\s?\.?\s?(\d{2})(?:\s?\.?\s?(\d{2}))?\b")
_HS_FINDER = re.compile(r"\b\d{4}\.\d{2}(?:\.\d{2})?\b")

# Thai has no word boundaries, so scan messages for these product words.
_TH_KEYWORDS = (
  "ลำโพง", "หูฟัง", "ไมโครโฟน", "กาแฟ", "โกโก้", "น้ำตาล", "ข้าว",
  "รองเท้า", "ผ้าใบ", "เสื้อยืด", "เสื้อ", "กางเกงยีนส์", "กางเกง", "ยีนส์",
  "กระเป๋า", "นาฬิกา", "แว่นตา", "แว่น", "หมวก", "ถุงเท้า", "ชุดชั้นใน",
  "สมาร์ทโฟน", "โทรศัพท์", "มือถือ", "แท็บเล็ต", "โน้ตบุ๊ก", "คอมพิวเตอร์",
  "เมาส์", "คีย์บอร์ด", "โทรทัศน์", "ทีวี", "ตู้เย็น", "เครื่องปรับอากาศ",
  "แอร์", "พัดลม", "หม้อหุงข้าว", "ไมโครเวฟ", "เครื่องซักผ้า", "ของเล่น",
  "ตุ๊กตา", "จักรยาน", "มอเตอร์ไซค์", "รถยนต์", "ยางรถ", "แบตเตอรี่",
  "ถ่าน", "หลอดไฟ", "โคมไฟ", "เครื่องสำอาง", "ลิปสติก", "ครีม", "แชมพู",
  "สบู่", "ยาสีฟัน", "วิตามิน", "อาหารเสริม", "ช็อกโกแลต", "ขนม", "บะหมี่",
  "น้ำมัน", "ปุ๋ย", "เมล็ด", "ผลไม้", "ทุเรียน", "หน้ากาก", "เครื่องมือ",
  "สว่าน", "กุญแจ", "กระดาษ", "ปากกา", "เฟอร์นิเจอร์", "เก้าอี้", "โต๊ะ",
  "เตียง", "พรม", "ม่าน", "มีด", "ชา", "ยา", "นม",
  # Process / state / material words: sub-line descriptions often name only
  # these (e.g. "บด" for 0901.21.20), with the product word on the parent line.
  # (ผ้า/ยาง/ไม้/แก้ว dropped: too generic, only add noise.)
  "คั่ว", "บด", "อบ", "ทอด", "แห้ง", "สด", "แช่แข็ง", "แช่เย็น", "กระป๋อง",
  "ผง", "เม็ด", "แผ่น", "ม้วน", "ทอ", "ถัก", "เย็บ", "สำเร็จรูป", "ชิ้นส่วน",
  "อะไหล่", "มือสอง", "พลาสติก", "เหล็ก", "อลูมิเนียม", "ทองแดง",
  "เซรามิก", "หนัง",
  # Machinery / industrial goods (Ch 84-85 recall): without these, parts
  # questions drown in EN-substring noise and the model invents codes.
  # Specific-before-generic is enforced by the longest-first sort below.
  "เซมิคอนดักเตอร์", "เครื่อง",
  # Comms / fiber optics (Ch 8517 recall): transceiver questions pulled
  # pure noise (even shrimp) with zero Ch 85 lines, so the model clung to
  # the attachment's foreign code.
  "รับส่ง", "ใยแก้ว",
  # P0-1 recall gaps (golden test): each has a _HEADING_MAP entry below.
  "ร่ม", "กระติก", "เต็นท์", "ผ้าอ้อม", "แปรงสีฟัน", "ยาสีฟัน",
  "เครื่องปั่น", "เครื่องฟอกอากาศ", "หนังสือ", "น้ำหอม", "ไดร์เป่าผม",
  "ครีมอาบน้ำ",
)

# Longest-first so specific phrases outrank the generic words they contain
# (เครื่องปั่น > เครื่อง, ยาสีฟัน > ยา, ครีมอาบน้ำ > ครีม) in the family-pull
# quota. Stable sort keeps the hand-tuned relative order among equals.
_TH_KEYWORDS = tuple(sorted(_TH_KEYWORDS, key=len, reverse=True))

# Alias -> canonical keyword (canonical must be in _TH_KEYWORDS): user words
# that never appear in the tariff book (brands-as-generic, colloquial names).
# _collect expands these into the scan so one map entry covers all spellings.
_SYNONYMS = {
  "ไอโฟน": "สมาร์ทโฟน",
  "ไอแพด": "แท็บเล็ต",
  "มาม่า": "บะหมี่",
  "รถเก๋ง": "รถยนต์",
  "รถกระบะ": "รถยนต์",
  "บิ๊กไบค์": "มอเตอร์ไซค์",
  "สกู๊ตเตอร์": "มอเตอร์ไซค์",
  "ตู้แช่": "ตู้เย็น",
  "พาวเวอร์แบงก์": "แบตเตอรี่",
  "ยาสระผม": "แชมพู",
  "ตัวต่อ": "ของเล่น",
}

_EN_STOP = frozenset(
  "what how much many why when where which that this with from your you "
  "rate rates duty duties code codes import imports importation customs "
  "tariff tax taxes cost costs price prices shipping thailand thai china "
  "chinese please know want form for the and are does did can could would "
  "should rcep acfta fta".split()
)

# Product keyword -> HS headings (first 4 raw digits). Sub-line descriptions
# often say only "Other" / "For men..." with the product word on the missing
# parent line, so keyword substring alone can never reach them (e.g. shoes).
# Pulling the whole family fixes recall; the model picks the right line.
_HEADING_MAP = {
  "รองเท้า": ("6404", "6403", "6402", "6401"),
  "เสื้อยืด": ("6109",), "เสื้อ": ("6109", "6110", "6205", "6206"),
  "กางเกง": ("6104", "6203", "6204"), "ยีนส์": ("6104", "6203"),
  "ถุงเท้า": ("6115",), "ชุดชั้นใน": ("6107", "6207"),
  "กระเป๋า": ("4202",),
  "นาฬิกา": ("9101", "9102"),
  "แว่นตา": ("9004",), "แว่น": ("9004",),
  "หมวก": ("6504", "6505", "6506"),
  "กาแฟ": ("0901", "2101"), "ชา": ("0902", "2101"),
  "ลำโพง": ("8518",), "หูฟัง": ("8518",), "ไมโครโฟน": ("8518",),
  "สมาร์ทโฟน": ("8517",), "โทรศัพท์": ("8517",), "มือถือ": ("8517",),
  "แท็บเล็ต": ("8471",), "โน้ตบุ๊ก": ("8471",), "คอมพิวเตอร์": ("8471",),
  "เมาส์": ("8473",), "คีย์บอร์ด": ("8473",),
  "โทรทัศน์": ("8528",), "ทีวี": ("8528",),
  "ตู้เย็น": ("8418",), "เครื่องปรับอากาศ": ("8415",), "แอร์": ("8415",),
  "พัดลม": ("8414",), "หม้อหุงข้าว": ("8516",), "ไมโครเวฟ": ("8516",),
  "เครื่องซักผ้า": ("8450",),
  "ของเล่น": ("9503",), "ตุ๊กตา": ("9503",),
  "จักรยาน": ("8712",), "รถยนต์": ("8703", "8704"),
  "มอเตอร์ไซค์": ("8711",),
  "แบตเตอรี่": ("8506", "8507"), "ถ่าน": ("8506", "8507"),
  "หลอดไฟ": ("8539",), "โคมไฟ": ("9405",),
  "เครื่องสำอาง": ("3304",), "ลิปสติก": ("3304",), "ครีม": ("3304",),
  "แชมพู": ("3401",), "สบู่": ("3401",),
  "วิตามิน": ("2106",), "อาหารเสริม": ("2106",),
  "ช็อกโกแลต": ("1806",), "ขนม": ("1704", "1905"),
  "นม": ("0401", "0402"), "ยา": ("3004",), "หน้ากาก": ("6307",),
  "เฟอร์นิเจอร์": ("9401", "9403"), "เก้าอี้": ("9401",),
  "โต๊ะ": ("9403",), "เตียง": ("9403",), "พรม": ("5702", "5703"),
  "ม่าน": ("6303",), "มีด": ("8211",),
  "สว่าน": ("8467",), "เครื่องมือ": ("8205", "8467"), "กุญแจ": ("8301",),
  "ปากกา": ("9608",), "กระดาษ": ("4802",),
  "ข้าว": ("1006",), "น้ำตาล": ("1701",), "ปุ๋ย": ("3105",),
  "ผลไม้": ("0810",), "ทุเรียน": ("0810",),
  "ผ้าใบ": ("5901",),
  "เซมิคอนดักเตอร์": ("8486",),
  "เครื่อง": ("8479",),
  "รับส่ง": ("8517",),
  "ใยแก้ว": ("8517",),
  # P0-1 recall gaps (golden test): base wording never contains these words
  # (formal descriptions differ), so substring search alone cannot reach them.
  "บะหมี่": ("1902",),
  "ร่ม": ("6601",),
  "กระติก": ("9617",),
  "เต็นท์": ("6306",),
  "ผ้าอ้อม": ("9619",),
  "แปรงสีฟัน": ("9603",),
  "ยาสีฟัน": ("3306",),
  "เครื่องปั่น": ("8509",),
  "เครื่องฟอกอากาศ": ("8421",),
  "หนังสือ": ("4901",),
  "น้ำหอม": ("3303",),
  "ไดร์เป่าผม": ("8516",),
  "ครีมอาบน้ำ": ("3401",),
}


# Short Thai description per 4-digit heading (curated from the HS2022
# structure). Shown in brackets after generic sub-line descriptions
# ("อื่น ๆ", "สำหรับทำพันธุ์") so the model and the user know which family
# an "Other" line belongs to. Annotation only — never quoted as official text.
_HEADING_DESC = {
  "0401": "นมและครีมไม่ข้นไม่หวาน",
  "0402": "นมผง/นมข้น",
  "0810": "ผลไม้สด",
  "0901": "กาแฟ",
  "0902": "ชา",
  "1006": "ข้าว",
  "1701": "น้ำตาลทราย/น้ำตาลอ้อย",
  "1704": "ขนมลูกกวาด/หมากฝรั่ง",
  "1806": "ช็อกโกแลต",
  "1902": "พาสต้า/บะหมี่กึ่งสำเร็จรูป",
  "1905": "ขนมอบ/ขนมปังกรอบ",
  "2101": "สารสกัดกาแฟ ชา",
  "2106": "อาหารปรุงแต่ง/อาหารเสริม",
  "3004": "ยา/เภสัชภัณฑ์",
  "3105": "ปุ๋ย",
  "3303": "น้ำหอม",
  "3304": "เครื่องสำอาง/ครีมบำรุงผิว",
  "3306": "ยาสีฟัน/ผลิตภัณฑ์ทันตกรรม",
  "3401": "สบู่/แชมพู/ผลิตภัณฑ์ชำระล้าง",
  "4202": "กระเป๋าเดินทาง/กระเป๋าถือ",
  "4802": "กระดาษเขียนพิมพ์",
  "4901": "หนังสือ/สิ่งพิมพ์",
  "5702": "พรมทอ",
  "5703": "พรมปัก/พรมทอแบบอื่น",
  "5901": "ผ้าเคลือบ/ผ้าใบ",
  "6104": "กางเกง/กระโปรงถัก",
  "6107": "ชุดชั้นในชายถัก",
  "6109": "เสื้อยืด/เสื้อกล้ามถัก",
  "6110": "เสื้อสเวตเตอร์/เสื้อถัก",
  "6115": "ถุงเท้า/ถุงน่อง",
  "6203": "กางเกงชายทอ",
  "6204": "กางเกง/กระโปรงหญิงทอ",
  "6205": "เสื้อเชิ้ตชาย",
  "6206": "เสื้อเบลาส์หญิง",
  "6207": "ชุดชั้นในชายทอ",
  "6303": "ม่าน/ผ้าม่าน",
  "6306": "เต็นท์/ผ้าใบกันแดด",
  "6307": "ของใช้ผ้าสำเร็จรูปอื่น/หน้ากากผ้า",
  "6401": "รองเท้ากันน้ำ",
  "6402": "รองเท้าพื้นยางส่วนบนพลาสติก",
  "6403": "รองเท้าหนัง",
  "6404": "รองเท้าพื้นยางส่วนบนผ้า",
  "6504": "หมวกถัก/หมวกสาน",
  "6505": "หมวกถัก/หมวกผ้า",
  "6506": "หมวกอื่น/หมวกนิรภัย",
  "6601": "ร่มกันฝน/ร่มกันแดด",
  "8205": "เครื่องมือช่าง",
  "8211": "มีด/ใบมีด",
  "8301": "กุญแจล็อก/แม่กุญแจ",
  "8414": "พัดลม/เครื่องระบายอากาศ",
  "8415": "เครื่องปรับอากาศ",
  "8418": "ตู้เย็น/ตู้แช่",
  "8421": "เครื่องกรอง/เครื่องฟอกอากาศ",
  "8450": "เครื่องซักผ้า",
  "8467": "สว่าน/เครื่องมือช่างไฟฟ้า-ลม",
  "8471": "คอมพิวเตอร์/โน้ตบุ๊ก/แท็บเล็ต",
  "8473": "อะไหล่คอมพิวเตอร์",
  "8479": "เครื่องจักรอเนกประสงค์",
  "8486": "เครื่องจักรผลิตเซมิคอนดักเตอร์",
  "8506": "ถ่าน/แบตเตอรี่ใช้แล้วทิ้ง",
  "8507": "แบตเตอรี่ชาร์จได้/พาวเวอร์แบงก์",
  "8509": "เครื่องใช้ไฟฟ้าขนาดเล็ก/เครื่องปั่น",
  "8516": "หม้อหุงข้าว/เครื่องทำความร้อนไฟฟ้า",
  "8517": "โทรศัพท์/สมาร์ทโฟน/อุปกรณ์สื่อสาร",
  "8518": "ลำโพง/หูฟัง/ไมโครโฟน",
  "8528": "โทรทัศน์/จอมอนิเตอร์",
  "8539": "หลอดไฟ",
  "8703": "รถยนต์นั่ง",
  "8704": "รถบรรทุก/รถกระบะ",
  "8711": "มอเตอร์ไซค์/สกู๊ตเตอร์",
  "8712": "จักรยาน",
  "9004": "แว่นตา/แว่นกันแดด",
  "9101": "นาฬิกาข้อมือโลหะมีค่า",
  "9102": "นาฬิกาข้อมือทั่วไป",
  "9401": "เก้าอี้/ที่นั่ง",
  "9403": "เฟอร์นิเจอร์/โต๊ะ/เตียง",
  "9405": "โคมไฟ/โคมระย้า",
  "9503": "ของเล่น/ตุ๊กตา/ตัวต่อ",
  "9603": "แปรง/แปรงสีฟัน",
  "9608": "ปากกา",
  "9617": "กระติกสูญญากาศ",
  "9619": "ผ้าอ้อม/ผ้าอนามัย",
}


@lru_cache(maxsize=1)
def _load() -> dict:
  data = json.loads(_DATA.read_text(encoding="utf-8"))
  by_raw = {line["raw"]: line for line in data["lines"]}
  by_head: dict[str, list] = {}
  for line in data["lines"]:
    by_head.setdefault(line["raw"][:4], []).append(line)
  low = [
    ((line["th"] or "").lower(), (line["en"] or "").lower(), line)
    for line in data["lines"]
  ]
  try:
    titles = json.loads(_EN_TITLES.read_text(encoding="utf-8"))["titles"]
  except (OSError, ValueError, KeyError):
    titles = {}
  return {
    "meta": data["meta"],
    "lines": data["lines"],
    "by_raw": by_raw,
    "by_head": by_head,
    "low": low,
    "titles": titles,
  }


def _sub_title(raw: str) -> str:
  """Official HS2022 English title of the line's 6-digit subheading."""
  titles = _load()["titles"]
  return titles.get(raw[:6], "") or titles.get(raw[:4], "")


def known_subheading(code6: str) -> bool:
  """True when a 6-digit HS2022 subheading has lines in the ITD base."""
  return len(code6) == 6 and code6.isdigit() and any(
    ln["raw"].startswith(code6) for ln in _load()["by_head"].get(code6[:4], [])
  )


def _slim(line: dict) -> dict:
  return {
    "hs": line["c"],
    "th": line["th"],
    "en": line["en"],
    "mfn": line["mfn"],
    "mfn_note": line["mfn_text"],
    "wto": line["wto"],
    "fta": line["fta"],
    "section12": line["sec12"],
    "permits": line["permit"],
    "parent": _HEADING_DESC.get(line["raw"][:4], ""),
    "sub_en": _sub_title(line["raw"]),
  }


def lookup_tariff(hs_code: str) -> dict:
  """ค้นอัตราอากรที่แน่นอนของพิกัด HS/AHTN จากฐานพิกัดทางการของกรมศุลกากร
  (ITD, HS2022). Look up exact duty rates for an HS/AHTN code.

  ใช้ทุกครั้งก่อนตอบอัตราอากร. `mfn` = อัตราทั่วไปที่ใช้จริง (headline),
  `wto` = อัตราผูกพัน WTO (อ้างอิง), `fta` = อัตรา FTA รายความตกลง
  (จีน: ACN=ACFTA/Form E, R1C/R2C/R3C=RCEP — ต้องมี Form ประกอบ),
  `section12` = อัตราลดตามมาตรา 12 (ถ้ามี), `permits` = หน่วยงานคุมนำเข้า.
  ถ้าไม่มีอัตราในฐานข้อมูล ให้บอกว่าไม่พบ ห้ามแต่งตัวเลข.
  """
  raw = "".join(ch for ch in (hs_code or "") if ch.isdigit())
  if len(raw) < 4:
    return {"error": "need at least 4 digits, e.g. '8518' or '8518.21'"}
  t = _load()
  if len(raw) >= 8 and raw[:8] in t["by_raw"]:
    return {"match": "exact", "lines": [_slim(t["by_raw"][raw[:8]])]}
  hits = [line for line in t["lines"] if line["raw"].startswith(raw)]
  if not hits:
    return {"match": "none", "hint": "try search_tariff with a product word"}
  if len(hits) == 1:
    return {"match": "exact", "lines": [_slim(hits[0])]}
  return {
    "match": "prefix",
    "count": len(hits),
    "lines": [_slim(line) for line in hits[:_MAX_HITS]],
  }


def search_tariff(keyword: str, limit: int = 10) -> dict:
  """ค้นหาพิกัดจากคำสำคัญ (ไทย/อังกฤษ) ในฐานพิกัดทางการ.
  Find tariff lines by keyword, e.g. 'loudspeaker', 'กาแฟ', 'รองเท้า'.

  ใช้เมื่อยังไม่รู้พิกัดของสินค้า. คืนรายการพิกัดพร้อมอัตรา MFN/WTO/FTA.
  """
  kw = (keyword or "").strip().lower()
  if len(kw) < 2:
    return {"error": "keyword too short"}
  try:
    n = max(1, min(int(limit), _MAX_HITS))
  except (TypeError, ValueError):
    n = 10
  t = _load()
  hits = [line for th, en, line in t["low"] if kw in th or kw in en]
  return {
    "count": len(hits),
    "lines": [_slim(line) for line in hits[:n]],
  }


# Wrapper labels for user-facing tariff lines (the description itself is
# official ITD Thai text and stays untranslated in every language).
_RATE_TXT = {
  "th": {"exempt": "ยกเว้นอากร", "na": "ไม่ระบุ", "nofta": "ไม่พบในฐาน",
         "fta": "FTA(จีน)", "permit": "ใบอนุญาต:"},
  "en": {"exempt": "duty-free", "na": "n/a", "nofta": "not in base",
         "fta": "FTA(CN)", "permit": "permits:"},
  "zh": {"exempt": "免税", "na": "未列明", "nofta": "库中无",
         "fta": "FTA(中国)", "permit": "许可证："},
}


def _fmt_rates(line: dict, lang: str = "th") -> str:
  t = _RATE_TXT.get(lang, _RATE_TXT["th"])
  mfn = line["mfn"]
  if line["mfn_note"] == "exempt":
    mfn_s = t["exempt"]
  elif mfn is None:
    mfn_s = line["mfn_note"] or t["na"]
  else:
    mfn_s = f"{mfn}%"
  wto = line["wto"]
  wto_s = f"{wto}%" if wto is not None else "-"
  fta = line["fta"] or {}
  parts = []
  if "ACN" in fta:
    parts.append(f"ACFTA(Form E) {fta['ACN']}%")
  rcep = [v for k, v in fta.items() if k.startswith("R") and len(k) == 3]
  if rcep:
    parts.append(
      f"RCEP {rcep[0]}%"
      if len(set(rcep)) == 1
      else f"RCEP {min(rcep)}–{max(rcep)}%"
    )
  fta_s = ", ".join(parts) if parts else t["nofta"]
  return f"MFN {mfn_s} | WTO {wto_s} | {t['fta']} {fta_s}"


_GENERIC_DESC = ("อื่น ๆ", "อื่นๆ", "สำหรับทำพันธุ์", "")


def _fmt_line(line: dict, lang: str = "th", ctx: bool = False) -> str:
  """One tariff line. ctx=True (model context only) appends the official
  HS2022 English subheading title, so the model can tell apart lines whose
  Thai text is just "อื่น ๆ" (e.g. 8518.21 vs 8518.22 loudspeakers)."""
  desc = line["th"] or line["en"]
  generic = desc.strip() in _GENERIC_DESC or desc.strip().lower() == "other"
  parent = line.get("parent") or ""
  sub_en = line.get("sub_en") or ""
  if generic and parent:
    desc = f"{desc} [{parent}]"
  elif generic and sub_en and not ctx:
    desc = f"{desc} [{sub_en}]"
  if ctx and sub_en:
    if len(sub_en) > 110:
      sub_en = sub_en[:107].rstrip(" ,;") + "..."
    desc = f"{desc} (HS {line['hs'][:7]}: {sub_en})"
  permits = ", ".join(line["permits"]) if line["permits"] else "-"
  plabel = _RATE_TXT.get(lang, _RATE_TXT["th"])["permit"]
  return (
    f"{line['hs']} | {desc} | {_fmt_rates(line, lang)} | {plabel} {permits}"
  )


# Lexicon terms, longest first, so a specific phrase claims its span before
# a generic word inside it can ("เครื่องดูดฝุ่น" before "เครื่อง").
_LEX_TERMS = tuple(sorted(set(_LEXICON) | _NOT_PRODUCT, key=len, reverse=True))
_ASCII_TERM = re.compile(r"^[a-z0-9 .\-]+$")
_THAI_TAIL = re.compile(r"[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]")


@lru_cache(maxsize=1)
def _thai_index() -> dict[str, tuple[str, ...]]:
  """Non-ASCII lexicon terms grouped by first character, longest first."""
  idx: dict[str, list[str]] = {}
  for term in _LEX_TERMS:
    if not _ASCII_TERM.match(term):
      idx.setdefault(term[0], []).append(term)
  return {k: tuple(v) for k, v in idx.items()}


def _lexicon_hits(text: str) -> list[tuple[str, tuple[str, ...]]]:
  """Product terms found in text, most specific first, as (term, codes).

  Thai terms are matched leftmost-longest: scanning left to right, the
  longest term that starts at a position claims its characters. Thai puts
  the head noun first, so "เคสโทรศัพท์มือถือ" is a case (เคสโทรศัพท์ at 0)
  and not a phone (โทรศัพท์มือถือ starts later and overlaps it). Generic
  words are matched in a second pass, only on characters no specific term
  claimed, so a generic word never blocks a specific one that overlaps it.
  A Thai match cannot end where the next character is a vowel sign or tone
  mark (that means the word goes on: "ชา" in "ชาร์จ"). ASCII terms need
  word boundaries. Generic words count only when nothing more specific
  matched.
  """
  low = (text or "").lower()
  used = [False] * len(low)
  hits: list[tuple[int, str]] = []
  seen: set[str] = set()
  index = _thai_index()

  def thai_pass(allow_generic: bool) -> None:
    i = 0
    while i < len(low):
      if used[i]:
        i += 1
        continue
      chosen = None
      for term in index.get(low[i], ()):
        if (term in _LEX_GENERIC) != allow_generic:
          continue
        j = i + len(term)
        if low.startswith(term, i) and not any(used[i:j]) and not (
          j < len(low) and _THAI_TAIL.match(low[j])
        ):
          chosen = term
          break
      if chosen is None:
        i += 1
        continue
      j = i + len(chosen)
      for k in range(i, j):
        used[k] = True
      if chosen not in seen:
        seen.add(chosen)
        hits.append((i, chosen))
      i = j

  thai_pass(False)
  for term in _LEX_TERMS:
    if not _ASCII_TERM.match(term):
      continue
    start = 0
    while True:
      i = low.find(term, start)
      if i < 0:
        break
      j = i + len(term)
      start = i + 1
      if any(used[i:j]):
        continue
      if (i > 0 and low[i - 1].isalnum()) or (j < len(low) and low[j].isalnum()):
        continue
      for k in range(i, j):
        used[k] = True
      hits.append((i, term))
      break  # one occurrence per term is enough
  thai_pass(True)
  hits = [h for h in hits if h[1] not in _NOT_PRODUCT]
  specific = [h for h in hits if h[1] not in _LEX_GENERIC]
  chosen = specific or hits
  # Thai puts the head noun first ("กล้องติดหน้ารถยนต์" is a camera), so
  # Thai terms go in order of position. English puts it last ("laptop
  # bag" is a bag); English hits follow the Thai ones, last word first.
  chosen.sort(key=lambda h: (
    bool(_ASCII_TERM.match(h[1])),
    -h[0] if _ASCII_TERM.match(h[1]) else h[0],
  ))
  return [(t, _LEXICON[t]) for _, t in chosen]


def _family_lines(code: str, query: str, cap: int) -> list[dict]:
  """Real 8-digit lines under a 4/6-digit code, at most cap.

  A 6-digit family is small, so all its lines come back (the model picks
  by description). A 4-digit heading is spread one line per subheading,
  the ".90 other" tail kept, so every branch of the heading is visible.
  """
  t = _load()
  fam = [ln for ln in t["by_head"].get(code[:4], []) if ln["raw"].startswith(code)]
  if len(fam) <= cap:
    return fam
  q = (query or "").lower()

  def overlap(ln):
    th = (ln["th"] or "").lower()
    return -sum(1 for w in re.findall(r"[\u0e00-\u0e7f]{2,}|[a-z]{3,}", th) if w in q)

  if len(code) >= 6:
    head, tail = fam[:1], fam[-1:]
    middle = sorted(fam[1:-1], key=overlap)[: max(0, cap - 2)]
    keep = {id(x) for x in head + middle + tail}
    return [ln for ln in fam if id(ln) in keep]
  subs: dict[str, list] = {}
  for ln in fam:
    subs.setdefault(ln["raw"][:6], []).append(ln)
  if any(_state_score(k, q) for k in subs):
    subs = dict(sorted(subs.items(), key=lambda kv: -_state_score(kv[0], q)))
  # The last line of each subheading first (".90 other" is usually the
  # answer), then the first lines while there is room.
  picks = [grp[-1] for grp in subs.values()]
  if len(picks) > cap:
    return picks[: cap - 1] + picks[-1:]
  for grp in subs.values():
    if len(picks) >= cap:
      break
    if len(grp) > 1:
      picks.append(grp[0])
  order = {id(ln): i for i, ln in enumerate(fam)}
  return sorted(picks, key=lambda ln: (-_state_score(ln["raw"], q), order[id(ln)]))


# Condition words in a question and how HS2022 titles say them. Used only to
# order families and lines; never to drop any.
_STATE_WORDS = {
  "แช่แข็ง": "frozen", "แช่เย็น": "chilled", "สด": "fresh", "คั่ว": "roasted",
  "แห้ง": "dried", "ไร้สาย": "cordless", "ไม่มีสาย": "cordless",
  "frozen": "frozen", "fresh": "fresh", "roasted": "roasted", "dried": "dried",
  "ปอร์ตแลนด์": "portland", "portland": "portland", "สำเร็จรูป": "instant",
}


def _state_score(code_or_raw: str, text: str) -> int:
  title = _sub_title(code_or_raw).lower() if len(code_or_raw) >= 6 else (
    _load()["titles"].get(code_or_raw[:4], "").lower()
  )
  title = title.replace("whether or not ", "")  # neutral, covers both
  low = (text or "").lower()
  score = 0
  for w, en in _STATE_WORDS.items():
    if w not in low:
      continue
    # "Coffee; not roasted" must not count as roasted, and a question that
    # says "ไม่คั่ว" / "not roasted" asks for the negated title.
    neg_q = ("ไม่" + w) in low or ("not " + w) in low
    pos_t = re.search(r"(?<!not )\b" + en, title) is not None
    neg_t = ("not " + en) in title
    if (neg_q and neg_t) or (not neg_q and pos_t):
      score += 1
  return score


def _rank_by_state(codes, text):
  return tuple(sorted(codes, key=lambda c: -_state_score(c, text)))


# English title index (HS2022 subheadings) for English questions.
_EN_TOKEN = re.compile(r"[a-z]{3,}")


@lru_cache(maxsize=1)
def _en_index() -> dict:
  titles = _load()["titles"]
  docs: dict[str, set] = {}
  df: dict[str, int] = {}
  for code, title in titles.items():
    if len(code) != 6:
      continue
    toks = {w.rstrip("s") for w in _EN_TOKEN.findall(title.lower())}
    docs[code] = toks
    for w in toks:
      df[w] = df.get(w, 0) + 1
  return {"docs": docs, "df": df, "n": max(1, len(docs))}


def _en_subheadings(message: str, top: int = 3) -> list[str]:
  """6-digit subheadings whose official English title best matches the
  English words in the message (IDF-weighted overlap)."""
  import math

  words = [
    w.rstrip("s") for w in _EN_TOKEN.findall((message or "").lower())
    if w not in _EN_STOP
  ]
  if not words:
    return []
  idx = _en_index()
  df, n = idx["df"], idx["n"]
  q = {w for w in words if w in df}
  if not q:
    return []
  scored = []
  for code, toks in idx["docs"].items():
    common = q & toks
    if not common:
      continue
    score = sum(math.log(n / df[w]) for w in common)
    scored.append((score, code))
  scored.sort(key=lambda x: (-x[0], x[1]))
  if not scored:
    return []
  best = scored[0][0]
  return [c for sc, c in scored[:top] if sc >= best * 0.75]


_HINT_LINES = (3, 2, 2, 1)  # lines per proposed family, in proposal order


def _collect(
  message: str, max_lines: int, file_text: str = "",
  hint_codes: tuple[str, ...] = (),
) -> list[dict]:
  """Collect up to max_lines slim tariff lines for a message (deterministic).

  Fill order:
  1. explicit HS digits in the message, exact first;
  1b. families proposed by the model (hs_proposer.py), a few lines each;
  2. product lexicon (lexicon.py): everyday words -> the HS families they
     are classified in, pulling the real 8-digit lines of each family;
  3. English questions: subheadings whose official HS2022 title matches;
  4. legacy keyword -> heading map for words the lexicon does not cover
     (machinery, optical modules);
  5. Thai / English substring search, only while few lines were found.
  Returns (lines, priority) where the first `priority` lines came from
  phases 1-4 (high-evidence families).
  file_text feeds only the Thai phases: digits in files are usually
  prices/years/dimensions, and English there is mostly company names.
  """
  def _specific_first(lines):
    return sorted(lines, key=lambda line: len(line["th"] + line["en"]))

  found: dict[str, dict] = {}

  def _take(line):
    if len(found) < max_lines:
      found.setdefault(line["hs"], line)

  scan = (message or "") if not file_text else f"{message or ''}\n{file_text}"
  # Phase 1: explicit HS digits, exact first.
  for m in _HS_RE.finditer(message or ""):
    raw = m.group(1) + m.group(2) + (m.group(3) or "")
    for line in lookup_tariff(raw).get("lines", [])[:4]:
      _take(line)
  # Phase 1b: model-proposed 6-digit families (already checked to exist).
  for n, code in zip(_HINT_LINES, hint_codes):
    for line in _family_lines(code, scan, n):
      _take(_slim(line))
  # Phase 2: product lexicon. Thai hits may come from the file too; ASCII
  # hits only from the message (see docstring).
  hits = [
    h for h in _lexicon_hits(scan)
    if not _ASCII_TERM.match(h[0]) or h[0] in (message or "").lower()
  ]
  fam_codes: list[str] = []
  for _term, codes in hits:
    for code in codes:
      if code not in fam_codes:
        fam_codes.append(code)
  # Within a term, families whose title fits the stated condition (frozen,
  # roasted, cordless...) go first: "เนื้อวัวแช่แข็ง" is 0202, not 0201.
  hits = [(t, _rank_by_state(codes, scan)) for t, codes in hits]
  lex_quota = max_lines - 2 if fam_codes else 0
  if fam_codes:
    per = max(2, lex_quota // min(len(fam_codes), 4))
    for term, codes in hits:
      # Lines whose own Thai text names the product come first
      # ("เครื่องดื่มชูกำลัง" is spelled out on 2202.10.20).
      if not _ASCII_TERM.match(term) and len(term) >= 4:
        for code in codes:
          for ln in _load()["by_head"].get(code[:4], []):
            if ln["raw"].startswith(code) and term in (ln["th"] or ""):
              if len(found) < lex_quota:
                _take(_slim(ln))
      for code in codes:
        for line in _family_lines(code, scan, per):
          if len(found) >= lex_quota:
            break
          _take(_slim(line))
  # Phase 3: English subheading titles (message only).
  if len(found) < max_lines - 2:
    for code in _en_subheadings(message):
      for line in _family_lines(code, message, 3):
        _take(_slim(line))
  # Phase 4: legacy heading map, for words with no lexicon hit.
  legacy = [kw for kw in _TH_KEYWORDS if kw in scan]
  for alias, canon in _SYNONYMS.items():
    if alias in scan and canon not in legacy:
      legacy.append(canon)
  fam_quota = min(len(found) + 8, max_lines)
  for kw in legacy:
    heads = _HEADING_MAP.get(kw)
    if not heads or len(kw) <= 2:
      continue  # two-letter words hide inside others (ยา in ยาง)
    if fam_codes and (kw == "เครื่อง" or len(kw) <= 2):
      continue  # generic word; the lexicon already found the product
    if any(c[:4] == h for h in heads for c in fam_codes):
      continue  # the lexicon already pulled this heading
    for head in heads:
      grouped = _load()["by_head"].get(head, [])
      picks = (grouped[:3] + grouped[-1:]) if len(grouped) > 3 else grouped
      for line in picks:
        if len(found) >= fam_quota:
          break
        _take(_slim(line))
  priority = len(found)
  # Phase 5: substring search, only when the phases above found little.
  if len(found) < 3:
    buckets: list[list] = []
    for kw in _TH_KEYWORDS:
      if len(kw) > 2 and kw in scan:  # สด/อบ hide in สวัสดี/ขอบคุณ
        buckets.append(_specific_first(search_tariff(kw, limit=8).get("lines", [])))
    for tok in re.findall(r"[A-Za-z]{3,}", message or ""):
      if tok.lower() in _EN_STOP:
        continue
      buckets.append(_specific_first(search_tariff(tok, limit=4).get("lines", [])))
    idx = 0
    while len(found) < max_lines:
      progressed = False
      for b in buckets:
        if idx < len(b):
          progressed = True
          _take(b[idx])
          if len(found) >= max_lines:
            break
      if not progressed:
        break
      idx += 1
  return list(found.values())[:max_lines], priority


_FAM_PRIORITY_CAP = 6  # max expanded families from digits/mapped pulls
_FAM_SUBSTRING_CAP = 3  # fallback when no priority family exists


def _valid_subdivisions(collected: list[dict], priority: int) -> str:
  """Exhaustive real-subdivision lists for the main collected families.

  The model overgeneralizes ".90/.99 = Other" across headings (e.g. inventing
  8486.90.99 from 7326.90.99). Showing the actual lists pre-answer constrains
  it to real codes. Priority families (explicit digits + mapped pulls, which
  include the parts tails) are all expanded; substring-only families are
  noise-prone (beverages matching "เครื่อง") and expand only as a fallback.
  """
  stats: dict[str, list] = {}  # prefix -> [total, first_idx, priority_lines]
  for i, ln in enumerate(collected):
    p = ln["hs"][:7]
    s = stats.setdefault(p, [0, i, 0])
    s[0] += 1
    if i < priority:
      s[2] += 1
  pri = [p for p in stats if stats[p][2] > 0]
  pri.sort(key=lambda p: (-stats[p][2], -stats[p][0], stats[p][1]))
  if pri:
    ranked = pri[:_FAM_PRIORITY_CAP]
  else:
    ranked = sorted(stats, key=lambda p: (-stats[p][0], stats[p][1]))[
      :_FAM_SUBSTRING_CAP
    ]
  all_lines = _load()["lines"]
  blocks = []
  for prefix in ranked:
    fam = [ln["c"] for ln in all_lines if ln["c"].startswith(prefix)]
    blocks.append(f"{prefix} มีรหัสย่อยจริง {len(fam)} รหัส: " + ", ".join(fam))
  if not blocks:
    return ""
  return (
    "[รหัสย่อยที่มีจริงในฐาน — ตระกูลที่ตรงกับสินค้าในคำถาม "
    "ถ้าตอบในตระกูลเหล่านี้ อ้างได้เฉพาะรหัสในรายการ ห้ามแต่งเลขท้ายอื่น]\n"
    + "\n".join(blocks)
  )


def retrieve_context(
  message: str, max_lines: int = 16, file_text: str = "",
  hint_codes: tuple[str, ...] | list[str] = (),
) -> str:
  """ดึงพิกัดที่เกี่ยวข้องจากคำถาม (+ข้อความในไฟล์แนบ) เพื่อแนบเป็น context.

  Returns a formatted block ("" when nothing matches). Deterministic, $0.
  """
  lines, priority = _collect(
    message, max_lines, file_text=file_text, hint_codes=tuple(hint_codes)
  )
  if not lines:
    return ""
  body = "\n".join(_fmt_line(line, ctx=True) for line in lines)
  fams = _valid_subdivisions(lines, priority)
  if fams:
    body += "\n" + fams
  return (
    "[ฐานพิกัดทางการ (ITD HS2022) — ใช้ตัวเลขนี้เป็นหลัก ห้ามแต่งตัวเลข]\n"
    + body
  )


def format_candidates(
  message: str, max_lines: int = 8, lang: str = "th", file_text: str = "",
  hint_codes: tuple[str, ...] | list[str] = (),
) -> str:
  """User-facing ITD candidate lines for the breaker fallback ($0, no model).

  "" when nothing matches (caller then uses the generic fallback text).
  """
  lines, _ = _collect(
    message, max_lines, file_text=file_text, hint_codes=tuple(hint_codes)
  )
  if not lines:
    return ""
  return "\n".join(_fmt_line(line, lang) for line in lines)


# HS-claim cues in files: dotted codes match anywhere, but bare digit runs
# need a cue word (HS CODE / พิกัด / 税号 / 编码 ...) — otherwise phone
# numbers and amounts would each demand a verdict. The ASCII lookbehind
# keeps "barcode <digits>" out without breaking CJK cues (no \b there).
_FILE_CLAIM_RE = re.compile(
  r"(?<![A-Za-z])(?:hs|code|พิกัด|税号|编码|tariff|customs)[^\d]{0,10}(\d{8,12})",
  re.IGNORECASE,
)
_VERDICT_SHOW = 5


def _dot8(raw8: str) -> str:
  return f"{raw8[:4]}.{raw8[4:6]}.{raw8[6:8]}"


def attachment_code_verdicts(file_text: str) -> str:
  """Per-code ITD verdicts for HS claims inside an attached file ($0).

  Supplier forms/invoices often carry foreign HS codes (e.g. Chinese
  8517795000) that the model would otherwise headline as the Thai answer.
  Each claim is checked against the base up front: real codes come back
  with their line, fakes come back banned. "" when no claims found.
  """
  seen: dict[str, None] = {}

  def _take(digits: str):
    if len(digits) >= 8 and len(seen) < _VERDICT_SHOW:
      seen.setdefault(digits[:8])

  for m in _HS_FINDER.finditer(file_text or ""):
    _take("".join(ch for ch in m.group(0) if ch.isdigit()))
  for m in _FILE_CLAIM_RE.finditer(file_text or ""):
    _take(m.group(1))
  if not seen:
    return ""
  rows = []
  for raw8 in seen:
    code = _dot8(raw8)
    r = lookup_tariff(raw8)
    if r.get("match") == "none" or "error" in r:
      fam = lookup_tariff(raw8[:6])
      if fam.get("match") == "none" or "error" in fam:
        rows.append(
          f"- {code}: ไม่มีในฐานพิกัดไทย (ITD HS2022) ห้ามอ้างเป็นพิกัดไทย"
        )
      else:
        n = fam.get("count", len(fam.get("lines", [])))
        rows.append(
          f"- {code}: ไม่มีรหัสนี้ในฐาน (ตระกูล {raw8[:4]}.{raw8[4:6]} "
          f"มีจริง {n} รหัสย่อย — อ้างได้แค่ 6 หลัก)"
        )
    else:
      rows.append(f"- {code}: มีในฐานพิกัดไทย → " + _fmt_line(r["lines"][0]))
  return (
    "[ตรวจรหัสในไฟล์แนบ — ยึดผลนี้ รหัสที่ไม่มีในฐานห้ามอ้างเป็นพิกัดไทย]\n"
    + "\n".join(rows)
  )


def extract_hs_codes(text: str, limit: int = 12) -> list[str]:
  seen: dict[str, None] = {}
  for m in _HS_FINDER.finditer(text or ""):
    if len(seen) >= limit:
      break
    seen.setdefault(m.group(0))
  return list(seen)


_CORRECTION_SHOW = 10  # real subdivisions listed when an answer cites a code that does not exist


def _compact_rate(line: dict) -> str:
  if line["mfn_note"] == "exempt":
    return "ยกเว้นอากร"
  mfn = line["mfn"]
  if mfn is not None:
    return f"{mfn}%"
  return line["mfn_note"] or "ไม่ระบุ"


_VERIFY_TXT = {
  "th": {
    "head": "**ตรวจสอบอัตราจากฐานพิกัดทางการ (ITD):**",
    "missing": "ไม่พบในฐานพิกัดทางการ (ITD) — โปรดตรวจสอบ",
    "nocode": "ไม่มีรหัสนี้ในฐานพิกัดทางการ (ITD HS2022)",
    "real": "รหัสที่มีจริงภายใต้ {head} ({total} รหัส):",
    "more": "... และอีก {n} รหัส",
  },
  "en": {
    "head": "**Verify rates against the official tariff base (ITD):**",
    "missing": "not found in the official tariff base (ITD) — please verify",
    "nocode": "not in the official tariff base (ITD HS2022)",
    "real": "real subdivisions under {head} ({total} codes):",
    "more": "... and {n} more codes",
  },
  "zh": {
    "head": "**对照官方税则库 (ITD) 核对税率：**",
    "missing": "官方税则库 (ITD) 中无此编码——请核实",
    "nocode": "官方税则库 (ITD HS2022) 中无此编码",
    "real": "{head} 项下实际存在的子目 ({total} 个)：",
    "more": "... 还有 {n} 个",
  },
}


def _correction_block(code: str, digits: str, lang: str = "th") -> list[str]:
  """Correction for an 8-digit code missing from the book: list the real
  subdivisions under its 6-digit family so the user can pick correctly."""
  t = _VERIFY_TXT.get(lang, _VERIFY_TXT["th"])
  fam = lookup_tariff(digits[:6])
  lines = fam.get("lines", [])
  if fam.get("match") == "none" or not lines:
    return [f"- {code}: {t['missing']}"]
  total = fam.get("count", len(lines))
  head = f"{digits[:4]}.{digits[4:6]}"
  rows = [
    f"- {code}: {t['nocode']}",
    "  " + t["real"].format(head=head, total=total),
  ]
  for ln in lines[:_CORRECTION_SHOW]:
    desc = ln["th"] or ln["en"]
    rows.append(f"  - {ln['hs']} | {desc} | MFN {_compact_rate(ln)}")
  if total > _CORRECTION_SHOW:
    rows.append("  - " + t["more"].format(n=total - _CORRECTION_SHOW))
  return rows


def format_verify_box(codes: list[str], lang: str = "th") -> str:
  """กล่องตรวจเลขท้าย: เทียบพิกัดในคำตอบกับฐานทางการ + ดักรหัสแต่ง."""
  t = _VERIFY_TXT.get(lang, _VERIFY_TXT["th"])
  rows = []
  for code in codes[:12]:
    digits = "".join(ch for ch in code if ch.isdigit())
    r = lookup_tariff(code)
    if r.get("match") == "none" or "error" in r:
      if len(digits) >= 8:
        rows.extend(_correction_block(code, digits, lang))
      else:
        rows.append(f"- {code}: {t['missing']}")
      continue
    if len(digits) < 8:
      continue  # real 6-digit family mention, not a rate claim — skip noise
    line = r["lines"][0]
    rows.append(f"- {_fmt_line(line, lang)}")
  if not rows:
    return ""
  return t["head"] + "\n" + "\n".join(rows)


def format_lookup_lines(codes: list[str]) -> str:
  """Full ITD lines for real 8-digit codes (enrichment context).

  "" when none qualify (fakes and 6-digit family mentions skipped).
  """
  rows = []
  for code in codes:
    digits = "".join(ch for ch in code if ch.isdigit())
    if len(digits) < 8:
      continue
    r = lookup_tariff(code)
    if r.get("match") == "none" or "error" in r:
      continue
    rows.append(_fmt_line(r["lines"][0]))
  return "\n".join(rows)


# --- Public HS search (free web search box; no model, deterministic) -------

_PUBLIC_MAX = 30


def _public_line(line: dict) -> dict:
  """A tariff line for the web search box: official text + rates."""
  if "hs" not in line:
    line = _slim(line)
  fta = line["fta"] or {}
  rcep = [v for k, v in fta.items() if k.startswith("R") and len(k) == 3]
  return {
    "hs": line["hs"],
    "th": line["th"],
    "en": line["en"],
    "heading": line["parent"],
    "sub_en": line["sub_en"],
    "mfn": line["mfn"],
    "mfn_note": line["mfn_note"],
    "wto": line["wto"],
    "acfta": fta.get("ACN"),
    "rcep_min": min(rcep) if rcep else None,
    "rcep_max": max(rcep) if rcep else None,
    "section12": line["section12"],
    "permits": line["permits"] or [],
  }


def public_search(query: str, limit: int = 20) -> dict:
  """Tariff lines for a free-text query or an HS code (web search box).

  Digits (4-8, dots/spaces allowed) look the code up; anything else runs
  the same deterministic retrieval the chat uses. The result always comes
  from the ITD base; nothing is generated.
  """
  q = (query or "").strip()[:200]
  try:
    n = max(1, min(int(limit), _PUBLIC_MAX))
  except (TypeError, ValueError):
    n = 20
  digits = re.sub(r"[\s.\-]", "", q)
  if digits.isdigit() and 4 <= len(digits) <= 10:
    r = lookup_tariff(digits[:8])
    lines = r.get("lines", [])
    if r.get("match") == "prefix" and r.get("count", 0) > len(lines):
      t = _load()
      lines = [_slim(ln) for ln in t["by_head"].get(digits[:4], [])
               if ln["raw"].startswith(digits[:8])][:n]
    return {
      "query": q,
      "mode": "code",
      "match": r.get("match", "none"),
      "count": r.get("count", len(lines)),
      "lines": [_public_line(ln) for ln in lines[:n]],
    }
  if len(q) < 2:
    return {"query": q, "mode": "text", "match": "none", "count": 0, "lines": []}
  lines, _ = _collect(q, max(n, 16))
  lines = lines[:n]
  return {
    "query": q,
    "mode": "text",
    "match": "found" if lines else "none",
    "count": len(lines),
    "lines": [_public_line(ln) for ln in lines],
  }


def code_family(code: str) -> dict:
  """All real 8-digit lines in a code's 6-digit subheading, for comparing
  neighbours before choosing (web search box). Official titles included."""
  digits = re.sub(r"\D", "", code or "")[:8]
  if len(digits) < 6:
    return {"error": "need at least 6 digits"}
  t = _load()
  fam = [ln for ln in t["by_head"].get(digits[:4], [])
         if ln["raw"].startswith(digits[:6])]
  return {
    "subheading": f"{digits[:4]}.{digits[4:6]}",
    "heading": f"{digits[:4]}",
    "heading_en": t["titles"].get(digits[:4], ""),
    "subheading_en": t["titles"].get(digits[:6], ""),
    "heading_th": _HEADING_DESC.get(digits[:4], ""),
    "lines": [_public_line(ln) for ln in fam],
  }
