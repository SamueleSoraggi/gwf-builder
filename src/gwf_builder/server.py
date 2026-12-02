"""Tiny local web servers: the target editor and the live workflow viewer."""

import html
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .graph import block_stats, build_graph, legend, load_targets, load_templates, to_dot
from .spec import read_spec, write_spec


class _Handler(BaseHTTPRequestHandler):
    def send(self, body, ctype="text/html; charset=utf-8", status=200):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj, status=200):
        self.send(json.dumps(obj), "application/json", status)

    def log_message(self, *args):  # keep the terminal quiet
        pass

    def trusted(self):
        # Blocks other websites in the browser: a custom header forces a CORS preflight we never
        # approve, and the Host check stops DNS-rebinding.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return self.headers.get("X-GWF-Builder") == "1" and host in ("127.0.0.1", "localhost")


def _serve(handler, port, open_browser):
    # Bind to localhost only: the editor writes files. Use `ssh -L` to reach a cluster.
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError:  # port busy: let the OS pick a free one
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Serving on {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def block_info(path):
    """Job counts, block-to-block dependencies and per-block stats (heat, measured usage)."""
    try:
        targets = load_targets(path)
        nodes, edges = build_graph(targets)
        stats = block_stats(targets)
        return {"counts": nodes, "edges": sorted(edges), "stats": stats, "legend": legend(stats), "error": None}
    except Exception as e:
        return {"counts": {}, "edges": [], "stats": {}, "legend": "", "error": str(e)}


def edit(path, port=8765, open_browser=True, backend=None):
    slurm = backend == "slurm"  # Slurm measures every job itself (sacct), so no wrapper is needed
    path = Path(path).resolve()
    read_spec(path)  # fail early if the file is not a gwf-builder workflow
    page = files("gwf_builder").joinpath("static/builder.html").read_text()

    def py_files():
        # shortcut: lists up to 500 files; add a manual path field if folders get bigger.
        found = sorted(str(p.relative_to(path.parent)) for p in path.parent.rglob("*.py")
                       if p != path and not any(part.startswith((".", "__")) for part in p.relative_to(path.parent).parts))
        return found[:500]

    class Handler(_Handler):
        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                self.send(page)
            elif not self.trusted():
                self.send("forbidden", "text/plain", 403)
            elif url.path == "/api/pyfiles":
                self.json(py_files())
            elif url.path == "/api/templates":
                # Only files from the listing are run: this endpoint executes Python code.
                wanted = [f for f in parse_qs(url.query).get("f", []) if f in py_files()]
                try:
                    self.json(load_templates(path.parent, wanted) if wanted else {})
                except Exception as e:
                    self.json({"error": str(e)}, 500)
            elif self.path == "/api/spec":
                info = block_info(path) if path.exists() else {"counts": {}, "edges": [], "stats": {}, "legend": "", "error": None}
                self.json({"file": str(path), "spec": read_spec(path), "slurm": slurm, **info})
            else:
                self.send("not found", "text/plain", 404)

        def do_POST(self):
            if self.path != "/api/spec" or not self.trusted():
                return self.send("not found", "text/plain", 404)
            try:
                spec = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if slurm:
                    spec["measure"] = False
                write_spec(path, spec)
            except Exception as e:
                return self.json({"error": f"not saved: {e}"}, 400)
            self.json(block_info(path))

    _serve(Handler, port, open_browser)


VIEW_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;margin:16px}} svg{{max-width:100%;height:auto}}
pre{{color:#b00020;white-space:pre-wrap}} small{{color:#666}}</style></head><body>
<small>{file} &middot; reloads automatically when the file changes</small>{body}
<script>
let seen = null;
setInterval(async () => {{
  try {{
    const m = await (await fetch('/mtime')).text();
    if (seen !== null && m !== seen) location.reload();
    seen = m;
  }} catch (e) {{}}
}}, 1000);
</script></body></html>"""


def view(path, port=8766, open_browser=True, collapse=True):
    path = Path(path).resolve()

    class Handler(_Handler):
        def do_GET(self):
            if self.path == "/mtime":
                return self.send(str(path.stat().st_mtime_ns if path.exists() else 0), "text/plain")
            try:
                body = to_dot(load_targets(path), collapse).pipe(format="svg").decode()
            except Exception as e:
                body = f"<pre>{html.escape(str(e))}</pre>"
            self.send(VIEW_PAGE.format(title=html.escape(path.name), file=html.escape(str(path)), body=body))

    _serve(Handler, port, open_browser)


def pdf(path, output=None, collapse=True):
    path = Path(path)
    output = Path(output or path.with_suffix(".pdf"))
    dot = to_dot(load_targets(path), collapse, title=path.name)
    dot.render(outfile=output, format="pdf", cleanup=True)
    return output
