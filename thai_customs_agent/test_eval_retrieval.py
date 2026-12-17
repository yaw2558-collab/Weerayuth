"""Retrieval accuracy floor on the evaluation sets (no model, no network).

Measured 2026-12-17 before the lexicon: CASES hit 37/150, CASES_2 23/88.
After: 150/150 and 88/88. The floors leave a little room so a lexicon
tweak does not need a test edit, but a real regression fails.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from thai_customs_agent.eval_cases import CASES, CASES_2, CASES_3, CASES_4
from thai_customs_agent.lexicon import GENERIC, LEXICON, NOT_PRODUCT
from thai_customs_agent.tariff_tools import _lexicon_hits, retrieve_context

_LINE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2}) \|", re.M)
_RAW = [
  ln["raw"]
  for ln in json.loads(
    (Path(__file__).parent / "tariff_data" / "tariff_slim.json").read_text(
      encoding="utf-8"
    )
  )["lines"]
]


def _score(cases):
  hit = top3 = 0
  for q, acc in cases:
    codes = ["".join(m.groups()) for m in _LINE.finditer(retrieve_context(q))]
    ok = [any(c.startswith(p) for p in acc) for c in codes]
    hit += any(ok)
    top3 += any(ok[:3])
  return hit, top3


def test_eval_cases_floor():
  hit, top3 = _score(CASES)
  assert hit >= 145, hit
  assert top3 >= 135, top3


def test_eval_cases_2_floor():
  hit, top3 = _score(CASES_2)
  assert hit >= 84, hit
  assert top3 >= 76, top3


def test_eval_cases_3_floor():
  hit, top3 = _score(CASES_3)
  assert hit >= 222, hit
  assert top3 >= 218, top3


def test_eval_cases_4_floor():
  # Unseen set, deterministic path only (no proposer): guards regressions.
  hit, top3 = _score(CASES_4)
  assert hit >= 62, hit
  assert top3 >= 56, top3


def test_eval_case_codes_exist():
  for q, acc in CASES + CASES_2 + CASES_3 + CASES_4:
    for p in acc:
      assert any(r.startswith(p) for r in _RAW), (q, p)


def test_lexicon_codes_exist():
  for term, codes in LEXICON.items():
    assert term == term.lower(), term
    assert codes, term
    for c in codes:
      assert len(c) in (4, 6) and c.isdigit(), (term, c)
      assert any(r.startswith(c) for r in _RAW), (term, c)
  assert GENERIC <= set(LEXICON)
  assert not (NOT_PRODUCT & set(LEXICON))


def test_lexicon_longest_match_wins():
  # Generic words inside longer product words must not fire on their own.
  terms = [t for t, _ in _lexicon_hits("สายชาร์จ")]
  assert terms == ["สายชาร์จ"]
  terms = [t for t, _ in _lexicon_hits("ถุงมือยางทางการแพทย์")]
  assert terms == ["ถุงมือยางทางการแพทย์"]
  assert _lexicon_hits("โมดูลไม่รวมตัวเรือน") == []  # เรือ inside ตัวเรือน
  # Thai head noun first: a dash camera is a camera, not a car.
  assert _lexicon_hits("กล้องติดหน้ารถยนต์")[0][0].startswith("กล้อง")


def test_context_carries_hs_subheading_titles():
  ctx = retrieve_context("นำเข้าลำโพงบลูทูธจากจีน")
  assert "(HS 8518.21: Loudspeakers; single" in ctx
  assert "(HS 8518.22: Loudspeakers; multiple" in ctx


def test_wrong_old_mappings_fixed():
  # Keyboards/mice are 8471.60 (input units), not 8473 (parts); shampoo is
  # 3305.10, not 3401; a charging cable is 8544.42, not tea.
  assert "8471.60" in retrieve_context("นำเข้าคีย์บอร์ดและเมาส์")
  assert "3305.10" in retrieve_context("นำเข้าแชมพู")
  ctx = retrieve_context("นำเข้าสายชาร์จโทรศัพท์")
  assert "8544.42" in ctx and "0902." not in ctx
