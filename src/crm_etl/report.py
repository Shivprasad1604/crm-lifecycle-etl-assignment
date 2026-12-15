"""Control Tower: one self-contained HTML file (no JS libraries, no network).

Built from the warehouse only, so it shows exactly what was published.
Every chart has a table next to or under it; hovering a mark shows its value.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

E = html.escape
GROUP_VAR = {"Pipeline": "var(--s1)", "Customer": "var(--s2)", "Closed": "var(--s3)", "New": "var(--muted)"}
PRIO_VAR = {"P1": "var(--p1)", "P2": "var(--p2)", "P3": "var(--p3)", "P4": "var(--p4)"}


def _q(conn: sqlite3.Connection, sql: str, *args: Any) -> List[sqlite3.Row]:
    return conn.execute(sql, args).fetchall()


def _money(x: float) -> str:
    return "${:,.0f}".format(x or 0)


# ------------------------------------------------------------- rule rendering

def cond_text(c: Any) -> str:
    if c is None:
        return "always (catch-all)"
    if "all" in c:
        return " AND ".join(_wrap(cond_text(x)) for x in c["all"])
    if "any" in c:
        return " OR ".join(_wrap(cond_text(x)) for x in c["any"])
    if "not" in c:
        return "NOT " + _wrap(cond_text(c["not"]))
    v = c.get("value")
    v = v[1:] if isinstance(v, str) and v.startswith("$") else json.dumps(v)
    return f"{c['fact']} {c['op']} {v}"


def _wrap(s: str) -> str:
    return f"({s})" if " AND " in s or " OR " in s else s


# ------------------------------------------------------------------- charts

def hbars(rows: List[Tuple[str, int, str]], width: int = 520, unit: str = "leads") -> str:
    """Horizontal bars with labels on the left and values at the bar end."""
    if not rows:
        return "<p class='muted'>No data.</p>"
    mx = max(v for _, v, _ in rows) or 1
    bar_h, gap, label_w = 18, 8, 210
    h = len(rows) * (bar_h + gap)
    parts = [f"<svg viewBox='0 0 {width} {h}' class='chart' role='img'>"]
    for i, (label, v, color) in enumerate(rows):
        y = i * (bar_h + gap)
        w = max(2, (width - label_w - 60) * v / mx)
        parts.append(
            f"<g class='mark'><title>{E(label)}: {v} {unit}</title>"
            f"<rect x='{label_w - 10}' y='{y - 3}' width='{width - label_w + 10}' height='{bar_h + 6}' fill='transparent'/>"
            f"<text x='{label_w - 10}' y='{y + 13}' text-anchor='end' class='lbl'>{E(label)}</text>"
            f"<rect x='{label_w}' y='{y}' width='{w:.1f}' height='{bar_h}' rx='4' fill='{color}'/>"
            f"<text x='{label_w + w + 6:.1f}' y='{y + 13}' class='val'>{v}</text></g>")
    parts.append("</svg>")
    return "".join(parts)


def prio_stack(counts: Dict[str, int], total_max: int, width: int = 300) -> str:
    total = sum(counts.values())
    if not total:
        return "<svg viewBox='0 0 300 14' class='chart'><rect x='0' y='0' width='300' height='14' rx='4' fill='var(--grid)'/></svg>"
    x, parts = 0.0, [f"<svg viewBox='0 0 {width} 14' class='chart'>"]
    scale = width / max(total_max, 1)
    for p in ("P1", "P2", "P3", "P4"):
        n = counts.get(p, 0)
        if not n:
            continue
        w = n * scale
        parts.append(f"<g class='mark'><title>{p}: {n}</title><rect x='{x:.1f}' y='0' width='{max(w - 2, 1):.1f}' "
                     f"height='14' rx='3' fill='{PRIO_VAR[p]}'/></g>")
        x += w
    parts.append("</svg>")
    return "".join(parts)


def line_chart(dates: List[str], series: Dict[str, List[int]], width: int = 760, height: int = 240) -> str:
    if len(dates) < 2:
        return "<p class='muted'>Run the backfill to see history.</p>"
    pad_l, pad_r, pad_t, pad_b = 40, 110, 12, 26
    mx = max(max(v) for v in series.values()) or 1
    mx = ((mx // 20) + 1) * 20
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    X = lambda i: pad_l + pw * i / (len(dates) - 1)  # noqa: E731
    Y = lambda v: pad_t + ph * (1 - v / mx)  # noqa: E731
    out = [f"<svg viewBox='0 0 {width} {height}' class='chart' role='img'>"]
    for t in range(0, mx + 1, max(mx // 4, 1)):
        out.append(f"<line x1='{pad_l}' x2='{pad_l + pw}' y1='{Y(t):.1f}' y2='{Y(t):.1f}' class='grid'/>"
                   f"<text x='{pad_l - 6}' y='{Y(t) + 4:.1f}' text-anchor='end' class='axis'>{t}</text>")
    for i in (0, len(dates) // 2, len(dates) - 1):
        out.append(f"<text x='{X(i):.1f}' y='{height - 6}' text-anchor='middle' class='axis'>{dates[i][5:]}</text>")
    ends = []
    for name, vals in series.items():
        pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals))
        out.append(f"<polyline points='{pts}' fill='none' stroke='{GROUP_VAR[name]}' stroke-width='2' "
                   f"stroke-linejoin='round'/>")
        ends.append([Y(vals[-1]), name, vals[-1]])
    ends.sort()
    for i in range(1, len(ends)):  # keep end labels apart
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 14)
    for y, name, v in ends:
        out.append(f"<text x='{pad_l + pw + 8}' y='{y + 4:.1f}' class='lbl'>{name} {v}</text>")
    # hover columns: one per day
    step = pw / (len(dates) - 1)
    for i, d in enumerate(dates):
        tip = f"{d}: " + ", ".join(f"{n} {series[n][i]}" for n in series)
        out.append(f"<g class='col'><title>{E(tip)}</title><rect x='{X(i) - step / 2:.1f}' y='{pad_t}' "
                   f"width='{step:.1f}' height='{ph}' fill='transparent'/><line x1='{X(i):.1f}' x2='{X(i):.1f}' "
                   f"y1='{pad_t}' y2='{pad_t + ph}' class='xhair'/></g>")
    out.append("</svg>")
    return "".join(out)


def sankey(flows: Counter, left_order: List[str], right_order: List[str], group_of: Dict[str, str],
           d0: str, d1: str, width: int = 860, height: int = 460) -> str:
    total = sum(flows.values())
    if not total:
        return ""
    node_w, gap, label_w = 12, 7, 200
    lefts = [n for n in left_order if any(flows[(n, r)] for r in right_order)]
    rights = [n for n in right_order if any(flows[(l, n)] for l in left_order)]
    usable = height - 30 - gap * (max(len(lefts), len(rights)) - 1)
    k = usable / total
    x0, x1 = label_w, width - label_w

    def layout(nodes: List[str], side: str) -> Dict[str, float]:
        y, pos = 24.0, {}
        for n in nodes:
            pos[n] = y
            size = sum(flows[(n, r)] for r in rights) if side == "L" else sum(flows[(l, n)] for l in lefts)
            y += size * k + gap
        return pos

    ly, ry = layout(lefts, "L"), layout(rights, "R")
    out = [f"<svg viewBox='0 0 {width} {height}' class='chart' role='img'>",
           f"<text x='{x0}' y='12' class='axis' text-anchor='middle'>{d0}</text>",
           f"<text x='{x1 + node_w}' y='12' class='axis' text-anchor='middle'>{d1}</text>"]
    loff = {n: ly[n] for n in lefts}
    roff = {n: ry[n] for n in rights}
    for l in lefts:
        for r in rights:
            n = flows[(l, r)]
            if not n:
                continue
            h = n * k
            ya, yb = loff[l], roff[r]
            loff[l] += h
            roff[r] += h
            mx = (x0 + node_w + x1) / 2
            moved = l != r
            path = (f"M{x0 + node_w},{ya:.1f} C{mx},{ya:.1f} {mx},{yb:.1f} {x1},{yb:.1f} "
                    f"L{x1},{yb + h:.1f} C{mx},{yb + h:.1f} {mx},{ya + h:.1f} {x0 + node_w},{ya + h:.1f} Z")
            out.append(f"<g class='mark band'><title>{E(l)} → {E(r)}: {n} lead(s)</title>"
                       f"<path d='{path}' fill='{GROUP_VAR[group_of.get(l, 'New')]}' "
                       f"fill-opacity='{0.55 if moved else 0.18}'/></g>")
    for side, nodes, pos, x in (("L", lefts, ly, x0), ("R", rights, ry, x1)):
        for n in nodes:
            size = sum(flows[(n, r)] for r in rights) if side == "L" else sum(flows[(l, n)] for l in lefts)
            h = max(size * k, 1.5)
            out.append(f"<rect x='{x}' y='{pos[n]:.1f}' width='{node_w}' height='{h:.1f}' rx='2' "
                       f"fill='{GROUP_VAR[group_of.get(n, 'New')]}'/>")
            tx, anchor = (x - 6, "end") if side == "L" else (x + node_w + 6, "start")
            out.append(f"<text x='{tx}' y='{pos[n] + h / 2 + 4:.1f}' text-anchor='{anchor}' class='lbl'>"
                       f"{E(n)} <tspan class='val'>{size}</tspan></text>")
    out.append("</svg>")
    return "".join(out)


def table(headers: List[str], rows: List[List[Any]], cls: str = "") -> str:
    th = "".join(f"<th>{E(str(h))}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c if isinstance(c, Markup) else E(str(c))}</td>" for c in r) + "</tr>"
                   for r in rows)
    return f"<div class='tbl {cls}'><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>"


class Markup(str):
    """A string that is already HTML."""


def pill(text: str, var: str) -> Markup:
    return Markup(f"<span class='pill' style='--c:{var}'>{E(text)}</span>")


# ------------------------------------------------------------------- report

def build_report(conn: sqlite3.Connection, path: Path) -> Path:
    run = conn.execute("SELECT * FROM run_log WHERE mode='nightly' AND status='PUBLISHED' "
                       "ORDER BY as_of_date DESC, run_id DESC LIMIT 1").fetchone()
    if run is None:
        raise RuntimeError("no published nightly run yet: run `python pipeline.py run --as-of ...` first")
    as_of, ver = run["as_of_date"], run["rule_version"]
    counts = json.loads(run["counts_json"])
    audits = json.loads(run["audits_json"])
    rules = json.loads(conn.execute("SELECT rules_json FROM rule_versions WHERE rule_version=?",
                                    (ver,)).fetchone()[0])
    sha = conn.execute("SELECT sha256 FROM rule_versions WHERE rule_version=?", (ver,)).fetchone()[0]
    stages = rules["stages"]
    group_of = {s: m["group"] for s, m in stages.items()}
    stage_order = sorted(stages, key=lambda s: stages[s]["order"])

    cur = _q(conn, "SELECT l.*, d.first_name, d.last_name, d.company, d.owner FROM v_lifecycle_current l "
                   "JOIN dim_lead d USING (lead_id)")
    by_stage = Counter(r["stage"] for r in cur)
    raw_total = sum(c["raw"] for k, c in counts.items() if k != "routed")
    q_total = sum(c["quarantined"] for k, c in counts.items() if k != "routed")
    p1 = sum(1 for r in cur if r["priority"] == "P1")
    renew_ltv = sum(r["ltv"] for r in cur if r["stage_group"] == "Customer"
                    and r["days_to_contract_end"] is not None and 0 <= r["days_to_contract_end"] <= 90)
    supp = sum(1 for r in cur if r["contact_policy"] != "OK")
    warns = [a for a in audits if a["status"] != "PASS"]

    kpis = [
        (f"{raw_total:,}", "raw records in", f"5 files, extract {run['extract_date']}"),
        (f"{len(cur)}", "golden leads routed", f"{counts['leads']['merged_duplicates']} duplicates merged"),
        (f"{q_total}", "records quarantined", "every one with a reason"),
        (f"{p1}", "P1 leads due tomorrow", "SLA: respond within 1 day"),
        (_money(renew_ltv), "LTV in renewal window", "contracts ending in 0–90 days"),
        (f"{supp}", "contacts suppressed", "no marketing during escalations"),
    ]
    kpi_html = "".join(f"<div class='kpi'><div class='big'>{E(v)}</div><div class='k'>{E(k)}</div>"
                       f"<div class='muted small'>{E(s)}</div></div>" for v, k, s in kpis)

    # --- data flow / conservation
    flow_rows = []
    for src in ("leads", "activities", "opportunities", "orders", "tickets"):
        c = counts[src]
        flow_rows.append([f"{src}.csv", c["raw"], c["clean"], c["quarantined"], c.get("merged_duplicates", 0),
                          Markup("<span class='ok'>✔ balanced</span>")
                          if c["raw"] == c["clean"] + c["quarantined"] + c.get("merged_duplicates", 0)
                          else Markup("<span class='bad'>✖ leak</span>")])
    rejects = _q(conn, "SELECT reason_code, COUNT(*) n, GROUP_CONCAT(DISTINCT source_file) f, MIN(reason_detail) ex "
                       "FROM dq_rejects WHERE extract_date=? GROUP BY reason_code ORDER BY n DESC", run["extract_date"])
    issues = _q(conn, "SELECT issue_code, severity, COUNT(*) n, MIN(original_value) o, MIN(cleaned_value) c "
                      "FROM dq_issues WHERE extract_date=? GROUP BY issue_code, severity ORDER BY n DESC",
                run["extract_date"])
    merges = _q(conn, "SELECT * FROM dq_merges WHERE extract_date=? ORDER BY master_lead_id", run["extract_date"])

    # --- stages
    stage_bars = hbars([(s, by_stage.get(s, 0), GROUP_VAR[group_of[s]]) for s in stage_order])

    # --- teams
    team_rows: Dict[str, List[sqlite3.Row]] = defaultdict(list)
    for r in sorted(cur, key=lambda r: (r["priority"], r["respond_by"], -r["value"], -r["score"])):
        team_rows[r["team"]].append(r)
    tmax = max((len(v) for v in team_rows.values()), default=1)
    team_cards = []
    for team in rules["teams"]:
        rows = team_rows.get(team, [])
        pc = Counter(r["priority"] for r in rows)
        top = "".join(
            f"<li>{pill(r['priority'], PRIO_VAR[r['priority']])} <b>{E(r['lead_id'])}</b> "
            f"{E(r['company'] or '')}<div class='muted small'>{E(r['reason'])}</div></li>" for r in rows[:3])
        team_cards.append(
            f"<div class='card team'><div class='th'><h3>{E(team)}</h3><span class='big2'>{len(rows)}</span></div>"
            f"{prio_stack(pc, tmax)}<div class='muted small'>"
            + " · ".join(f"{p} {pc.get(p, 0)}" for p in ("P1", "P2", "P3", "P4"))
            + f"</div><ol>{top or '<li class=muted>queue empty</li>'}</ol></div>")
    legend = "".join(f"<span class='lg'><i style='background:{PRIO_VAR[p]}'></i>{p} · {d}d SLA</span>"
                     for p, d in rules["sla_days"].items())

    # --- conflicts
    conflicts = [[r["lead_id"], r["company"], r["stage"], r["team"], ", ".join(json.loads(r["cc_teams"])),
                  r["reason"]] for r in cur if json.loads(r["cc_teams"])]

    # --- time machine
    dates = [r[0] for r in _q(conn, "SELECT DISTINCT as_of_date FROM lead_lifecycle WHERE rule_version=? "
                                    "AND as_of_date<=? ORDER BY 1", ver, as_of)]
    series = {g: [0] * len(dates) for g in ("Pipeline", "Customer", "Closed")}
    idx = {d: i for i, d in enumerate(dates)}
    for d, g, n in _q(conn, "SELECT as_of_date, stage_group, COUNT(*) FROM lead_lifecycle WHERE rule_version=? "
                            "AND as_of_date<=? GROUP BY 1,2", ver, as_of):
        series[g][idx[d]] = n
    sankey_html, transitions = "", []
    if len(dates) > 1:
        d0 = max([d for d in dates if d <= str(dt.date.fromisoformat(as_of) - dt.timedelta(days=30))] or [dates[0]])
        before = {r[0]: r[1] for r in _q(conn, "SELECT lead_id, stage FROM lead_lifecycle WHERE as_of_date=? AND "
                                               "rule_version=?", d0, ver)}
        new_label = "Not in CRM yet"
        flows = Counter((before.get(r["lead_id"], new_label), r["stage"]) for r in cur)
        sankey_html = sankey(flows, stage_order + [new_label], stage_order, group_of, d0, as_of)
        transitions = _q(conn, "SELECT from_stage, to_stage, COUNT(*) n FROM v_stage_transitions WHERE rule_version=? "
                               "AND as_of_date>? AND as_of_date<=? GROUP BY 1,2 ORDER BY n DESC LIMIT 12",
                         ver, d0, as_of)

    # --- what-if
    whatif_html = "<p class='muted'>Run <code>python pipeline.py whatif --as-of …</code> to compare rulebooks.</p>"
    others = _q(conn, "SELECT DISTINCT rule_version FROM lead_lifecycle WHERE as_of_date=? AND rule_version<>?",
                as_of, ver)
    for (cand,) in others:
        moved = _q(conn, """SELECT b.lead_id, b.score, b.stage s0, c.stage s1, b.team t0, c.team t1,
                                   b.priority p0, c.priority p1 FROM lead_lifecycle b JOIN lead_lifecycle c
                            ON c.lead_id=b.lead_id AND c.as_of_date=b.as_of_date
                            WHERE b.as_of_date=? AND b.rule_version=? AND c.rule_version=?
                              AND (b.stage<>c.stage OR b.team<>c.team OR b.priority<>c.priority)
                            ORDER BY b.score DESC""", as_of, ver, cand)
        cdesc, cjson = conn.execute("SELECT description, rules_json FROM rule_versions WHERE rule_version=?",
                                    (cand,)).fetchone()
        changed = {k: (v, json.loads(cjson)["params"].get(k)) for k, v in rules["params"].items()
                   if json.loads(cjson)["params"].get(k) != v}
        note = ""
        if "sql_threshold" in changed:
            lo, hi = sorted(changed["sql_threshold"])
            band = [r for r in cur if lo <= r["score"] < hi]
            note = (f"<p>{len(band)} lead(s) score between {lo} and {hi - 1}, the band the change affects. "
                    + ("Every one of them is held in place by a stronger signal "
                       f"({', '.join(sorted(Counter(r['stage'] for r in band)))} via rep qualification, "
                       "an open opportunity or a recent demo request), so the new threshold is <b>not binding on "
                       "today's data</b>: safe to ship, and a hint that the status path, not the score, "
                       "decides most SQLs.</p>" if band and not moved else "</p>"))
        whatif_html = (f"<p><b>{E(ver)} → {E(cand)}</b>: {E(cdesc or '')}</p>"
                       f"<p class='big2'>{len(moved)} of {len(cur)} leads would change owner, stage or priority.</p>"
                       + note + table(["lead", "score", "stage now", "stage under " + cand, "team now", "team under " + cand,
                                "priority"], [[m["lead_id"], m["score"], m["s0"], m["s1"], m["t0"], m["t1"],
                                               f"{m['p0']} → {m['p1']}"] for m in moved])
                       + "<p class='muted small'>Nothing is overwritten: each rulebook writes its own partition "
                         "(as_of_date, rule_version). History published under v1 stays exactly as it was.</p>")

    # --- rulebook
    rule_rows = []
    for i, r in enumerate(rules["rules"], 1):
        team = "Enterprise / Inside Sales by segment" if isinstance(r["team"], dict) else r["team"]
        prio = "; ".join((f"{p['value']} if {cond_text(p['when'])}" if "when" in p else f"else {p['value']}")
                         for p in r["priority"])
        rule_rows.append([i, r["id"], pill(r["stage"], GROUP_VAR[group_of[r["stage"]]]), team,
                          Markup(f"<code>{E(cond_text(r.get('when')))}</code>"), prio,
                          "yes" if r.get("cc_when_shadowed") else ""])
    audit_rows = [[Markup(f"<span class='{'ok' if a['status'] == 'PASS' else 'bad'}'>"
                          f"{'✔' if a['status'] == 'PASS' else '⚠'} {a['status']}</span>"),
                   a["check"], a["detail"]] for a in audits]

    body = f"""
<header>
  <div><div class='eyebrow'>CRM Lifecycle ETL</div><h1>Control Tower</h1>
  <div class='muted'>As of <b>{as_of}</b> · rulebook <b>{E(ver)}</b> <code>{sha[:12]}</code> · run #{run['run_id']}
  · {'<span class=ok>all quality gates passed</span>' if not warns else f'<span class=bad>{len(warns)} warning(s)</span>'}</div></div>
</header>
<section class='kpis'>{kpi_html}</section>

<section><h2>1 · Every record accounted for</h2>
<p class='muted'>Conservation check: raw = clean + quarantined + merged, per file. A leak fails the run before anything is published.</p>
{table(['source', 'raw', 'clean', 'quarantined', 'merged', 'check'], flow_rows)}
<div class='grid2'>
<div><h3>Why records were quarantined</h3>{table(['reason', 'rows', 'files', 'example'], [[r['reason_code'], r['n'], r['f'], r['ex']] for r in rejects])}</div>
<div><h3>Duplicates folded into a golden record</h3>{table(['golden lead', 'merged', 'match key', 'filled from duplicate'], [[m['master_lead_id'], m['merged_lead_id'], m['match_key'], m['fields_taken_from_merged'] or '—'] for m in merges])}</div>
</div>
<details><summary>Fixes and warnings applied to records that were kept ({sum(r['n'] for r in issues)})</summary>
{table(['issue', 'type', 'count', 'example before', 'example after'], [[r['issue_code'], r['severity'], r['n'], r['o'], r['c']] for r in issues])}</details>
</section>

<section><h2>2 · Where every lead sits</h2>
<div class='grid2'><div>{stage_bars}
<div class='legend'><span class='lg'><i style='background:var(--s1)'></i>Pipeline</span><span class='lg'><i style='background:var(--s2)'></i>Customer</span><span class='lg'><i style='background:var(--s3)'></i>Closed / parked</span></div></div>
<div><p class='muted'>Stages are listed in <b>precedence order</b>: the rulebook checks them top-down and the first match owns the lead.
A customer with an escalated ticket is Service's, even if the contract is also up for renewal; Renewals is cc'd instead.</p>
{table(['stage', 'leads'], [[s, by_stage.get(s, 0)] for s in stage_order])}</div></div>
</section>

<section><h2>3 · Team work queues</h2>
<div class='legend'>{legend}</div>
<div class='teams'>{''.join(team_cards)}</div>
<h3>Precedence collisions: one owner, others kept informed</h3>
{table(['lead', 'company', 'stage', 'owner', 'cc', 'reason'], conflicts) if conflicts else '<p class=muted>None.</p>'}
</section>

<section><h2>4 · Time machine: how leads moved</h2>
<p class='muted'>Daily snapshots of the same rulebook (backfill). Faint bands kept their stage; strong bands moved.
Reconstructed history is approximate; see docs/decisions.md.</p>
{sankey_html}
<div class='grid2'><div><h3>Stage groups per day</h3>{line_chart(dates, series)}</div>
<div><h3>Most frequent stage changes (last 30 days)</h3>{table(['from', 'to', 'moves'], [[t['from_stage'], t['to_stage'], t['n']] for t in transitions])}</div></div>
</section>

<section><h2>5 · What-if: changing a rule without rewriting history</h2>{whatif_html}</section>

<section><h2>6 · The rulebook ({E(ver)}), in plain words</h2>
<p class='muted'>Loaded from <code>config/rules_{E(ver)}.json</code>. Thresholds: {', '.join(f'{k}={v}' for k, v in rules['params'].items())}.</p>
{table(['#', 'id', 'stage', 'team', 'enters when', 'priority', 'cc if shadowed'], rule_rows, 'rules')}
</section>

<section><h2>7 · Quality gates for this run</h2>{table(['status', 'check', 'detail'], audit_rows)}</section>
<footer class='muted small'>Generated from warehouse/crm.db by <code>python pipeline.py report</code>. Synthetic data, internal use only.</footer>
"""
    page = f"""<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width, initial-scale=1'>
<title>CRM Lifecycle Control Tower · {as_of}</title><style>{CSS}</style></head>
<body><main class='viz-root'>{body}</main></body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(path)
    return path


CSS = """
.viz-root{color-scheme:light;--bg:#f7f7f5;--surface-1:#fff;--text:#191919;--text2:#666;--muted:#8a8a8a;--grid:#e6e6e6;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--p1:#0f4a96;--p2:#2370cd;--p3:#519ced;--p4:#84b9f3;--good:#0aac23;--crit:#dc3c3d}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--bg:#111;--surface-1:#191919;--text:#efefef;--text2:#9c9c9c;--muted:#8a8a8a;
--grid:#2e2e2e;--s1:#338ced;--s2:#e76624;--s3:#00a888;--p1:#84b9f3;--p2:#519ced;--p3:#2370cd;--p4:#1757ac}}
*{box-sizing:border-box}body{margin:0;background:#f7f7f5}@media (prefers-color-scheme:dark){body{background:#111}}
.viz-root{font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--text);background:var(--bg);max-width:1180px;margin:0 auto;padding:28px 24px 60px}
h1{font-size:30px;margin:2px 0 6px;letter-spacing:-.02em}h2{font-size:19px;margin:0 0 6px}h3{font-size:14px;margin:16px 0 6px}
.eyebrow{text-transform:uppercase;letter-spacing:.12em;font-size:11px;color:var(--text2)}
section{background:var(--surface-1);border-radius:14px;padding:20px 22px;margin:16px 0;box-shadow:0 1px 2px rgba(0,0,0,.06)}
.muted{color:var(--text2)}.small{font-size:12px}code{font-size:12px;background:var(--grid);padding:1px 5px;border-radius:4px}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:12px;background:none;box-shadow:none;padding:0}
.kpi{background:var(--surface-1);border-radius:12px;padding:14px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
.big{font-size:26px;font-weight:650;letter-spacing:-.02em}.big2{font-size:22px;font-weight:650}.k{font-weight:600}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:22px}
.teams{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:10px}
.card{border:1px solid var(--grid);border-radius:12px;padding:12px 14px}.th{display:flex;justify-content:space-between;align-items:baseline}
.card h3{margin:0 0 8px}.card ol{padding-left:0;list-style:none;margin:10px 0 0}.card li{margin:0 0 8px}
.chart{width:100%;height:auto;display:block;overflow:visible}.lbl{font-size:12px;fill:var(--text)}.val{font-size:12px;fill:var(--text2)}
.axis{font-size:11px;fill:var(--text2)}.grid{stroke:var(--grid);stroke-width:1}.xhair{stroke:var(--text2);stroke-width:1;opacity:0}
.col:hover .xhair{opacity:.5}.mark:hover rect,.mark:hover path{filter:brightness(1.1)}.band:hover path{fill-opacity:.8}
.tbl{overflow:auto;max-height:420px;margin-top:6px}table{border-collapse:collapse;width:100%;font-size:12.5px}
th{text-align:left;color:var(--text2);font-weight:600;border-bottom:1px solid var(--grid);padding:6px 8px;position:sticky;top:0;background:var(--surface-1)}
td{border-bottom:1px solid var(--grid);padding:6px 8px;vertical-align:top}.rules td:nth-child(5){max-width:360px}
.pill{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:99px;border:1.5px solid var(--c);color:var(--text)}
.legend{display:flex;gap:14px;flex-wrap:wrap;margin:8px 0}.lg{font-size:12px;color:var(--text2);display:inline-flex;align-items:center;gap:6px}
.lg i{width:12px;height:12px;border-radius:3px;display:inline-block}
.ok{color:var(--good);font-weight:600}.bad{color:var(--crit);font-weight:600}
details{margin-top:12px}summary{cursor:pointer;color:var(--text2)}footer{text-align:center;margin-top:24px}
@media (max-width:900px){.kpis{grid-template-columns:repeat(2,1fr)}.grid2,.teams{grid-template-columns:1fr}}
"""
