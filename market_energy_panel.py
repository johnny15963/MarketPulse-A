"""Shared HTML and SVG for the market energy panel in the daily report and desktop app."""
from __future__ import annotations

from html import escape
import math
from typing import Any


TENCENT_METHOD = "腾讯沪深两市真实分钟累计成交额（元）"
CHECKPOINTS = ("10:30", "11:30", "14:00", "15:00")

ENERGY_PANEL_CSS = """
    .energy-panel { color:#e9eef8; background:#080b11; border-color:#202631; }
    .energy-header { display:flex; align-items:center; justify-content:space-between; gap:22px; padding:19px 22px; border-bottom:1px solid #242a35; }
    .energy-header h2 { padding:0; border:0; color:#fff; } .energy-header p { margin:2px 0 0; color:#8d99aa; font-size:12px; }
    .energy-totals { display:flex; gap:34px; } .energy-totals div { display:grid; } .energy-totals span { color:#8d99aa; font-size:12px; } .energy-totals strong { color:#fff; font-size:17px; }
    .energy-up { color:#ff6b57 !important; } .energy-down { color:#4bd69a !important; }
    .energy-chart-wrap { padding:10px 14px 0; overflow-x:auto; } .energy-chart { display:block; width:100%; min-width:680px; height:auto; }
    .energy-grid { stroke:#2a303a; stroke-width:1; } .energy-frame { stroke:#4a515d; stroke-width:1; } .energy-axis,.energy-caption,.energy-legend { fill:#aeb8c7; font:12px -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; } .energy-caption { fill:#d6deea; }
    .energy-session-divider { stroke:#aeb8c7; stroke-width:1.2; stroke-dasharray:6 5; opacity:.8; pointer-events:none; }
    .energy-line { fill:none; stroke-width:2; vector-effect:non-scaling-stroke; } .current-line { stroke:#4d9cff; } .previous-line { stroke:#f6c744; } .energy-bar-up { fill:#ff654f; } .energy-bar-down { fill:#23df78; } .energy-diff-zero { stroke:#7a8494; stroke-width:1; stroke-dasharray:3 3; opacity:.8; }
    .average-price-line { stroke:#35d0ba; stroke-width:1.8; } .all-a-line { stroke:#e879f9; stroke-width:1.8; } .strength-axis { fill:#aeb8c7; font:11px -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; } .strength-frame { stroke:#697386; stroke-width:1; } .strength-zero { stroke:#7a8494; stroke-width:1; stroke-dasharray:4 4; opacity:.65; }
    .energy-note { padding:0 22px 14px; color:#8d99aa; font-size:12px; }
    .energy-panel table { color:#dce4ef; } .energy-panel th { color:#8d99aa; background:#11151c; } .energy-panel th,.energy-panel td { border-color:#252b35; } .energy-panel tbody tr:hover { background:#11151c; }
"""


def _fmt_market_amount(value: Any) -> str:
    try:
        yi = float(value) / 1e8
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(yi):
        return "—"
    if abs(yi) >= 10000:
        return f"{yi / 10000:.2f} 万亿元"
    return f"{yi:,.0f} 亿元"


def _fmt_pct(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    return f"{number:+.2f}%"


def _html_table(headers: list[str], rows: list[list[Any]], empty_text: str = "暂无数据") -> str:
    if not rows:
        return f'<div class="empty">{escape(empty_text)}</div>'
    head = "".join(f"<th>{escape(str(item))}</th>" for item in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _volume_chart_svg(energy: dict[str, Any], *, keep_index_legends: bool = False) -> str:
    points = energy.get("points") or []
    strength = energy.get("strength") or {}
    strength_points = strength.get("points") or []
    amounts = [float(point[key]) for point in points for key in ("current", "previous") if point.get(key) is not None]
    if not amounts and not strength_points:
        return '<div class="empty">暂无分钟量能数据</div>'

    overlays = energy.get("index_overlays")
    average_metadata = strength.get("average_price") or {}
    average_legend = "平均股价"
    if average_metadata or overlays is None:
        average_legend += f" {average_metadata.get('symbol', '830000')}"
    if average_metadata.get("is_fallback"):
        average_legend += "（备用）"
    index_legends = {
        "average_price": ("average-price-line", average_legend),
        "ths_all_a": ("all-a-line", "同花顺全A 883421"),
    }
    index_lines = index_legends
    index_description = "，以及平均股价和同花顺全A指数的分钟涨跌幅"
    if overlays is not None:
        index_lines = {key: line for key, line in index_lines.items() if key in overlays}
        index_description = ""
        if index_lines:
            index_names = "和".join(label for _, label in index_lines.values())
            index_description = f"，以及{index_names}的分钟涨跌幅"

    width, height = 1000, 540
    left, right = 68.0, 930.0
    top, top_bottom = 48.0, 292.0
    bar_top, bar_bottom = 350.0, 455.0
    plot_width = right - left
    top_height = top_bottom - top
    bar_height = bar_bottom - bar_top
    max_total = max(max(amounts, default=0.0) * 1.06, 1.0)
    cumulative_diffs = [
        float(point["current"]) - float(point["previous"])
        if energy.get("can_compare", True) and point.get("current") is not None and point.get("previous") is not None
        else None
        for point in points
    ]
    comparable = [value for value in cumulative_diffs if value is not None]
    diff_min = min(0.0, min(comparable, default=0.0))
    diff_max = max(0.0, max(comparable, default=0.0))
    diff_padding = max(diff_max - diff_min, 1.0) * 0.05
    diff_min -= diff_padding
    diff_max += diff_padding
    strength_values = [
        float(value)
        for point in strength_points
        for index in index_lines
        for value in [point.get(index + "_pct")]
        if value is not None and math.isfinite(float(value))
    ]
    strength_min = min([0.0, *strength_values]) if strength_values else -1.0
    strength_max = max([0.0, *strength_values]) if strength_values else 1.0
    strength_span = max(strength_max - strength_min, 0.2)
    strength_min -= strength_span * 0.10
    strength_max += strength_span * 0.10

    def x_at(index: int) -> float:
        return x_at_clock(str(points[index]["time"]))

    def y_at(value: float) -> float:
        return top_bottom - value / max_total * top_height

    def x_at_clock(clock: str) -> float:
        hour, minute = (int(part) for part in clock.split(":"))
        absolute = hour * 60 + minute
        slot = absolute - 570 if absolute <= 690 else 120 + absolute - 780
        return left + max(0, min(240, slot)) / 240 * plot_width

    def strength_y_at(value: float) -> float:
        return top_bottom - (value - strength_min) / (strength_max - strength_min) * top_height

    def bar_y_at(value: float) -> float:
        return bar_bottom - (value - diff_min) / (diff_max - diff_min) * bar_height

    bar_zero = bar_y_at(0.0)

    def path_for(key: str) -> str:
        return line_path(points, key, y_at)

    def line_path(rows, key, scale):
        commands: list[str] = []
        drawing = False
        for point in rows:
            value = point.get(key)
            if value is None or not math.isfinite(float(value)):
                drawing = False
                continue
            commands.append(
                ("L" if drawing else "M")
                + f"{x_at_clock(str(point['time'])):.1f},{scale(float(value)):.1f}"
            )
            drawing = True
        return " ".join(commands)

    grid: list[str] = []
    for step in range(5):
        value = max_total * step / 4
        y = y_at(value)
        grid.append(f'<line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" class="energy-grid"/>')
        grid.append(f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" class="energy-axis">{escape(_fmt_market_amount(value).replace("元", ""))}</text>')

    strength_axis: list[str] = []
    if strength_values:
        for step in range(5):
            value = strength_min + (strength_max - strength_min) * step / 4
            y = strength_y_at(value)
            strength_axis.append(
                f'<text x="{right + 9}" y="{y + 4:.1f}" text-anchor="start" class="strength-axis">{value:+.1f}%</text>'
            )
        zero_y = strength_y_at(0.0)
        strength_axis.append(
            f'<line x1="{left}" y1="{zero_y:.1f}" x2="{right}" y2="{zero_y:.1f}" class="strength-zero"/>'
        )

    bar_grid: list[str] = []
    ticks = [diff_min + (diff_max - diff_min) * step / 4 for step in range(5)]
    ticks = [value for value in ticks if abs(bar_y_at(value) - bar_zero) > 12]
    for value in sorted([*ticks, 0.0]):
        y = bar_y_at(value)
        grid_class = "energy-diff-zero" if value == 0 else "energy-grid"
        bar_grid.append(f'<line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" class="{grid_class}"/>')
        bar_grid.append(
            f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" class="energy-axis">'
            f'{escape(_fmt_market_amount(value).replace("元", ""))}</text>'
        )

    bars: list[str] = []
    bar_width = max(1.2, plot_width / max(1, len(points)) * 0.62)
    for index, (point, difference) in enumerate(zip(points, cumulative_diffs)):
        if difference is None:
            continue
        current_amount = float(point["current"])
        previous_amount = float(point["previous"])
        value_y = bar_y_at(difference)
        y = min(value_y, bar_zero)
        height_value = abs(value_y - bar_zero)
        bar_class = "energy-bar-up" if difference > 0 else "energy-bar-down"
        bars.append(
            f'<rect x="{x_at(index) - bar_width / 2:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
            f'height="{height_value:.1f}" class="{bar_class}"><title>'
            f'{escape(str(point.get("time")))} 今日累计 {_fmt_market_amount(current_amount)}，'
            f'上一交易日同期累计 {_fmt_market_amount(previous_amount)}，差额 {_fmt_market_amount(difference)}'
            f'</title></rect>'
        )

    x_labels: list[str] = []
    for label in ["09:30", "10:30", "11:30", "14:00", "15:00"]:
        x_labels.append(f'<text x="{x_at_clock(label):.1f}" y="{top_bottom + 26}" text-anchor="middle" class="energy-axis">{label}</text>')
    session_divider_x = x_at_clock("11:30")

    estimate_label = " · 盘中节点为估算值" if energy.get("is_estimate") else ""
    index_paths = "\n    ".join(
        f'<path d="{line_path(strength_points, index + "_pct", strength_y_at)}" class="energy-line {line_class}"/>'
        for index, (line_class, _) in index_lines.items()
    )
    legend_lines = index_legends if keep_index_legends else index_lines
    legend_items = []
    for position, (line_class, label) in enumerate(legend_lines.values()):
        x = position * 250
        legend_items.append(
            f'<line x1="{x}" y1="26" x2="{x+28}" y2="26" class="energy-line {line_class}"/>'
            f'<text x="{x+36}" y="30" class="energy-legend">{escape(label)}</text>'
        )
    index_legend_html = "\n      ".join(legend_items)
    index_frame = f'<line x1="{right}" y1="{top}" x2="{right}" y2="{top_bottom}" class="strength-frame"/>' if index_lines else ""
    return f"""
<div class="energy-chart-wrap">
  <svg class="energy-chart" viewBox="0 0 {width} {height}" role="img" aria-labelledby="energy-title energy-desc">
    <title id="energy-title">沪深两市市场量能图</title>
    <desc id="energy-desc">今日与上一交易日累计成交额、同一时刻累计成交额差值{escape(index_description)}。11:30竖向虚线区分上午和下午交易时段。</desc>
    <text x="{left}" y="24" class="energy-caption">累计成交额（{escape(energy.get('method', ''))}{escape(estimate_label)}）</text>
    {''.join(grid)}
    <line x1="{left}" y1="{top}" x2="{left}" y2="{top_bottom}" class="energy-frame"/>
    <line x1="{left}" y1="{top_bottom}" x2="{right}" y2="{top_bottom}" class="energy-frame"/>
    <path d="{path_for('previous')}" class="energy-line previous-line"/>
    <path d="{path_for('current')}" class="energy-line current-line"/>
    {''.join(strength_axis)}
    {index_frame}
    {index_paths}
    <line x1="{session_divider_x:.1f}" y1="{top}" x2="{session_divider_x:.1f}" y2="{top_bottom}" class="energy-session-divider" data-time="11:30"/>
    {''.join(x_labels)}
    <text x="{left}" y="{bar_top - 14}" class="energy-caption">同期累计成交额差值（今日累计－上一交易日同时刻累计）</text>
    {''.join(bar_grid)}
    <line x1="{left}" y1="{bar_bottom}" x2="{right}" y2="{bar_bottom}" class="energy-frame"/>
    {''.join(bars)}
    <line x1="{session_divider_x:.1f}" y1="{bar_top}" x2="{session_divider_x:.1f}" y2="{bar_bottom}" class="energy-session-divider" data-time="11:30"/>
    <g transform="translate({left},{height - 48})">
      <line x1="0" y1="0" x2="28" y2="0" class="energy-line current-line"/><text x="36" y="4" class="energy-legend">今日累计成交</text>
      <line x1="168" y1="0" x2="196" y2="0" class="energy-line previous-line"/><text x="204" y="4" class="energy-legend">上一日累计</text>
      <rect x="330" y="-7" width="10" height="10" class="energy-bar-up"/><text x="348" y="4" class="energy-legend">较昨日同期累计放量</text>
      <rect x="500" y="-7" width="10" height="10" class="energy-bar-down"/><text x="518" y="4" class="energy-legend">较昨日同期累计缩量</text>
      {index_legend_html}
    </g>
  </svg>
</div>
"""


def _energy_note(energy: dict[str, Any]) -> str:
    estimate_note = "盘中节点为量比分布估算；收盘总额为交易所官方值" if energy.get("is_estimate") else "分钟成交额原始数据"
    strength = energy.get("strength") or {}
    strength_parts = []
    if strength.get("average_price"):
        average_metadata = strength["average_price"]
        if average_metadata.get("symbol") == "880003":
            strength_parts.append("平均股价 880003（通达信备用）")
        elif average_metadata.get("is_fallback"):
            strength_parts.append("平均股价 800005（东方财富备用，替代同花顺 830000）")
        else:
            strength_parts.append("平均股价 830000（同花顺）")
    if strength.get("ths_all_a"):
        strength_parts.append("同花顺全A 883421（同花顺）")
    strength_note = "；分钟力度以前收盘为 0%：" + "、".join(strength_parts) if strength_parts else ""
    return f'<div class="energy-note">数据口径：{escape(str(energy["method"]))} · {escape(estimate_note)}{escape(strength_note)}；下方柱状图为今日累计减去上一交易日同时刻累计成交额，红色向上为放量、绿色向下为缩量，柱高代表累计差额绝对值。</div>'


def render_energy_panel(
    energy: dict[str, Any], *, include_checkpoints: bool = True, include_note: bool = True,
    keep_index_legends: bool = False,
) -> str:
    checkpoint_table = ""
    if include_checkpoints:
        checkpoint_rows = [
            [
                item["time"],
                _fmt_market_amount(item["current"]),
                _fmt_market_amount(item["previous"]),
                _fmt_pct(item["change_pct"]),
            ]
            for item in energy.get("checkpoints", [])
        ]
        checkpoint_table = _html_table(['截止时间', '今日累计', '上一交易日累计', '量能变化'], checkpoint_rows)
    change_class = "energy-up" if (energy.get("change") or 0) >= 0 else "energy-down"
    return f"""
  <section class="panel full energy-panel">
    <div class="energy-header">
      <div><h2>市场量能</h2><p>沪深两市 · {escape(energy['current_date'] or '—')} 对比 {escape(energy['previous_date'] or '—')}</p></div>
      <div class="energy-totals">
        <div><span>今日成交</span><strong>{_fmt_market_amount(energy['current_total'])}</strong></div>
        <div><span>较前一日</span><strong class="{change_class}">{_fmt_market_amount(energy['change'])}　{_fmt_pct(energy['change_pct'])}</strong></div>
      </div>
    </div>
    {_volume_chart_svg(energy, keep_index_legends=keep_index_legends)}
    {_energy_note(energy) if include_note else ''}
    {checkpoint_table}
  </section>"""


def render_energy_document(panel_html: str) -> str:
    """Render the report panel by itself for the Windows view."""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>市场量能</title><style>
:root {{ --panel:#fff; --muted:#718096; --line:#e7ecf3; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:#091322; color:#122036; font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }}
.panel {{ overflow:hidden; background:var(--panel); border:1px solid var(--line); border-radius:16px; box-shadow:0 4px 18px rgba(20,40,75,.035); }}
.panel h2 {{ margin:0; padding:19px 22px; border-bottom:1px solid var(--line); font-size:17px; }}
{ENERGY_PANEL_CSS}
.table-wrap {{ overflow-x:auto; }} table {{ width:100%; border-collapse:collapse; white-space:nowrap; }}
th,td {{ padding:13px 20px; border-bottom:1px solid var(--line); text-align:right; }} th {{ color:var(--muted); background:#fafbfd; font-size:12px; font-weight:650; }} th:first-child,td:first-child,th:nth-child(2),td:nth-child(2) {{ text-align:left; }} tbody tr:hover {{ background:#f8faff; }} tbody tr:last-child td {{ border-bottom:0; }}
.empty {{ padding:34px 22px; color:var(--muted); text-align:center; }}
@media (max-width:620px) {{ th,td {{ padding:11px 14px; }} .energy-header {{ align-items:flex-start; flex-direction:column; }} .energy-totals {{ gap:18px; flex-wrap:wrap; }} }}
</style></head><body><div id="energy">{panel_html}</div></body></html>"""
