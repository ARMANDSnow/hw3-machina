"""本机辅助录入页，仅显示公开教学资料。"""
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

root = Path(__file__).resolve().parents[1]
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            return self.send_error(404)
        body = "<meta charset=utf-8><title>智铣 · IST 录入材料</title><h1>智铣 · IST 录入材料</h1>"
        for path in ["outputs/ist/machina_plan.py", "outputs/ist/machina_risk.py", "ist/skills.md", "ist/plan_example.json"]:
            text = (root / path).read_text()
            body += f'<h2>{path}</h2><pre id="{Path(path).stem}">{html.escape(text)}</pre>'
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())
if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 8281),Handler).serve_forever()
