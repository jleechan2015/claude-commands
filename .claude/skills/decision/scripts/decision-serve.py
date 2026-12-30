#!/usr/bin/env python3
"""Minimal tailnet-only HTTP server for interactive /decision HTML sheets."""
import argparse, json, mimetypes, os, re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


def make_handler(root: Path, answers_dir: Path):
    answers_dir.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, obj: dict):
            raw = json.dumps(obj, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                return self._send_json(200, {"ok": True, "root": str(root)})
            rel = parsed.path.lstrip("/")
            if not rel:
                htmls = sorted(p.name for p in root.glob("*.html"))
                return self._send_json(200, {"sheets": htmls})
            target = (root / rel).resolve()
            if not str(target).startswith(str(root.resolve()) + os.sep) or not target.is_file():
                return self._send_json(404, {"error": "not_found"})
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path != "/save":
                return self._send_json(404, {"error": "not_found"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 25 * 1024 * 1024:
                return self._send_json(400, {"error": "invalid_content_length"})
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception as e:
                return self._send_json(400, {"error": f"invalid_json: {e}"})
            sheet = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(payload.get("sheet") or "decision"))[:80]
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            out_path = answers_dir / f"{sheet}-{ts}.json"
            payload["received_at"] = ts
            out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            (answers_dir / "latest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(f"[decision-serve] saved {out_path} ({length} bytes)", flush=True)
            return self._send_json(200, {"ok": True, "saved": str(out_path), "bytes": length, "received_at": ts})

        def log_message(self, fmt, *args):
            print(f"[decision-serve] {self.address_string()} {fmt % args}", flush=True)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--answers-dir", default="")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18445)
    args = ap.parse_args()
    root = Path(args.root).resolve()
    answers = Path(args.answers_dir).resolve() if args.answers_dir else root / "answers"
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(root, answers))
    print(f"[decision-serve] listening http://{args.host}:{args.port} root={root} answers={answers}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
