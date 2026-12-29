import http.server
import json
import threading


def sse(rows):
    return b"".join(f"event: {r['type']}\ndata: {json.dumps(r)}\n\n".encode() for r in rows)


def anthropic(body, plan):
    said = [
        b
        for m in body["messages"]
        if isinstance(m["content"], list)
        for b in m["content"]
        if b.get("type") == "tool_result"
    ]
    n = len({b["tool_use_id"] for b in said})
    name = next((t["name"] for t in body.get("tools") or [] if t["name"].lower() == "bash"), None)
    tool = bool(name and n < len(plan))
    block = (
        {"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": {}}
        if tool
        else {"type": "text", "text": ""}
    )
    delta = (
        {"type": "input_json_delta", "partial_json": json.dumps({"command": plan[n]})}
        if tool
        else {"type": "text_delta", "text": "done"}
    )
    msg = {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": body["model"]}
    msg |= {"content": [], "stop_reason": None, "stop_sequence": None}
    msg |= {"usage": {"input_tokens": 1, "output_tokens": 1}}
    stop = {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}
    return sse(
        [
            {"type": "message_start", "message": msg},
            {"type": "content_block_start", "index": 0, "content_block": block},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": stop, "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ]
    )


def serve(plans, port=0):
    seen = {}

    class H(http.server.BaseHTTPRequestHandler):
        def answer(self, code, out=b"{}"):
            ctype = "text/event-stream" if code == 200 else "application/json"
            self.send_response(code)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_POST(self):
            n = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            arm = self.path.split("/")[1]
            if "count_tokens" in self.path or "messages" not in body or arm not in plans:
                return self.answer(404)
            seen.setdefault(arm, []).append(body)
            self.answer(200, anthropic(body, plans[arm]))

        def do_GET(self):
            self.answer(404)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen
