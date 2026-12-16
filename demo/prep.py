"""Demo-only: run the real pipeline on three invented adverts and an invented candidate.

Writes demo/build/*.json, *.html: the extraction spans, the ranked page, the generated CV
and a mock-interview transcript. Nothing here is a mock of the tool's output; the adverts,
the candidate's CV master and her price per dimension are the invented inputs.
"""

# ruff: noqa: E402, E501
import dataclasses
import html as _h
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

build = Path(sys.argv[1])
build.mkdir(parents=True, exist_ok=True)
home = Path(tempfile.mkdtemp(prefix="integral-demo-"))
os.environ["INTEGRAL_HOME"] = str(home)

from integral.cv_store import CVMaster
from integral.dimensions import load_dimensions
from integral.explain import explain
from integral.extraction import extract
from integral.generate import generate
from integral.identity import ProfileStore, create_profile
from integral.mock_interview import Rehearsal, dimension_labels
from integral.offers import Location, Offer, Salary, compute_offer_id
from integral.presentation import render
from integral.profile import ProfileRevision
from integral.rank import from_extraction, point_band, rank

ADVERTS = json.loads(Path(__file__).with_name("promo").joinpath("adverts.json").read_text())
DIMS = ["remote_arrangement", "schedule_flexibility", "learning_support", "on_call_load"]
WEIGHTS = {
    "currency": "EUR",
    "part_worths": {
        "remote_arrangement": {"utility_per_unit": 0.9, "salary_equivalent_per_month": 600.0},
        "schedule_flexibility": {"utility_per_unit": 0.4, "salary_equivalent_per_month": 250.0},
        "learning_support": {"utility_per_unit": 0.3, "salary_equivalent_per_month": 180.0},
        "on_call_load": {"utility_per_unit": -0.6, "salary_equivalent_per_month": -400.0},
    },
    "negligible": [],
    "separated": False,
    "salary_utility_per_month": 0.0015,
}

dims = load_dimensions()
offers, extractions, candidates = [], [], []
for ad in ADVERTS:
    offer = Offer(
        id=compute_offer_id(ad["text"]),
        source="demo",
        title=ad["title"],
        company=ad["company"],
        text=ad["text"],
        language="en",
        url=ad["url"],
        salary=Salary(min=ad["min"], max=ad["max"], currency="EUR", period="year", stated=True),
        location=Location(raw=ad["city"], country="ES", remote=ad["remote"]),
    )
    ex = extract(offer, dims, default_language="en")
    offers.append(offer)
    extractions.append(ex)
    monthly = (ad["min"] + ad["max"]) / 24
    cand = from_extraction(ex, dimensions=DIMS, salary_per_month=monthly)
    candidates.append(dataclasses.replace(cand, pay=point_band(monthly, "EUR")))

ranking = rank(
    candidates,
    dimensions=DIMS,
    revision=ProfileRevision(rows=len(candidates), sha256="0" * 64),
    weights=WEIGHTS,
    at="2026-12-16T00:00:00Z",
)
explanations = explain(ranking, candidates, WEIGHTS)
page = render(ranking, offers, explanations=explanations)
order = ranking["pareto"]
by_id = {o.id: o for o in offers}
ex_by_id = {e.offer_id: e for e in extractions}

out: dict[str, Any] = {
    "page": page,
    "order": [by_id[i].title for i in order],
    "adverts": [
        {
            "id": o.id,
            "title": o.title,
            "company": o.company,
            "text": o.text,
            "spans": [
                {
                    "dimension": s.dimension,
                    "value": s.value,
                    "quotes": [(q.start, q.end, q.quote) for q in s.spans],
                }
                for s in ex_by_id[o.id].scores
            ],
        }
        for o in offers
    ],
}

# The candidate: an invented profile with an invented CV master, tailored to the top offer.
create_profile(home / "profiles", "Alex Demo", language="en", handle="alex")
store = ProfileStore(home / "profiles", "alex")
master = CVMaster.model_validate_json(
    Path(__file__).with_name("promo").joinpath("master.json").read_text()
)
top = by_id[order[0]]
everything = " ".join(
    [top.text, "Python PostgreSQL Docker Kubernetes Terraform Catalan payroll law Linux Go"]
)
full = generate(
    store, master, offer_id="all", advert=everything, asks=tuple(sk.name for sk in master.skills)
)
tailored = generate(store, master, offer_id="top", advert=top.text, asks=("Python", "PostgreSQL"))
out["cv_full"] = store.path("cv", "generated", "all", "v1", "cv.md").read_text()
out["cv"] = store.path("cv", "generated", "top", "v1", "cv.md").read_text()
out["letter"] = store.path("cv", "generated", "top", "v1", "letter.md").read_text()
out["omissions"] = [{"text": o.text, "reason": o.reason} for o in tailored.omissions]

# Interview rehearsal on the top offer: the interviewer's lines are rendered by the tool.
labels = dimension_labels(dims)
subjects = ("remote_arrangement",)
rh = Rehearsal("top", subjects, labels)
turns: list[Any] = [rh.announce()]
q = rh.ask()
turns.append(q)
turns.append(
    rh.answer(
        "For two years the whole team was remote across three time zones. We wrote everything down, and I ran the weekly review asynchronously so nobody had to be awake for it."
    )
)
turns.append(rh.press())
turns.append(
    rh.answer(
        "From 2022 to 2024. A teammate in another country found a gap in my migration plan overnight, and we had the fix merged before my morning."
    )
)
turns.append(rh.close())
out["interview"] = [{"speaker": t.speaker, "text": t.text} for t in turns if t.text]


# ---- HTML for the video: every string below comes from the objects above -------------------
from integral.application_render import markdown_to_body

e = _h.escape
INK, PAPER = "#1b1b1b", "#fff"
(build / "pipeline.json").write_text(json.dumps(out, indent=1, default=str))

# 1. the first advert, with the extraction's own spans
ad0 = out["adverts"][0]
label = {d.id: d.label.get("en") or d.id for d in dims}
marks = []
for sc in ad0["spans"]:
    marks.append(
        {
            "label": label[sc["dimension"]],
            "tag": f"{sc['value']:.1f}",
            "quotes": [q[2] for q in sc["quotes"]],
        }
    )
(build / "evidence.json").write_text(
    json.dumps({"title": f"{ad0['title']}, {ad0['company']}", "text": ad0["text"], "marks": marks})
)

# 2. the ranking page: positions, pay, and the quoted reason from step 9's own text
blocks = [b for b in page.strip().split("\n\n") if b.strip()]
items = []
for i in range(0, len(blocks), 2):
    head, reason = blocks[i].splitlines(), blocks[i + 1].strip()
    fields = {
        ln.split(":", 1)[0].strip(): ln.split(":", 1)[1].strip() for ln in head[1:] if ":" in ln
    }
    items.append((head[0], fields, reason))


def mark(text: str) -> str:
    return re.sub(
        r'"([^"]+)"', lambda m: "<mark>" + e(m.group(1)) + "</mark>", e(text).replace("&quot;", '"')
    )


rows = []
for n, (title, f, reason) in enumerate(items, 1):
    rows.append(
        f'<div class="r"><div class="n">{n}</div><div class="m"><div class="t">{e(title)}</div>'
        f'<div class="f">{e(f.get("pay", ""))} &nbsp;&middot;&nbsp; {e(f.get("location", ""))}</div>'
        f'<div class="w">{mark(reason)}</div></div></div>'
    )
(build / "ranking.html").write_text(
    "<style>.r{display:flex;gap:22px;align-items:center;padding:12px 30px;border-bottom:1px solid #e4dfd6}.n{font-size:50px;font-weight:800;color:#d9a800;width:56px}"
    ".t{font-size:28px;font-weight:800}.f{font-size:20px;color:#6b6358;margin:2px 0 6px}.w{font-size:24px;line-height:1.35}"
    "mark{background:#ffd23f;color:#111;padding:1px 6px;border-radius:5px}</style>" + "".join(rows)
)

# 3. the two CVs, rendered by the product's own markdown renderer
CV_CSS = (
    "<style>.cv{padding:56px 30px 18px;font-size:21.5px;line-height:1.3;columns:2;column-gap:34px}.cv h2{break-after:avoid;font-size:15px;letter-spacing:.12em;text-transform:uppercase;color:#a07800;"
    "border-bottom:2px solid #ffd23f;margin:12px 0 5px;padding-bottom:2px}.cv p{margin:3px 0;break-inside:avoid}.cv ul{margin:3px 0 3px 18px;padding:0}</style>"
)
for key in ("cv_full", "cv"):
    (build / f"{key}.html").write_text(
        CV_CSS + '<div class="cv">' + markdown_to_body(out[key]) + "</div>"
    )

# 4. the interview, as the tool recorded it
bub = []
for t in out["interview"][1:]:
    who = "interviewer" if t["speaker"] == "interviewer" else "you"
    bub.append(f'<div class="b {who}"><div class="w">{who}</div>{e(t["text"])}</div>')
(build / "interview.html").write_text(
    "<style>.b{max-width:80%;margin:7px 26px;padding:8px 16px;border-radius:18px;font-size:20px;line-height:1.3}.b .w{font-size:15px;font-weight:700;opacity:.6;margin-bottom:3px}"
    ".interviewer{background:#f1ede4;margin-right:auto}.you{background:#ffd23f;margin-left:auto}</style>"
    + "".join(bub)
)

# 5. the thirteen steps, from the skill names themselves
steps = sorted(
    p.name
    for p in (Path(__file__).resolve().parents[1] / ".claude" / "skills").glob("step-[0-9][0-9]-*")
)
chips = "".join(
    f'<div class="c"><span>{int(n.split("-")[1])}</span>{e(n.split("-", 2)[2].replace("-", " "))}</div>'
    for n in steps
)
(build / "steps.html").write_text(
    "<style>.g{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;padding:26px}.c{background:#fff7d6;border:2px solid #ffd23f;border-radius:14px;padding:14px 16px;font-size:24px;font-weight:700;color:#222}"
    '.c span{display:inline-block;width:38px;font-size:26px;color:#a07800}</style><div class="g">'
    + chips
    + "</div>"
)
print(len(items), "ranked;", len(steps), "steps;", out["order"])
