"""Timeline of the worst missed deadline: plain text (for terminals and PR comments) and SVG."""
from __future__ import annotations

from html import escape

from .units import fmt_ns

STATE_CHARS = {"READY": "░", "RUNNING": "█"}
PALETTE = ["#e4572e", "#6c5ce7", "#29a8ab", "#c2185b", "#8d6e63", "#5d6d7e"]
SELF_COLOR, IDLE_COLOR, OTHER_COLOR = "#2e9e5b", "#d9d9d9", "#9e9e9e"
STATE_COLORS = {"READY": "#f3a712", "RUNNING": SELF_COLOR}
BLOCKED_COLOR, SLEEP_COLOR = "#4a7bd0", "#eeeeee"


def _state_char(state: str) -> str:
    if state in STATE_CHARS:
        return STATE_CHARS[state]
    if state in ("NANOSLEEP", "UNKNOWN"):
        return " "
    return "▓"  # blocked: REPLY, SEND, MUTEX, SEM, ...


def _dominant(segs: list, a: float, b: float):
    best, best_len = None, 0.0
    for s, e, *rest in segs:
        ov = min(e, b) - max(s, a)
        if ov > best_len:
            best, best_len = rest, ov
    return best


def _letters(labels: list, task: str) -> dict:
    used, out = {".", " "}, {}
    for lab in labels:
        if lab == "idle":
            out[lab] = "."
            continue
        for ch in (lab[0].upper(), lab[0].lower(), *"XYZWQK123456789"):
            if ch not in used:
                out[lab] = ch
                used.add(ch)
                break
    return out


def ascii_timeline(tl: dict, task: str, width: int = 64) -> str:
    w0, w1 = tl["window_ns"]
    dt = (w1 - w0) / width
    col = lambda ns: min(width - 1, max(0, int((ns - w0) / dt)))
    labels = list(dict.fromkeys(seg[2] for seg in tl["cpu_segments"]))
    codes = _letters(labels, task)

    cpu_row, st_row = [], []
    for i in range(width):
        a, b = w0 + i * dt, w0 + (i + 1) * dt
        who = _dominant(tl["cpu_segments"], a, b)
        cpu_row.append(codes.get(who[0], "?") if who else " ")
        st = _dominant(tl["state_segments"], a, b)
        st_row.append(_state_char(st[0]) if st else " ")

    done = tl.get("done_ns", tl["response_ns"])
    marks = [" "] * width
    for pos, ch in ((0, "|"), (tl["period_ns"], "!"), (done, "^")):
        marks[col(pos)] = ch
    shown = set(cpu_row)
    name = task[:10]
    lines = [
        f"{'CPU ' + str(tl['cpu']):<11}{''.join(cpu_row)}",
        f"{name:<11}{''.join(st_row)}",
        f"{'':<11}{''.join(marks)}",
        f"{'':<11}| release   ! deadline (+{fmt_ns(tl['period_ns'])})   ^ done (+{fmt_ns(done)})",
        "",
        "CPU row:   " + "   ".join(f"{c} {lab}" for lab, c in codes.items() if c in shown),
        f"{name} row: ░ ready, waiting for the CPU   █ running   ▓ blocked   (blank) sleeping",
    ]
    return "\n".join(lines)


def svg_timeline(tl: dict, task: str, title: str = "") -> str:
    W, left, right = 960, 130, 30
    w0, w1 = tl["window_ns"]
    x = lambda ns: left + (ns - w0) / (w1 - w0) * (W - left - right)
    row_cpu, row_st, rh = 70, 130, 36
    colors, k = {}, 0
    for _, _, lab, kind in tl["cpu_segments"]:
        if lab in colors:
            continue
        if kind == "self":
            colors[lab] = SELF_COLOR
        elif kind == "idle":
            colors[lab] = IDLE_COLOR
        else:
            colors[lab] = PALETTE[k % len(PALETTE)]
            k += 1

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} 300" font-family="Inter,Segoe UI,Arial,sans-serif" font-size="13">',
           '<rect width="100%" height="100%" fill="#ffffff"/>',
           f'<text x="20" y="30" font-size="17" font-weight="600" fill="#222">{escape(title or "Who stole the deadline?")}</text>',
           f'<text x="20" y="{row_cpu + rh / 2 + 5}" fill="#333" font-weight="600">CPU {tl["cpu"]}: who ran</text>',
           f'<text x="20" y="{row_st + rh / 2 + 5}" fill="#333" font-weight="600">{escape(task)}</text>']
    for s, e, lab, kind in tl["cpu_segments"]:
        xa, xb = x(s), x(e)
        out.append(f'<rect x="{xa:.1f}" y="{row_cpu}" width="{max(xb - xa, 0.8):.1f}" height="{rh}" fill="{colors[lab]}">'
                   f'<title>{escape(lab)}: {fmt_ns(e - s)}</title></rect>')
        if xb - xa > 70 and kind != "idle":
            out.append(f'<text x="{(xa + xb) / 2:.1f}" y="{row_cpu + rh / 2 + 5}" text-anchor="middle" fill="#fff" '
                       f'font-weight="600">{escape(lab.split(" (")[0])}</text>')
    for s, e, st in tl["state_segments"]:
        color = STATE_COLORS.get(st, SLEEP_COLOR if st in ("NANOSLEEP", "UNKNOWN") else BLOCKED_COLOR)
        xa, xb = x(s), x(e)
        out.append(f'<rect x="{xa:.1f}" y="{row_st}" width="{max(xb - xa, 0.8):.1f}" height="{rh}" fill="{color}">'
                   f'<title>{st}: {fmt_ns(e - s)}</title></rect>')
        if st == "READY" and xb - xa > 120:
            out.append(f'<text x="{(xa + xb) / 2:.1f}" y="{row_st + rh / 2 + 5}" text-anchor="middle" fill="#3a2a00" '
                       f'font-weight="600">ready, but not running</text>')
    done = tl.get("done_ns", tl["response_ns"])
    for pos, lab, color, dash in ((0, "release", "#333", ""), (tl["period_ns"], f"deadline +{fmt_ns(tl['period_ns'])}", "#d32f2f", ' stroke-dasharray="6 4"'),
                                  (done, f"done +{fmt_ns(done)}", "#333", ' stroke-dasharray="2 3"')):
        xx = x(pos)
        out.append(f'<line x1="{xx:.1f}" y1="{row_cpu - 14}" x2="{xx:.1f}" y2="{row_st + rh + 8}" stroke="{color}" stroke-width="2"{dash}/>')
        out.append(f'<text x="{xx + 4:.1f}" y="{row_cpu - 18}" fill="{color}" font-size="12">{escape(lab)}</text>')
    span = (w1 - w0) or 1
    held = {}
    for s_, e_, lab, _ in tl["cpu_segments"]:
        held[lab] = held.get(lab, 0) + (e_ - s_)
    legend = [(lab, c) for lab, c in colors.items() if held.get(lab, 0) / span >= 0.01]
    lx, ly = 20, 220
    for lab, color in legend[:6]:
        out.append(f'<rect x="{lx}" y="{ly - 11}" width="14" height="14" fill="{color}"/>'
                   f'<text x="{lx + 20}" y="{ly}" fill="#333">{escape(lab)}</text>')
        lx += 30 + 7.2 * len(lab)
    ly += 28
    lx = 20
    for lab, color in (("ready, waiting for the CPU", STATE_COLORS["READY"]), ("running", SELF_COLOR),
                       ("blocked (reply / mutex / …)", BLOCKED_COLOR), ("sleeping", SLEEP_COLOR)):
        out.append(f'<rect x="{lx}" y="{ly - 11}" width="14" height="14" fill="{color}" stroke="#bbb"/>'
                   f'<text x="{lx + 20}" y="{ly}" fill="#333">{escape(lab)}</text>')
        lx += 30 + 7.2 * len(lab)
    out.append(f'<text x="{W - 20}" y="290" text-anchor="end" fill="#888" font-size="11">deadline-ci · QNX kernel trace · '
               f'job woke {fmt_ns(tl["lateness_ns"])} late</text>')
    out.append("</svg>")
    return "\n".join(out)
