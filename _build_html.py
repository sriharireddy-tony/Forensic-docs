"""Bundle the phase .md docs into one navigable, formatted HTML file.

Run:  python _build_html.py
Opens: build-spec.html  (double-click to view in a browser)
"""
import re
from pathlib import Path
import markdown

HERE = Path(__file__).parent
ORDER = [
    ("README.md", "Overview"),
    ("00-conventions.md", "0 · Conventions"),
    ("phase-1-cases-and-ingestion.md", "1 · Cases & Ingestion"),
    ("phase-2-ocr-and-extraction.md", "2 · OCR & Extraction"),
    ("phase-3-document-forensics.md", "3 · Forensics"),
    ("phase-4-financial-and-crossdoc.md", "4 · Financial & Risk"),
    ("phase-5-human-review.md", "5 · Human Review"),
    ("phase-6-rag-pinecone.md", "6 · RAG & Pinecone"),
    ("phase-7-copilot-and-agent.md", "7 · Copilot & Agent"),
    ("phase-8-reporting-and-hardening.md", "8 · Reporting & Hardening"),
]

md = markdown.Markdown(extensions=["tables", "fenced_code", "toc", "sane_lists"])

nav, sections = [], []
for i, (fname, label) in enumerate(ORDER):
    path = HERE / fname
    if not path.exists():
        continue
    md.reset()
    html = md.convert(path.read_text(encoding="utf-8"))
    sid = f"doc{i}"
    nav.append(f'<a href="#{sid}">{label}</a>')
    sections.append(f'<section id="{sid}"><div class="filetag">{fname}</div>{html}</section>')

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Forensic DIP — Build Spec</title>
<style>
:root{--ground:#ECEFF3;--surface:#F8FAFB;--panel:#E4E9EF;--ink:#141B26;--muted:#5A6676;
--faint:#8793A2;--line:#CBD4DE;--accent:#0E6A6E;--accent-soft:rgba(14,106,110,.09);--seal:#B23A3A;
--mono:"Cascadia Code",ui-monospace,Consolas,Menlo,monospace;--sans:system-ui,"Segoe UI",Roboto,Arial,sans-serif;}
*{box-sizing:border-box}body{margin:0;background:var(--ground);color:var(--ink);font-family:var(--sans);line-height:1.6}
.shell{display:grid;grid-template-columns:270px 1fr;max-width:1340px;margin:0 auto}
.nav{position:sticky;top:0;align-self:start;height:100vh;overflow:auto;border-right:1px solid var(--line);padding:26px 18px}
.nav b{font-family:var(--mono);font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent)}
.nav a{display:block;color:var(--muted);text-decoration:none;font-size:13.5px;padding:7px 10px;border-radius:6px;margin-top:2px}
.nav a:hover{background:var(--accent-soft);color:var(--accent)}
.main{padding:10px clamp(20px,4vw,56px) 120px;min-width:0}
section{padding:40px 0;border-bottom:1px solid var(--line)}
.filetag{font-family:var(--mono);font-size:11px;color:var(--faint);background:var(--panel);display:inline-block;padding:3px 10px;border-radius:5px;margin-bottom:10px}
h1,h2,h3,h4{letter-spacing:-.01em;line-height:1.2}h1{font-size:30px;margin:.2em 0 .5em}h2{font-size:24px;border-bottom:2px solid var(--ink);padding-bottom:6px;margin-top:1.4em}
h3{font-size:19px;margin-top:1.5em}h4{font-family:var(--mono);font-size:12.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--accent)}
p,li{max-width:80ch}a{color:var(--accent)}
code{font-family:var(--mono);font-size:.86em;background:var(--accent-soft);color:#0a4e51;padding:1px 6px;border-radius:4px}
pre{background:#10212A;color:#cfe3e4;padding:16px 18px;border-radius:9px;overflow:auto;font-family:var(--mono);font-size:12.5px;line-height:1.5}
pre code{background:none;color:inherit;padding:0}
table{border-collapse:collapse;width:100%;font-size:13.5px;margin:16px 0;display:block;overflow-x:auto}
th{background:var(--panel);text-align:left;font-family:var(--mono);font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);padding:9px 12px;border-bottom:2px solid var(--line)}
td{padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
blockquote{border-left:4px solid var(--seal);background:var(--surface);margin:16px 0;padding:10px 16px;border-radius:0 8px 8px 0;color:var(--muted)}
hr{border:0;border-top:1px solid var(--line);margin:28px 0}
@media(max-width:820px){.shell{grid-template-columns:1fr}.nav{position:static;height:auto;border-right:0;border-bottom:1px solid var(--line)}}
</style></head><body><div class="shell">
<aside class="nav"><b>Forensic DIP · Build Spec</b>__NAV__</aside>
<main class="main">__BODY__</main></div></body></html>"""

out = PAGE.replace("__NAV__", "\n".join(nav)).replace("__BODY__", "\n".join(sections))
dest = HERE / "build-spec.html"
dest.write_text(out, encoding="utf-8")
print(f"Wrote {dest}  ({len(out)//1024} KB)")
