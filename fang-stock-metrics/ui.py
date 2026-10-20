"""Shared presentation: one stylesheet and one page header for every screen.

Templates are rendered with render_template_string, which has no loader and therefore
no {% extends %}. Pages are composed by concatenating HEAD with a body instead.
"""

from __future__ import annotations

STYLE = """
  :root { color-scheme: light dark; --up: #16a34a; --down: #dc2626; --accent: #6b8afd; }
  body { font-family: system-ui, sans-serif; max-width: 68rem; margin: 2.5rem auto;
         padding: 0 1rem; }
  nav { display: flex; gap: 1.2rem; margin-bottom: 1.5rem; font-size: 0.9rem; }
  nav a { color: var(--accent); text-decoration: none; }
  nav a:hover { text-decoration: underline; }
  h1 { font-size: 1.4rem; margin-bottom: 0.25rem; }
  p.sub { color: #888; margin-top: 0; font-size: 0.9rem; }
  .msg { padding: 0.6rem 0.8rem; border-left: 3px solid var(--accent);
         background: color-mix(in srgb, var(--accent) 12%, transparent);
         border-radius: 3px; margin-bottom: 1.5rem; font-size: 0.9rem; }
  .totals { display: flex; gap: 2.2rem; margin: 1.5rem 0 2rem; flex-wrap: wrap; }
  .totals div span { display: block; font-size: 0.7rem; text-transform: uppercase;
                     letter-spacing: 0.06em; color: #888; margin-bottom: 0.2rem; }
  .totals div strong { font-size: 1.4rem; font-weight: 600;
                       font-variant-numeric: tabular-nums; }
  table { border-collapse: collapse; width: 100%; margin-bottom: 1.5rem; }
  th, td { text-align: right; padding: 0.45rem 0.4rem; border-bottom: 1px solid #8884;
           font-variant-numeric: tabular-nums; }
  th:first-child, td:first-child { text-align: left; }
  th { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.05em; color: #888;
       font-weight: 600; }
  td.sym { font-weight: 600; }
  .up { color: var(--up); }
  .down { color: var(--down); }
  .muted { color: #888; }
  button { font: inherit; cursor: pointer; border-radius: 4px; border: 1px solid #8886;
           background: transparent; color: inherit; padding: 0.25rem 0.6rem; }
  button.buy { border-color: var(--up); color: var(--up); }
  button.sell { border-color: var(--down); color: var(--down); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff;
                   padding: 0.4rem 1rem; }
  button.danger { border-color: var(--down); color: var(--down); padding: 0.4rem 1rem; }
  input { font: inherit; padding: 0.3rem 0.4rem; border-radius: 4px; border: 1px solid #8886;
          background: transparent; color: inherit; width: 5.5rem; text-align: right; }
  input.sym { width: 7rem; text-align: left; }
  form.add { display: flex; gap: 0.5rem; align-items: flex-end; flex-wrap: wrap;
             padding-top: 0.5rem; }
  form.add label { font-size: 0.75rem; color: #888; display: flex; flex-direction: column;
                   gap: 0.2rem; }
  footer { margin-top: 2rem; font-size: 0.85rem; color: #888; }
  .scroll { overflow-x: auto; }
  svg.spark { display: block; margin-left: auto; overflow: visible; }
  svg.spark polyline { fill: none; stroke-width: 1.5; stroke-linejoin: round;
                       stroke-linecap: round; }
  svg.spark.up polyline { stroke: var(--up); }
  svg.spark.down polyline { stroke: var(--down); }
"""

HEAD = (
    """<!doctype html>
<title>{{ title }}</title>
<style>"""
    + STYLE
    + """</style>
<nav>
  <a href="{{ url_for('index') }}">Portfolio</a>
  <a href="{{ url_for('trading.history') }}">Trade history</a>
  <a href="{{ metrics_path }}">Metrics</a>
</nav>
{% if message %}<div class="msg">{{ message }}</div>{% endif %}
"""
)
