"""HS proposer: model output is validated against the base, failures are
silent, and proposed families reach the retrieval context ($0, no network).
"""

import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from thai_customs_agent import hs_proposer
from thai_customs_agent.tariff_tools import known_subheading, retrieve_context

_LINE = re.compile(r"^(\d{4}\.\d{2}\.\d{2}) \|", re.M)


def test_parse_keeps_only_real_subheadings():
  got = hs_proposer.parse_codes(
    '{"hs6": ["8518.22", "851822", "999999", "9403.20", "abc", "94"]}'
  )
  assert got == ["851822", "940320"]
  assert hs_proposer.parse_codes("not json") == []
  assert hs_proposer.parse_codes('{"hs6": "851822"}') == []


def test_known_subheading():
  assert known_subheading("851822")
  assert not known_subheading("851899")
  assert not known_subheading("8518")


def test_propose_uses_model_and_caches(monkeypatch):
  calls = []

  async def fake(text):
    calls.append(text)
    return '{"product": "laptop stand", "hs6": ["761699", "847330"]}'

  monkeypatch.setenv("HS_PROPOSER", "1")
  monkeypatch.setattr(hs_proposer, "_ask_model", fake)
  hs_proposer._cache.clear()
  q = "ขาตั้งโน้ตบุ๊กอลูมิเนียมแบบพับได้"
  assert asyncio.run(hs_proposer.propose_hs(q)) == ["761699", "847330"]
  assert asyncio.run(hs_proposer.propose_hs(q)) == ["761699", "847330"]
  assert len(calls) == 1


def test_propose_fails_silently(monkeypatch):
  async def boom(text):
    raise RuntimeError("quota")

  monkeypatch.setenv("HS_PROPOSER", "1")
  monkeypatch.setattr(hs_proposer, "_ask_model", boom)
  hs_proposer._cache.clear()
  assert asyncio.run(hs_proposer.propose_hs("ปูอัด")) == []


def test_propose_disabled(monkeypatch):
  async def never(text):
    raise AssertionError("must not call the model")

  monkeypatch.setenv("HS_PROPOSER", "0")
  monkeypatch.setattr(hs_proposer, "_ask_model", never)
  assert asyncio.run(hs_proposer.propose_hs("ปูอัด")) == []


def test_hints_reach_context_first():
  # The lexicon has no word for crab sticks; a proposed 1604.20 must
  # surface real 1604.20 lines at the top of the context.
  ctx = retrieve_context("ปูอัด", hint_codes=("160420",))
  codes = _LINE.findall(ctx)
  assert codes and codes[0].startswith("1604.20")
  assert "1604.20 มีรหัสย่อยจริง" in ctx


def test_no_hints_unchanged():
  q = "นำเข้าลำโพงบลูทูธจากจีน"
  assert retrieve_context(q) == retrieve_context(q, hint_codes=())
