"""Build tariff_data/hs2022_en.json: English HS2022 heading (4-digit) and
subheading (6-digit) titles for every family in tariff_slim.json.

The ITD master files carry only 8-digit lines, so "Other" lines have no
context ("อื่น ๆ" under 8518.22 vs 8518.21). These titles give retrieval and
the model that context.

Source: datasets/harmonized-system (data/harmonized-system.csv, HS2022,
ODC-PDDL-1.0 public domain). Usage:

  git clone --depth 1 https://github.com/datasets/harmonized-system /tmp/hs
  python tools/build_hs_en.py /tmp/hs/data/harmonized-system.csv
"""

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "thai_customs_agent" / "tariff_data"


def main(csv_path: str) -> None:
  base = json.loads((DATA / "tariff_slim.json").read_text(encoding="utf-8"))
  want = set()
  for line in base["lines"]:
    want.add(line["raw"][:4])
    want.add(line["raw"][:6])
  titles = {}
  with open(csv_path, encoding="utf-8") as f:
    for row in csv.DictReader(f):
      if row["hscode"] in want:
        titles[row["hscode"]] = row["description"].strip()
  missing = sorted(want - set(titles))
  if missing:
    raise SystemExit(f"{len(missing)} families missing, e.g. {missing[:10]}")
  out = {
    "meta": {
      "source": "datasets/harmonized-system (HS2022)",
      "source_url": "https://github.com/datasets/harmonized-system",
      "license": "ODC-PDDL-1.0",
      "count": len(titles),
    },
    "titles": dict(sorted(titles.items())),
  }
  (DATA / "hs2022_en.json").write_text(
    json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
  )
  print(f"wrote {len(titles)} titles")


if __name__ == "__main__":
  main(sys.argv[1])
