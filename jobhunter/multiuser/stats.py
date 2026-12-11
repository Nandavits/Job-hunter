"""The Stats page: what the server collects (shared counts, no one's personal data) and the user's own list.
Charts are plain SVG drawn on the server, so the page needs no script (the site's security policy stays strict).
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from html import escape as esc

from sqlalchemy import and_, func, select

from .schema import matches, postings, tasks

DAYS = 14
COLORS = ["#d4af37", "#f1d27a", "#8fb3ff", "#7fd1a8", "#e58f8f", "#c49bff", "#ffb86b", "#6fd3e0", "#b0b0b0"]


def _day(ts: float) -> str:
    return date.fromtimestamp(ts).isoformat()


def bar_chart(labels: list[str], values: list[int], height: int = 160, color: str = "#d4af37",
              highlight_last: bool = True) -> str:
    """Vertical bars with the number on top and the label below."""
    n = max(1, len(values))
    top = max(values or [0]) or 1
    w = 640
    slot = w / n
    bar = max(6, slot * 0.62)
    parts = []
    for i, (lab, v) in enumerate(zip(labels, values)):
        h = int((height - 34) * v / top)
        x = i * slot + (slot - bar) / 2
        y = height - 18 - h
        fill = "#f1d27a" if highlight_last and i == n - 1 else color
        parts.append(f'<rect x="{x:.1f}" y="{y}" width="{bar:.1f}" height="{h}" rx="3" fill="{fill}"><title>{esc(lab)}: {v}</title></rect>'
                     f'<text x="{x + bar / 2:.1f}" y="{y - 4}" text-anchor="middle" class="v">{v}</text>'
                     f'<text x="{x + bar / 2:.1f}" y="{height - 4}" text-anchor="middle" class="l">{esc(lab)}</text>')
    return f'<svg class="chart" viewBox="0 0 {w} {height}" role="img">{"".join(parts)}</svg>'


def hbars(rows: list[tuple[str, int]], color: str = "#d4af37") -> str:
    """Horizontal bars: one line per item, longest first."""
    if not rows:
        return '<p class="muted">Nothing yet.</p>'
    top = max(v for _, v in rows) or 1
    lines = "".join(
        f'<div class="hb"><span class="hl" title="{esc(k)}">{esc(k)}</span>'
        f'<span class="ht"><i style="width:{max(1, int(100 * v / top))}%;background:{color}"></i></span>'
        f'<b>{v}</b></div>' for k, v in rows)
    return f'<div class="hbars">{lines}</div>'


def stacked_days(days: list[str], series: dict[str, list[int]], height: int = 190) -> str:
    """Stacked bars per day, one colour per source (top sources; the rest as 'other')."""
    w, n = 640, max(1, len(days))
    totals = [sum(s[i] for s in series.values()) for i in range(len(days))]
    top = max(totals or [0]) or 1
    slot, bar = w / n, max(6, w / n * 0.62)
    parts = []
    for i, d in enumerate(days):
        y = height - 18
        x = i * slot + (slot - bar) / 2
        for k, (name, vals) in enumerate(series.items()):
            v = vals[i]
            if not v:
                continue
            h = (height - 34) * v / top
            y -= h
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar:.1f}" height="{h:.1f}" fill="{COLORS[k % len(COLORS)]}">'
                         f'<title>{esc(d)} · {esc(name)}: {v}</title></rect>')
        parts.append(f'<text x="{x + bar / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" class="v">{totals[i]}</text>'
                     f'<text x="{x + bar / 2:.1f}" y="{height - 4}" text-anchor="middle" class="l">{esc(d[5:])}</text>')
    legend = "".join(f'<span><i style="background:{COLORS[k % len(COLORS)]}"></i>{esc(name)}</span>'
                     for k, name in enumerate(series))
    return f'<svg class="chart" viewBox="0 0 {w} {height}" role="img">{"".join(parts)}</svg><div class="legend">{legend}</div>'


EMAIL_SITES = [("linkedin.", "LinkedIn"), ("stepstone.", "StepStone"), ("indeed.", "Indeed"), ("xing.", "XING"),
               ("glassdoor.", "Glassdoor"), ("naukri.", "Naukri"), ("foundit.", "Foundit"), ("monsterindia", "Foundit"),
               ("interamt.", "Interamt"), ("absolventa.", "Absolventa"), ("kimeta.", "Kimeta"), ("yourfirm.", "yourfirm"),
               ("jobware.", "Jobware"), ("jobvector.", "jobvector"), ("germantechjobs.", "GermanTechJobs"),
               ("get-in-it.", "get-in-IT"), ("welcometothejungle.", "Welcome to the Jungle"), ("otta.", "Welcome to the Jungle"),
               ("wellfound.", "Wellfound"), ("efinancialcareers.", "eFinancialCareers"), ("jobruf.", "jobruf"),
               ("instahyre.", "Instahyre"), ("cutshort.", "Cutshort"), ("hirist.", "Hirist"), ("shine.com", "Shine"),
               ("timesjobs.", "TimesJobs"), ("internshala.", "Internshala"), ("empfehlungsbund.", "Empfehlungsbund"),
               ("goodjobs.", "goodjobs"), ("joblift.", "Joblift"), ("karriere-familienunternehmen", "Familienunternehmen")]


VIA_NAMES = {"linkedin": "LinkedIn", "stepstone": "StepStone", "indeed": "Indeed", "xing": "XING",
             "glassdoor": "Glassdoor", "naukri": "Naukri", "foundit": "Foundit", "monsterindia": "Foundit",
             "interamt": "Interamt", "absolventa": "Absolventa", "kimeta": "Kimeta", "yourfirm": "yourfirm",
             "jobware": "Jobware", "jobvector": "jobvector", "germantechjobs": "GermanTechJobs", "get-in-it": "get-in-IT",
             "welcometothejungle": "Welcome to the Jungle", "otta": "Welcome to the Jungle", "wellfound": "Wellfound",
             "angellist": "Wellfound", "efinancialcareers": "eFinancialCareers", "jobruf": "jobruf",
             "instahyre": "Instahyre", "cutshort": "Cutshort", "hirist": "Hirist", "shine": "Shine",
             "timesjobs": "TimesJobs", "internshala": "Internshala", "empfehlungsbund": "Empfehlungsbund",
             "goodjobs": "goodjobs", "joblift": "Joblift", "karriere-familienunternehmen": "Familienunternehmen",
             "entrepreneursclub": "Familienunternehmen", "mediapioneer": "Media Pioneer",
             "company-alert": "Company job alerts", "unstop": "Unstop", "apna": "Apna"}


def source_label(source: str, url: str, source_name, via: str = "") -> str:
    """'Job alert email' split by the site that sent it: 'LinkedIn (alert email)'."""
    if source == "email":
        if via:
            return f"{VIA_NAMES.get(via, via.capitalize())} (alert email)"
        u = (url or "").lower()
        site = next((name for key, name in EMAIL_SITES if key in u), "")
        return f"{site} (alert email)" if site else "Other alert email"
    return source_name(source or "?")


def reason_group(reason: str) -> str:
    r = (reason or "").lower()
    for key, label in (("duplicate", "Duplicate of another listing"), ("expired", "Expired / closed"),
                       ("closed", "Expired / closed"), ("years", "Asks for more experience"),
                       ("posted", "Posted too long ago"), ("low match", "Low match score"),
                       ("no ad text", "No ad text to check"), ("needs german", "Needs more German"),
                       ("german", "Needs more German"), ("ai check", "AI check: missing requirements"),
                       ("title contains", "Title excluded (senior, working student …)"),
                       ("location", "Location not wanted"), ("company", "Company excluded")):
        if key in r:
            return label
    return re.sub(r"\d+", "#", reason)[:40] or "Other"


def _by_source(rows, days, source_name) -> dict[str, list[int]]:
    by_source: dict[str, list[int]] = {}
    for ts, src, url, via in rows:
        if not ts:
            continue
        d = _day(ts)
        if d in days:
            by_source.setdefault(source_label(src, url, source_name, via or ""), [0] * len(days))[days.index(d)] += 1
    return by_source


def _stack(by_source: dict[str, list[int]], n: int) -> dict[str, list[int]]:
    ordered = sorted(by_source.items(), key=lambda kv: -sum(kv[1]))
    series = dict(ordered[:8])
    if len(ordered) > 8:
        series["Other"] = [sum(v[i] for _, v in ordered[8:]) for i in range(n)]
    return series


def page_body(engine, uid: str, as_user, source_name, admin: bool = False) -> str:
    now = time.time()
    since = now - DAYS * 86400
    days = [(date.today() - timedelta(days=DAYS - 1 - i)).isoformat() for i in range(DAYS)]
    p, m, t = postings.c, matches.c, tasks.c
    with as_user(engine, uid) as conn:                     # only the jobs that reached YOUR list
        mine_rows = conn.execute(select(m.matched_at, p.source, p.url, p.via).join(postings, p.uid == m.posting_uid)
                                 .where(and_(m.user_id == uid, m.matched_at >= since))).all()
        mine = conn.execute(select(m.matched_at, m.status, m.applied_at, m.excluded_reason)
                            .where(m.user_id == uid)).all()
    with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            from sqlalchemy import text
            runs = conn.execute(text("SELECT locked_at, finished_at, error FROM search_history WHERE kind='collect' "
                                     "AND status='done' AND finished_at >= :s ORDER BY finished_at"),
                                {"s": now - 2 * 86400}).all()
        else:
            runs = conn.execute(select(func.coalesce(t.started_at, t.locked_at), t.finished_at, t.error)
                                .where(and_(t.kind == "collect", t.status == "done", t.finished_at >= now - 2 * 86400))
                                .order_by(t.finished_at)).all()
        server = ""
        if admin:                                          # the whole server: admin only
            rows = conn.execute(select(p.collected_at, p.source, p.url, p.via).where(p.collected_at >= since)).all()
            total = conn.execute(select(func.count()).select_from(postings)).scalar() or 0
            open_jobs = conn.execute(select(func.count()).select_from(postings).where(p.closed.is_(False))).scalar() or 0
            merged = conn.execute(select(func.count()).select_from(postings).where(p.sources.like("%,%"))).scalar() or 0
            all_src = _by_source(rows, days, source_name)
            s_tiles = "".join(f'<div class="tile"><b>{v}</b><span>{esc(k)}</span></div>' for k, v in (
                ("collected today", sum(v[-1] for v in all_src.values())),
                ("collected in 7 days", sum(sum(v[-7:]) for v in all_src.values())),
                ("jobs stored", total), ("still open", open_jobs), ("found on several sites (kept once)", merged)))
            server = (f'<div class="card"><h3>Whole server (admin only)</h3><p class="muted">Everything collected for all '
                      f'users together, before each person’s filters.</p><div class="tiles">{s_tiles}</div>'
                      f'{stacked_days(days, _stack(all_src, DAYS))}'
                      f'<p class="muted">Per source, last 7 days</p>'
                      f'{hbars(sorted(((k, sum(v[-7:])) for k, v in all_src.items()), key=lambda kv: -kv[1]))}</div>')

    by_source = _by_source(mine_rows, days, source_name)
    series = _stack(by_source, DAYS)
    per_source = sorted(((k, sum(v[-7:])) for k, v in by_source.items()), key=lambda kv: -kv[1])

    run_labels, run_new, run_min = [], [], []
    for start, end, note in runs[-24:]:
        new = re.search(r"(\d+) new jobs", note or "")
        run_labels.append(datetime.fromtimestamp(end).strftime("%H:%M"))
        run_new.append(int(new.group(1)) if new else 0)
        run_min.append(int(((end or 0) - (start or end or 0)) // 60))
    last_run = datetime.fromtimestamp(runs[-1][1]).strftime("%d %b %H:%M") if runs else "–"

    my_new = [0] * DAYS
    my_applied = [0] * DAYS
    status_n: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for matched_at, status, applied_at, reason in mine:
        status_n[status] = status_n.get(status, 0) + 1
        if matched_at and _day(matched_at) in days and status != "skipped":
            my_new[days.index(_day(matched_at))] += 1
        if applied_at and applied_at[:10] in days:
            my_applied[days.index(applied_at[:10])] += 1
        if status == "skipped":
            g = reason_group(reason)
            reasons[g] = reasons.get(g, 0) + 1

    tiles = "".join(f'<div class="tile"><b>{v}</b><span>{esc(k)}</span></div>' for k, v in (
        ("jobs for you today", sum(v[-1] for v in by_source.values())),
        ("for you in 7 days", sum(sum(v[-7:]) for v in by_source.values())),
        ("searches in 48 h", len(runs)), ("last search", last_run)))
    my_tiles = "".join(f'<div class="tile"><b>{status_n.get(s, 0) if s != "open" else status_n.get("new", 0) + status_n.get("prepared", 0)}</b>'
                       f'<span>{label}</span></div>' for s, label in (("open", "open for you"), ("applied", "applied"),
                                                                       ("interview", "interviews"), ("offer", "offers"),
                                                                       ("rejected", "rejected"), ("skipped", "skipped")))
    return f"""
<style>.tiles{{display:flex;flex-wrap:wrap;gap:10px;margin:8px 0 4px}}.tile{{background:#0f0f11;border:1px solid #2a2a2e;border-radius:10px;padding:10px 14px;min-width:120px}}
.tile b{{display:block;font-size:22px;color:var(--gold2)}}.tile span{{font-size:12px;color:#aaa}}
.chart{{width:100%;height:auto;margin:6px 0}}.chart .v{{fill:#eee;font-size:11px}}.chart .l{{fill:#999;font-size:10px}}
.legend{{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:#ccc}}.legend i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}}
.hbars{{display:grid;gap:6px}}.hb{{display:grid;grid-template-columns:230px 1fr 50px;gap:10px;align-items:center;font-size:13px}}
.hl{{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#ddd}}.ht{{background:#1d1d20;border-radius:4px;height:12px;overflow:hidden}}
.ht i{{display:block;height:100%}}.hb b{{text-align:right;color:#eee}}</style>
<div class="card"><h3>Jobs that reached your list</h3><p class="muted">Every job matched to your profile (including the
ones then skipped), by the source it came from.</p><div class="tiles">{tiles}</div></div>
<div class="card"><h3>Your jobs per day (last {DAYS} days)</h3><p class="muted">By source. Hover a bar for the number.</p>
{stacked_days(days, series)}</div>
<div class="card"><h3>Your jobs per source (last 7 days)</h3><p class="muted">Alert emails are split by the site that
sent them; company careers sites are grouped by their job system (Greenhouse, Personio …).</p>{hbars(per_source)}</div>
<div class="card"><h3>Your list</h3><div class="tiles">{my_tiles}</div>
<p class="muted">New jobs for you per day (not skipped)</p>{bar_chart([d[5:] for d in days], my_new)}
<p class="muted">Applications per day</p>{bar_chart([d[5:] for d in days], my_applied, color="#7fd1a8")}
<h3 style="margin-top:14px">Why jobs were skipped for you</h3>{hbars(sorted(reasons.items(), key=lambda kv: -kv[1])[:12], color="#e58f8f")}</div>
<div class="card"><h3>Each search round (last 48 hours)</h3><p class="muted">New jobs saved per round for everyone
(one search runs for all users about every 30 minutes).</p>
{bar_chart(run_labels, run_new) if run_labels else '<p class="muted">No finished search yet.</p>'}
<p class="muted">Minutes per round</p>{bar_chart(run_labels, run_min, height=120, color="#8fb3ff") if run_labels else ''}</div>
{server}"""
