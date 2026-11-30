"""Local contract stub, NOT an AI model. Accepts only the exact synthetic test source."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

SOURCE = "Возможно подключим локальную модель."


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < size <= 50000:
            self.send_error(400)
            return
        try:
            body = json.loads(self.rfile.read(size))
            source = json.loads(body["messages"][1]["content"])
            if source["original"] != SOURCE or body["model"] != "synthetic-contract-test":
                raise ValueError()
        except (ValueError, KeyError, IndexError, TypeError):
            self.send_error(400)
            return
        content = json.dumps(
            {
                "summary": "Синтетическая проверка API: подключение модели пока рассматривается.",
                "items": [
                    {
                        "kind": "идея",
                        "text": "Возможно подключить локальную модель; решение не принято.",
                        "quote": "Возможно",
                    }
                ],
            },
            ensure_ascii=False,
        )
        reply = json.dumps(
            {
                "model": "synthetic-contract-test",
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": content}}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18088)
    args = parser.parse_args()
    print(f"Synthetic-only contract stub at 127.0.0.1:{args.port}; not a real model.", flush=True)
    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
