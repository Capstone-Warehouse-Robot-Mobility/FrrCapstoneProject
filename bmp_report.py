"""Self-contained BMP convergence report rendered as HTML.

BMP advertises a robot's RT-2 route when a leaf's Loc-RIB installs it. This
module replays a run's ``observations.jsonl`` through the same ``Assessment``
used to write ``results.json`` and turns the outcome rows into SVG charts, so
the browser view matches the verdict the backend already produced.

The page uses inline SVG only (no CDN, no JavaScript), consistent with the
cached-artifact experiments UI.
"""
import json
from pathlib import Path

from experiment_results import Assessment


def _percentile(values, fraction=.95):
    values = sorted(values)
    if not values:
        return None
    index = max(0, min(len(values) - 1, round(len(values) * fraction) - 1))
    return values[index]


def _svg_line(x1, y1, x2, y2, color='#39d0ff', width=2, dash=None):
    dash_attr = ' stroke-dasharray="{}"'.format(dash) if dash else ''
    return ('<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{c}" '
            'stroke-width="{w}"{d}/>').format(
                x1=x1, y1=y1, x2=x2, y2=y2, c=color, w=width, d=dash_attr)


def _svg_text(x, y, text, fill='#e6e6e6', size=12, anchor='start'):
    return ('<text x="{x}" y="{y}" fill="{fill}" font-size="{size}" '
            'text-anchor="{anchor}" font-family="monospace">{text}</text>').format(
                x=x, y=y, fill=fill, size=size, anchor=anchor, text=text)


def _cdf_svg(rows, deadline):
    width, height = 720, 360
    times = sorted(row['bmp_ms'] for row in rows)
    if not times:
        return ''
    x_max = max(times[-1], deadline) * 1.05

    def x(value):
        return 60 + (width - 80) * (value / x_max)

    def y(value):
        return height - 50 - (height - 80) * (value / 100)

    svg = ['<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}">'.format(w=width, h=height)]
    svg.append('<rect x="60" y="20" width="{w}" height="{h}" fill="#0f1b2a"/>'.format(
        w=width - 80, h=height - 80))
    svg.append(_svg_line(60, y(0), width - 20, y(0), '#2b3a4d', 1))
    svg.append(_svg_line(60, y(0), 60, y(100), '#2b3a4d', 1))
    for grid in (25, 50, 75, 100):
        svg.append(_svg_line(60, y(grid), width - 20, y(grid), '#162638', 1))
        svg.append(_svg_text(40, y(grid) + 4, str(grid), size=10, anchor='end'))
    for tick in range(0, int(x_max) + 1, 500):
        svg.append(_svg_text(x(tick), height - 30, str(tick), size=10, anchor='middle'))
    svg.append(_svg_line(x(deadline), y(0), x(deadline), y(100), '#ff657a', 2, '6,4'))
    svg.append(_svg_text(x(deadline), y(100) - 4, 'deadline 2s', '#ff657a', 11, 'end'))
    points = ' '.join('{:.1f},{:.1f}'.format(x(t), y((i + 1) / len(times) * 100))
                      for i, t in enumerate(times))
    svg.append('<polyline points="{p}" fill="none" stroke="#39d0ff" stroke-width="2"/>'.format(p=points))
    svg.append(_svg_text(60, 16, 'Cumulative % of BMP observations (receipt time)', '#cbd5e1', 13))
    svg.append('</svg>')
    return ''.join(svg)


def _scatter_svg(rows, deadline, max_move):
    width, height = 720, 360
    y_max = max(4000, deadline * 1.1)

    def x(value):
        return 60 + (width - 80) * (value / max(1, max_move))

    def y(value):
        return height - 50 - (height - 80) * (value / y_max)

    svg = ['<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}">'.format(w=width, h=height)]
    svg.append('<rect x="60" y="20" width="{w}" height="{h}" fill="#0f1b2a"/>'.format(
        w=width - 80, h=height - 80))
    for tick in range(0, int(y_max) + 1, 1000):
        svg.append(_svg_line(60, y(tick), width - 20, y(tick), '#162638', 1))
        svg.append(_svg_text(40, y(tick) + 4, str(tick), size=10, anchor='end'))
    for move in range(1, max_move + 1, 5):
        svg.append(_svg_text(x(move), height - 30, str(move), size=9, anchor='middle'))
    svg.append(_svg_line(60, y(deadline), width - 20, y(deadline), '#ff657a', 2, '6,4'))
    svg.append(_svg_text(width - 20, y(deadline) - 4, 'deadline 2s', '#ff657a', 11, 'end'))
    for row in rows:
        color = '#3ddc84' if row['outcome'] == 'within_deadline' else '#ff657a'
        svg.append('<circle cx="{:.1f}" cy="{:.1f}" r="2.2" fill="{c}"/>'.format(
            x(row['move_id']), y(row['bmp_ms']), c=color))
    svg.append(_svg_text(60, 16, 'BMP response vs move (green=within, red=late)', '#cbd5e1', 13))
    svg.append('</svg>')
    return ''.join(svg)


def _per_observer_svg(per_observer, observers):
    width, height = 640, 280
    max_total = max((sum(per_observer[o].values()) for o in observers), default=1) or 1
    band = (width - 120) / max(1, len(observers))
    svg = ['<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}">'.format(w=width, h=height)]
    svg.append('<rect x="40" y="20" width="{w}" height="{h}" fill="#0f1b2a"/>'.format(
        w=width - 80, h=height - 70))
    for index, observer in enumerate(observers):
        x0 = 60 + index * (band + 16)
        stats = per_observer[observer]
        total = sum(stats.values())
        within_h = (height - 70) * (stats['within'] / max_total)
        late_h = (height - 70) * (stats['late'] / max_total)
        base = 20 + (height - 70)
        svg.append('<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#3ddc84"/>'.format(
            x=x0, y=base - within_h - late_h, w=band, h=within_h))
        svg.append('<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#ff657a"/>'.format(
            x=x0, y=base - late_h, w=band, h=late_h))
        svg.append(_svg_text(x0 + band / 2, base - within_h - late_h - 6,
                             str(total), size=11, anchor='middle'))
        svg.append(_svg_text(x0 + band / 2, height - 40, observer, size=12, anchor='middle'))
    svg.append(_svg_text(40, 16, 'Outcomes per remote observer (green=within, red=late)',
                         '#cbd5e1', 13))
    svg.append('</svg>')
    return ''.join(svg)


def _delivery_lag_svg(lag_per):
    width, height = 640, 280
    observers = sorted(lag_per)
    if not observers:
        return ''
    values = {o: _percentile(lag_per[o]) or 0 for o in observers}
    max_value = max(values.values()) or 1
    band = (width - 120) / len(observers)
    svg = ['<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}">'.format(w=width, h=height)]
    svg.append('<rect x="40" y="20" width="{w}" height="{h}" fill="#0f1b2a"/>'.format(
        w=width - 80, h=height - 70))
    for index, observer in enumerate(observers):
        x0 = 60 + index * (band + 16)
        value = values[observer]
        bar_h = (height - 70) * (value / max_value)
        color = '#39d0ff' if value < 2000 else '#ff657a'
        svg.append('<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{c}"/>'.format(
            x=x0, y=20 + (height - 70) - bar_h, w=band, h=bar_h, c=color))
        svg.append(_svg_text(x0 + band / 2, 20 + (height - 70) - bar_h - 6,
                             str(int(value)), size=11, anchor='middle'))
        svg.append(_svg_text(x0 + band / 2, height - 40, observer, size=12, anchor='middle'))
    svg.append(_svg_text(40, 16, 'BMP delivery lag p95 per observer, post-sync (ms)',
                         '#cbd5e1', 13))
    svg.append('</svg>')
    return ''.join(svg)


def _stat(label, value, color='#e6e6e6'):
    return ('<div style="background:#0f1b2a;padding:12px 16px;border-radius:8px">'
            '<div style="color:#94a3b8;font-size:11px">{label}</div>'
            '<strong style="color:{color}">{value}</strong></div>').format(
                label=label, color=color, value=value)


def render_html(run_dir):
    """Render the BMP report for one completed run directory."""
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / 'run.json').read_text())
    started_utc = meta.get('started_utc')
    assessment = Assessment(meta)
    ready = {}
    lag_per = {}
    observations = run_dir / 'observations.jsonl'
    if not observations.is_file():
        raise FileNotFoundError('observations.jsonl not ready')
    with observations.open() as stream:
        for line in stream:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get('kind') == 'health' and record.get('source') == 'bmp' \
                    and record.get('status') == 'ready':
                ready.setdefault(record.get('observer'), record['elapsed'])
            assessment.ingest(record)
            if record.get('kind') == 'rt2' and record.get('source') == 'bmp' \
                    and record.get('operation') == 'advertise' \
                    and record.get('source_timestamp') is not None and started_utc is not None:
                observer = record.get('observer')
                if observer in ready and record['elapsed'] >= ready[observer]:
                    lag_per.setdefault(observer, []).append(
                        (record['elapsed'] - (record['source_timestamp'] - started_utc)) * 1000)
    summary = assessment.summary()
    rows = [row for row in assessment.rows() if row['bmp_ms'] is not None]
    deadline = meta.get('experiment', {}).get('deadline', 2) * 1000
    observers = meta.get('observers', [])
    per_observer = {o: {'within': 0, 'late': 0, 'not_observed': 0} for o in observers}
    for row in assessment.rows():
        if row['observer'] in per_observer:
            per_observer[row['observer']][row['outcome']] = \
                per_observer[row['observer']].get(row['outcome'], 0) + 1
    max_move = max((row['move_id'] for row in rows), default=1) or 1
    late_rows = sorted((row for row in rows if row['outcome'] == 'late'),
                       key=lambda row: -row['bmp_ms'])
    table = ('<table style="border-collapse:collapse;font-family:monospace;font-size:12px">'
             '<tr style="color:#94a3b8"><th style="padding:4px 10px">move</th><th>host</th>'
             '<th>observer</th><th>new_leaf</th><th>bmp_ms</th></tr>')
    for row in late_rows[:20]:
        move = assessment.moves.get((row['move_id'], row['host']), {})
        table += ('<tr><td style="padding:2px 10px">{move}</td><td>{host}</td>'
                  '<td>{observer}</td><td>{leaf}</td><td style="color:#ff657a">{ms}</td></tr>').format(
                      move=row['move_id'], host=row['host'], observer=row['observer'],
                      leaf=move.get('new_leaf', '—'), ms=int(row['bmp_ms']))
    table += '</table>'
    counts = summary.get('counts', {})
    settings = meta.get('experiment', {})
    p50 = summary.get('sampled_response_median_upper_ms')
    p95 = summary.get('sampled_response_p95_upper_ms')
    late_fraction = summary.get('late_fraction')
    stats = ''.join([
        _stat('scheduled moves', summary.get('scheduled_moves', 0)),
        _stat('generator misses', summary.get('generator_misses', 0)),
        _stat('within deadline', counts.get('within_deadline', 0), '#3ddc84'),
        _stat('late', counts.get('late', 0), '#ff657a'),
        _stat('unknown', summary.get('unknown', 0)),
        _stat('BMP p50 / p95', '{}/{} ms'.format(
            int(p50) if p50 is not None else '—', int(p95) if p95 is not None else '—')),
        _stat('late fraction', '{}%'.format(round((late_fraction or 0) * 100, 1))),
    ])
    return ('<!doctype html><html><head><meta charset="utf-8"><title>BMP report {run}</title></head>'
            '<body style="background:#0b1220;color:#e6e6e6;font-family:system-ui,Segoe UI,sans-serif;padding:24px">'
            '<h1 style="font-size:20px">BMP convergence report — run {run}</h1>'
            '<p style="color:#94a3b8">{robots} robots, {active} active, {leaves} leaves, '
            '{cycles} cycles, {interval}s interval</p>'
            '<div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:20px">{stats}</div>'
            '<h2 style="font-size:16px">Convergence distribution (CDF)</h2>{cdf}'
            '<h2 style="font-size:16px">BMP response per move</h2>{scatter}'
            '<h2 style="font-size:16px">Per remote observer</h2>{bars}'
            '<h2 style="font-size:16px">BMP delivery lag (post-sync pipeline health)</h2>{lag}'
            '<h2 style="font-size:16px">Worst late outcomes</h2>{table}'
            '<p style="color:#94a3b8;font-size:12px">Delivery lag excludes the initial BMP sync '
            'burst and is only computed after each observer reaches \'ready\'. A late tail to the '
            'right of the deadline marks control-plane convergence that missed the configured '
            'deadline; delivery lag separates collector backlog from true BGP delay.</p>'
            '</body></html>').format(
                run=meta['run_id'], robots=settings.get('robots'), active=settings.get('active'),
                leaves=settings.get('leaves'), cycles=settings.get('cycles'),
                interval=settings.get('interval'), stats=stats, cdf=_cdf_svg(rows, deadline),
                scatter=_scatter_svg(rows, deadline, max_move),
                bars=_per_observer_svg(per_observer, observers),
                lag=_delivery_lag_svg(lag_per), table=table)
