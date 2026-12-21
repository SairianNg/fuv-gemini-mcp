"""OpenCode conversation checkpoints. Keep hashes and the upstream handle, never file contents."""
import hashlib
import json
import os
import threading
from pathlib import Path
from uuid import uuid4
from . import config


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def checkpoint(folder, chat):
    key = digest([config.URL, os.path.normcase(os.path.realpath(folder)), chat])
    return Path(config.DATA_DIR, "opencode-chats", key + ".json")


_locks = [threading.Lock() for _ in range(64)]


def lock(path):
    return _locks[int(path.stem[:2], 16) % len(_locks)]


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def content(value):
    if isinstance(value, list) and all(p.get("type") == "text" for p in value):
        return "\n".join(p.get("text", "") for p in value)
    return value or ""


def arguments(call):
    raw = call.get("function", {}).get("arguments", {})
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw


def history(messages):
    """Match OpenCode's next request to the answer actually sent, independent of wire call IDs."""
    hashes, by_id = [], {}
    clean, latest = [], {}
    for message in messages:
        role = message.get("role")
        value = content(message.get("content"))
        if role == "assistant":
            calls = []
            for call in message.get("tool_calls") or []:
                spec = (call.get("function", {}).get("name"), arguments(call))
                calls.append(spec)
                by_id[call.get("id")] = spec
            hashes.append(digest([role, value, calls]))
        elif role == "tool":
            name, args = by_id.get(message.get("tool_call_id"), (None, {}))
            checksum = digest(value)
            hashes.append(digest([role, name, args, checksum]))
            message = dict(message, _tool_name=name or "?")
            if name == "read" and isinstance(args, dict) and (args.get("path") or args.get("filePath")):
                target = args.get("path") or args["filePath"]
                options = {k: v for k, v in args.items() if k not in ("path", "filePath")}
                key = digest([os.path.normcase(os.path.normpath(target)), options])
                if latest.get(key) == checksum:
                    message["content"] = "[Same read result as previously supplied for %s; contents unchanged.]" % json.dumps(args, ensure_ascii=False)
                latest[key] = checksum
        else:
            hashes.append(digest([role, value]))
        clean.append(message)
    return hashes, clean
