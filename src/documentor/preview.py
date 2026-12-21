"""Local preview: the documentation folder and the running service behind one loopback origin, so Try it out needs no CORS."""
from __future__ import annotations

import http.client
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import Config, ConfigError

HOP = {"connection", "keep-alive", "transfer-encoding", "content-length", "host", "upgrade", "te", "trailer", "proxy-authorization"}


def make(target: Path, cfg: Config, port: int | None = None) -> ThreadingHTTPServer:
    docs, up = (target / cfg.output).resolve(), urlsplit(cfg.s("PREVIEW_UPSTREAM", "http://127.0.0.1:8080"))
    host = cfg.s("PREVIEW_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("the preview only listens on loopback")
    if up.scheme != "http":
        raise ConfigError("DOC_PREVIEW_UPSTREAM must be an http:// address")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, code: int, body: bytes, kind: str):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def handle_any(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/documentor" or path.startswith("/documentor/"):
                return self.document(path.removeprefix("/documentor").strip("/"))
            n = int(self.headers.get("Content-Length") or 0)
            try:
                c = http.client.HTTPConnection(up.hostname, up.port or 80, timeout=30)
                c.request(self.command, self.path, self.rfile.read(n) if n else None, {k: v for k, v in self.headers.items() if k.lower() not in HOP})
                r = c.getresponse()
                body = r.read()
            except OSError as e:
                return self.send(502, f"The service at {up.geturl()} does not answer ({type(e).__name__}). Start it, or set DOC_PREVIEW_UPSTREAM.\n".encode(), "text/plain")
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def document(self, rel: str):
            if not rel:
                items = [p.relative_to(docs).as_posix() for p in sorted(docs.rglob("index.html"))] + [p.relative_to(docs).as_posix() for p in sorted(docs.rglob("*")) if p.suffix.lower() == ".md"]
                return self.send(200, ("<!doctype html><meta charset=utf-8><title>Documentation</title><body style='font:16px system-ui;margin:40px'><h1>Documentation</h1><ul>" + "".join(f'<li><a href="/documentor/{i}">{i}</a>' for i in items) + "</ul>").encode(), "text/html")
            f = (docs / rel).resolve()
            if f.is_dir():
                f = f / "index.html"
            if not f.is_relative_to(docs) or not f.is_file():
                return self.send(404, b"not found\n", "text/plain")
            data = f.read_bytes()
            if f.name == "openapi.json":  # Try it out goes through this origin; the file on disk stays as it is
                d = json.loads(data)
                d["servers"] = [{"url": urlsplit(s.get("url", "/")).path or "/"} for s in d.get("servers", [])] or [{"url": "/"}]
                data = json.dumps(d).encode()
            self.send(200, data, "text/plain; charset=utf-8" if f.suffix.lower() == ".md" else mimetypes.guess_type(f.name)[0] or "application/octet-stream")

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = handle_any

    return ThreadingHTTPServer((host, int(cfg.n("PREVIEW_PORT", 8877)) if port is None else port), Handler)


def serve(target: Path, cfg: Config) -> None:
    if not (target / cfg.output).is_dir():
        raise ConfigError(f"{target} has no {cfg.output}/ folder; run documentor first")
    s = make(target, cfg)
    print(f"http://{s.server_address[0]}:{s.server_address[1]}/documentor/  (service: {cfg.s('PREVIEW_UPSTREAM', 'http://127.0.0.1:8080')}, stop with Ctrl+C)", flush=True)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass
