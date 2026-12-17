"""Score HS retrieval on the evaluation set (no model, no network, $0).

Run from the repo root:  python tools/eval_retrieval.py [-v] [--live]

--live also asks the HS proposer model (hs_proposer.py, needs Vertex
credentials, ~1 small call per case) and scores retrieval with its
families added, as /chat does.

hit   = a line with a correct code reaches the model's context
top3  = a correct code is among the first 3 lines
list  = the "real subdivisions" list (which tells the model it may only
        cite those codes) includes a correct code, when the list is present
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from thai_customs_agent.eval_cases import CASES, CASES_2, CASES_3, CASES_4  # noqa: E402
from thai_customs_agent.tariff_tools import retrieve_context  # noqa: E402

_LINE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2}) \|", re.M)
_LIST_HDR = "[รหัสย่อยที่มีจริงในฐาน"


LIVE = False


def score_case(question, accepted):
  hints = ()
  if LIVE:
    import asyncio

    from thai_customs_agent.hs_proposer import propose_hs

    hints = tuple(asyncio.run(propose_hs(question)))
  ctx = retrieve_context(question, hint_codes=hints)
  codes = ["".join(m.groups()) for m in _LINE.finditer(ctx)]
  ok = lambda c: any(c.startswith(p) for p in accepted)  # noqa: E731
  hit = any(ok(c) for c in codes)
  top3 = any(ok(c) for c in codes[:3])
  if _LIST_HDR in ctx:
    listed = re.findall(r"\b(\d{4})\.(\d{2})\.(\d{2})\b", ctx.split(_LIST_HDR, 1)[1])
    lst = any(ok("".join(g)) for g in listed)
  else:
    lst = None
  return hit, top3, lst, codes


def main(verbose=False):
  sets = (("CASES", CASES), ("CASES_2", CASES_2), ("CASES_3", CASES_3),
          ("CASES_4", CASES_4))
  if LIVE:
    sets = sets[3:]  # the unseen set; live calls cost money
  for name, cases in sets:
    print(f"== {name}")
    run(cases, verbose)


def run(cases, verbose=False):
  n = len(cases)
  hits = top3s = lst_ok = lst_n = 0
  misses = []
  for q, acc in cases:
    hit, top3, lst, codes = score_case(q, acc)
    hits += hit
    top3s += top3
    if lst is not None:
      lst_n += 1
      lst_ok += lst
    if not hit:
      misses.append((q, acc, codes[:4]))
  print(f"cases {n}")
  print(f"hit   {hits}/{n} ({100 * hits / n:.0f}%)")
  print(f"top3  {top3s}/{n} ({100 * top3s / n:.0f}%)")
  print(f"list  {lst_ok}/{lst_n} lists include a correct code")
  if verbose:
    for q, acc, codes in misses:
      print(f"  MISS {q} want {acc} got {codes}")
  return hits, top3s, n


if __name__ == "__main__":
  LIVE = "--live" in sys.argv
  main(verbose="-v" in sys.argv)
