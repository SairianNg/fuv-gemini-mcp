"""The MCP server: JSON-RPC over stdin/stdout. What the tools are and do is in mcp_tools.py."""
import json, os, queue, sys, threading
from .mcp_tools import TOOLS

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602


class _Lane:
    """Runs its calls one after another in a thread of its own. The thread is a daemon, so Ctrl+C still stops
    the server at once instead of waiting minutes for Gemini."""
    def __init__(self):
        self.calls = queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        while True:
            call = self.calls.get()
            try:
                call()
            finally:
                self.calls.task_done()


def _call_tool(fn, args):
    try:
        text, is_error = fn(args)
    except Exception as e:
        text, is_error = "Error: %s" % e, True
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def mcp():
    lock, lanes = threading.Lock(), {}

    def send(mid, **body):
        line = json.dumps(dict({"jsonrpc": "2.0", "id": mid}, **body)) + "\n"
        with lock:
            try:
                sys.stdout.write(line)
                sys.stdout.flush()
            except (OSError, ValueError):   # broken or closed: the editor is gone
                # Stop everything now: nothing still waiting may reach Gemini. _exit, because the main thread
                # can be stuck reading input that never comes.
                os._exit(1)

    def fail(mid, code, message):
        send(mid, error={"code": code, "message": message})

    def handle(msg):
        if not isinstance(msg, dict):
            return fail(None, INVALID_REQUEST, "expected one JSON-RPC object per line")
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            return  # notification
        if not isinstance(params, dict):
            return fail(mid, INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            return send(mid, result={"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                                     "capabilities": {"tools": {}},
                                     "serverInfo": {"name": "fuv-gemini", "version": "1.0"}})
        if method == "ping":
            return send(mid, result={})
        if method == "tools/list":
            return send(mid, result={"tools": [schema for schema, _fn, _lane in TOOLS.values()]})
        if method != "tools/call":
            return fail(mid, METHOD_NOT_FOUND, "unknown method")
        name, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(name, str) or name not in TOOLS:
            return fail(mid, INVALID_PARAMS, "unknown tool %r; the tools are: %s" % (name, ", ".join(TOOLS)))
        if not isinstance(args, dict):
            return fail(mid, INVALID_PARAMS, "arguments must be an object")
        _schema, fn, lane = TOOLS[name]
        if lane is None:
            return send(mid, result=_call_tool(fn, args))
        if lane not in lanes:
            lanes[lane] = _Lane()
        lanes[lane].calls.put(lambda: send(mid, result=_call_tool(fn, args)))

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):   # RecursionError: thousands of nested brackets
            fail(None, PARSE_ERROR, "not valid JSON")
            continue
        handle(msg)
    for lane in lanes.values():   # input closed: finish what was asked, then stop
        lane.calls.join()
