"""Count court reporter assignments from the USDC daily calendar PDFs.

READ-ONLY with respect to the calendar folder: this script only opens PDFs for reading.
The only file it writes is docs/data.json inside this project folder.

Rules (agreed with Sherry, 2026-12-18):
  * One point per session (AM / PM) a reporter works; at most one per session.
  * A time in a judge's row credits the reporter named after the time ("9:30 Liz"),
    otherwise the reporter in that row ("Cooper/Lisa M.").
  * "(Judge)" in a reporter's own row is the same job seen from their side: it credits
    that reporter, but it never adds a second point for the same session.
  * "<--->" in the afternoon means the morning matter continued: the morning's reporter
    gets the afternoon point.
  * "***", "Unavailable", "Standby" and blanks earn nothing.
  * Standby is tallied separately from the header (AM Standby / PM Standby).
  * Window: 10 business days (no weekends, no federal holidays), ending with the next
    business day if its calendar is already posted, else today if today's is posted,
    else today once it is past 8:10 pm, otherwise yesterday.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import pdfplumber

CAL_ROOT = Path(r"D:\USDC Calendars Local")
OUT = Path(__file__).resolve().parent / "docs" / "data.json"
BUSINESS_DAYS = 10
CUTOFF = dt.time(20, 10)
JUDGES: set[str] = set()
MISDATED: list[str] = []

CAL_NAME = re.compile(r"^(\d{6}(\d{2})?_Calendar.*|Calendar_\d{6}(\d{2})?.*)\.pdf$", re.I)
TIME = re.compile(r"^\d{1,2}:\d{2}$")
DATE_LINE = re.compile(r"Day/Date:\s*\w+\s+([A-Z][a-z]+ \d{1,2}, \d{4})")
CONTINUED = re.compile(r"<-+")


# ---------------------------------------------------------------- holidays
def _nth_weekday(year, month, weekday, n):
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = dt.date(year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.date(year, 12, 31)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d):
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


def federal_holidays(year):
    mon, thu = 0, 3
    days = {
        "New Year's Day": _observed(dt.date(year, 1, 1)),
        "Martin Luther King Jr. Day": _nth_weekday(year, 1, mon, 3),
        "Washington's Birthday": _nth_weekday(year, 2, mon, 3),
        "Memorial Day": _last_weekday(year, 5, mon),
        "Juneteenth": _observed(dt.date(year, 6, 19)),
        "Independence Day": _observed(dt.date(year, 7, 4)),
        "Labor Day": _nth_weekday(year, 9, mon, 1),
        "Columbus Day": _nth_weekday(year, 10, mon, 2),
        "Veterans Day": _observed(dt.date(year, 11, 11)),
        "Thanksgiving Day": _nth_weekday(year, 11, thu, 4),
        "Christmas Day": _observed(dt.date(year, 12, 25)),
    }
    return {d: name for name, d in days.items()}


def holidays_around(d):
    out = {}
    for y in (d.year - 1, d.year, d.year + 1):
        out.update(federal_holidays(y))
    return out


def business_window(end, n=BUSINESS_DAYS):
    hol = holidays_around(end)
    days, skipped, d = [], [], end
    while len(days) < n:
        if d.weekday() < 5:
            if d in hol:
                skipped.append((d, hol[d]))
            else:
                days.append(d)
        d -= dt.timedelta(days=1)
    return sorted(days), sorted(skipped)


def window_end(now, posted):
    """Last day to count; posted holds the dates that have a calendar."""
    today = now.date()
    hol = holidays_around(today)
    nxt = today + dt.timedelta(days=1)
    while nxt.weekday() >= 5 or nxt in hol:
        nxt += dt.timedelta(days=1)
    for d in (nxt, today):
        if d in posted:
            return d
    return today if now.time() >= CUTOFF else today - dt.timedelta(days=1)


# ---------------------------------------------------------------- PDF parsing
def _lines(words, tol=3):
    """Group words into lines by their top coordinate."""
    lines = []
    for w in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if lines and abs(lines[-1][0] - w["top"]) <= tol:
            lines[-1][1].append(w)
        else:
            lines.append([w["top"], [w]])
    return [(top, sorted(ws, key=lambda w: w["x0"])) for top, ws in lines]


def _split_names(text):
    text = text.strip()
    if not text or re.search(r"none|n/a", text, re.I):
        return []
    return [p.strip() for p in re.split(r"\s*(?:/|&|,| and )\s*", text) if p.strip()]


def read_calendar(path):
    """Return dict(date, standby{AM,PM}, rows[...]) for one calendar PDF."""
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        text = page.extract_text() or ""
        words = page.extract_words()

    m = DATE_LINE.search(text)
    if m:
        date = dt.datetime.strptime(m.group(1), "%B %d, %Y").date()
    else:  # fall back to the file name: MMDDYY or MMDDYYYY
        f = re.match(r"(\d{2})(\d{2})(\d{2}|\d{4})_", Path(path).name)
        y = int(f.group(3))
        date = dt.date(y + 2000 if y < 100 else y, int(f.group(1)), int(f.group(2)))

    lines = _lines(words)

    # header standby names: words to the right of "Standby:" on the AM / PM line
    standby = {"AM": [], "PM": []}
    for top, ws in lines:
        texts = [w["text"] for w in ws]
        for i, t in enumerate(texts[:-1]):
            if t == "Standby:" and i > 0 and texts[i - 1] in ("AM", "PM"):
                standby[texts[i - 1]] = _split_names(" ".join(texts[i + 1:]))

    # column boundaries from the table header
    hdr = {w["text"]: w for w in words if w["text"] in ("Morning", "Afternoon", "Proceedings")}
    if len(hdr) < 3:
        raise ValueError("table header not found")
    c = {k: (v["x0"] + v["x1"]) / 2 for k, v in hdr.items()}
    am_pm = (c["Morning"] + c["Afternoon"]) / 2
    pm_proc = (c["Afternoon"] + c["Proceedings"]) / 2
    name_am = c["Morning"] - (am_pm - c["Morning"])
    header_top = hdr["Morning"]["top"]
    footer_top = min((w["top"] for w in words if w["text"] == "Upcoming"), default=1e9)

    rows = []
    for top, ws in lines:
        if top <= header_top + 2 or top >= footer_top - 2:
            continue
        label = [w for w in ws if w["x1"] <= name_am]
        # drop the c / x confirmation mark
        if label and label[0]["text"].lower() in ("c", "x") and len(label) > 1:
            label = label[1:]
        label_txt = " ".join(w["text"] for w in label)
        if not label_txt or "Senior" in label_txt:
            continue
        am = " ".join(w["text"] for w in ws if name_am < w["x0"] < am_pm)
        pm = " ".join(w["text"] for w in ws if am_pm < w["x0"] < pm_proc)
        rows.append({"label": label_txt, "AM": am.strip(), "PM": pm.strip()})
    return {"date": date, "standby": standby, "rows": rows}


# ---------------------------------------------------------------- counting
def split_label(label, reporters):
    """'Cooper/Lisa M.' -> ('Cooper', 'Lisa M.'); 'Jan' -> (None, 'Jan'); 'Leon' -> ('Leon', None)."""
    label = re.sub(r"\s*\((MJ|Bankruptcy|Visiting)\)\s*$", "", label)
    if "/" in label:
        judge, rep = label.split("/", 1)
        return judge.strip(), rep.strip() or None
    if label in reporters:
        return None, label
    return label, None


# Words that carry no assignment by themselves (proceeding codes, notes, markers).
NOISE = {"in", "out", "standby", "and", "unavailable", "x", "xx", "xxx", "w", "am", "pm",
         "a.m.", "p.m.", "amended", "cals", "remote", "-remote"}
# Cells that say the reporter is busy with a daily transcript for the other session.
DAILY = re.compile(r"\b(a\.?m\.?|p\.?m\.?)\s*daily\b", re.I)
# Jury deliberations with no time: counts as a session (setting, see COUNT_DELIBS).
DELIBS = re.compile(r"^\s*delibs?\.?\s*$", re.I)
COUNT_DELIBS = True


def _norm(name):
    return name.strip().rstrip(".").lower()


def parse_cell(cell, row_rep, row_judge, reps, judges):
    """Who worked this session for this row.

    Returns (credits, unknown): credits is a list of (reporter or None, judge).
      * a time with no name after it -> the row's reporter
      * a reporter's name (with or without parentheses) -> that reporter covers this row's judge
      * a judge's name ("(Ali)", "Standby/AliKhan") -> the row's reporter is with that judge
        (the same job usually also appears in that judge's row; duplicates are merged later)
    reps / judges map normalised name -> canonical name.
    """
    if DAILY.search(cell):
        return [], []
    if DELIBS.match(cell):
        return ([(row_rep, row_judge)] if COUNT_DELIBS else []), []
    if re.fullmatch(r"\W*\(?\s*standby\s*\)?\W*", cell, re.I):
        return [], []
    # parentheses and separators carry no meaning of their own
    flat = re.sub(r"[()/+&,•@]|w/\S*", " ", cell, flags=re.I)
    flat = re.sub(r"(\d{1,2}:\d{2})", r" \1 ", flat)
    flat = re.sub(r"(?i)(standby)#?\d*|#\d*(standby)?", " ", flat)
    items = flat.split()
    credits, unknown = [], []
    pending = 0  # times seen that no name has claimed yet
    i = 0

    ctx = row_judge  # the judge the next time belongs to

    def flush():
        nonlocal pending
        if pending and row_rep:
            credits.append((row_rep, ctx))
            pending = 0

    while i < len(items):
        t = items[i]
        two = " ".join(items[i:i + 2])
        if TIME.match(t):
            if pending:
                flush()
            pending += 1
        elif _norm(two) in reps:
            credits.append((reps[_norm(two)], ctx)); pending = 0; i += 1
        elif _norm(t) in reps:
            credits.append((reps[_norm(t)], ctx)); pending = 0
        elif _norm(t) in judges:
            flush()
            ctx = judges[_norm(t)]
            credits.append((row_rep, ctx))
        elif re.search(r"[A-Za-z]{2,}", t) and t.lower() not in NOISE:
            unknown.append(t)
        i += 1
    if pending:
        credits.append((row_rep, ctx))
    return credits, unknown


def tally_day(cal, reporters, problems):
    """Return list of (reporter, session, judges) credits for one calendar."""
    reps = {_norm(r): r for r in reporters}
    judges = {_norm(j): j for j in JUDGES}
    credits = {}  # (reporter, session) -> set of judges
    am_credits = {}  # row label -> AM credits (for <--->)
    for session in ("AM", "PM"):
        for row in cal["rows"]:
            judge, row_rep = split_label(row["label"], reporters)
            cell = row[session]
            if not cell.strip():
                continue
            if session == "PM" and CONTINUED.search(cell):
                found = am_credits.get(row["label"], [])
                if not found:
                    problems.append(f"{cal['date']} PM: '<--->' for '{row['label']}' but no morning job")
            else:
                found, unknown = parse_cell(cell, row_rep, judge, reps, judges)
                if unknown:
                    problems.append(f"{cal['date']} {session}: '{row['label']}' cell '{cell}': "
                                    f"ignored {unknown}")
            if session == "AM":
                am_credits[row["label"]] = found
            for who, with_judge in found:
                if not who:
                    problems.append(f"{cal['date']} {session}: no reporter for "
                                    f"'{row['label']}' ({cell})")
                    continue
                credits.setdefault((who, session), set())
                if with_judge:
                    credits[(who, session)].add(with_judge)
    return [(r, s, ", ".join(sorted(j)) or "—") for (r, s), j in credits.items()]


def find_calendars(root):
    """Map date -> newest calendar PDF for that date (read-only scan)."""
    best = {}
    for p in root.rglob("*.pdf"):
        if not CAL_NAME.match(p.name):
            continue
        try:
            cal = read_calendar(p)
        except Exception as e:  # noqa: BLE001
            print(f"skip {p}: {e}", file=sys.stderr)
            continue
        mtime = p.stat().st_mtime
        amended = "amend" in p.name.lower()
        rank = (amended, mtime)
        d = cal["date"]
        # The typed date, the file name and the date folder usually agree. When they don't
        # (a stale typed date, a file dropped in the wrong folder), go with the majority.
        votes = [d]
        f = re.search(r"(\d{2})(\d{2})(\d{4}|\d{2})(?!\d)", p.name)
        if f:
            y = int(f.group(3))
            try:
                votes.append(dt.date(y + 2000 if y < 100 else y, int(f.group(1)), int(f.group(2))))
            except ValueError:
                pass
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.parent.name):
            votes.append(dt.date.fromisoformat(p.parent.name))
        pick = max(votes, key=lambda v: (votes.count(v), v == votes[1] if len(votes) > 1 else False))
        if any(v != pick for v in votes):
            MISDATED.append((pick, f"{p.relative_to(root)}: dates disagree "
                                   f"({', '.join(f'{v:%b %d}' for v in votes)}); used {pick:%b %d}"))
            d = cal["date"] = pick
        if d not in best or rank > best[d][0]:
            best[d] = (rank, p, cal)
    return {d: (p, cal) for d, (_, p, cal) in best.items()}


def main(argv):
    now = dt.datetime.now()
    cals = find_calendars(CAL_ROOT)
    end = dt.date.fromisoformat(argv[1]) if len(argv) > 1 else window_end(now, cals)
    n = int(argv[2]) if len(argv) > 2 else BUSINESS_DAYS
    days, skipped_holidays = business_window(end, n)

    # reporters = everyone after a "/" in a row label, or on standby, anywhere recent
    reporters = set()
    for _, cal in cals.values():
        for row in cal["rows"]:
            lbl = re.sub(r"\s*\((MJ|Bankruptcy|Visiting)\)\s*$", "", row["label"])
            if "/" in lbl and lbl.split("/", 1)[1].strip():
                reporters.add(lbl.split("/", 1)[1].strip())
        for names in cal["standby"].values():
            reporters.update(names)
    for _, cal in cals.values():
        for row in cal["rows"]:
            j, _r = split_label(row["label"], reporters)
            if j:
                JUDGES.add(j)

    window = {d.isoformat() for d in days}
    problems = [m for d, m in MISDATED if d.isoformat() in window]
    assign = defaultdict(list)
    standby = defaultdict(list)
    day_info = []
    seen_in_window = set()
    for d in days:
        if d not in cals:
            day_info.append({"date": d.isoformat(), "file": None})
            problems.append(f"{d}: no calendar found")
            continue
        path, cal = cals[d]
        day_info.append({"date": d.isoformat(), "file": str(path.relative_to(CAL_ROOT))})
        for row in cal["rows"]:
            _, rep = split_label(row["label"], reporters)
            if rep:
                seen_in_window.add(rep)
        for rep, session, judge in tally_day(cal, reporters, problems):
            assign[rep].append({"date": d.isoformat(), "session": session, "judge": judge})
        for session, names in cal["standby"].items():
            for n in names:
                standby[n].append({"date": d.isoformat(), "session": session})

    everyone = sorted(seen_in_window | set(assign) | set(standby))
    data = {
        "generated": now.isoformat(timespec="minutes"),
        "through": end.isoformat(),
        "days": day_info,
        "holidaysSkipped": [{"date": d.isoformat(), "name": n} for d, n in skipped_holidays],
        "reporters": [
            {
                "name": n,
                "assignments": len(assign[n]),
                "standby": len(standby[n]),
                "detail": sorted(assign[n], key=lambda x: (x["date"], x["session"])),
                "standbyDetail": standby[n],
            }
            for n in everyone
        ],
        "notes": problems,
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"window {days[0]} .. {days[-1]}; {len(everyone)} reporters; wrote {OUT}")
    for p in problems:
        print("note:", p)


if __name__ == "__main__":
    main(sys.argv)
