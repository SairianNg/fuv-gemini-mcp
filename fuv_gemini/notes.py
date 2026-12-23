"""gemini_notes: short checked facts kept on disk and shown in later jobs."""
import os
import re as _re, time as _time
from .config import NOTES_DIR, NOTES_MAX, NOTES_TOTAL


def _notes_path(name):
    if not _re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", name or ""):
        raise ValueError("notes name: lowercase letters, digits, - or _, up to 40 chars")
    return os.path.join(NOTES_DIR, name + ".md")


def notes_read(name):
    f = _notes_path(name)
    return open(f, encoding="utf-8").read() if os.path.exists(f) else ""


def notes_lines(name):
    return [l[2:] for l in notes_read(name).splitlines() if l.startswith("- ")]


def notes_write(name, lines):
    os.makedirs(NOTES_DIR, exist_ok=True)
    body = "# notes: %s\n\n" % name + "".join("- %s\n" % l for l in lines)
    if len(body) > NOTES_MAX:
        raise ValueError("notes '%s' would be %d chars (max %d); remove or shorten old notes first"
                         % (name, len(body), NOTES_MAX))
    open(_notes_path(name), "w", encoding="utf-8").write(body)
    return body


def notes_add(name, text):
    text = " ".join(str(text).split())
    if not text:
        raise ValueError("empty note")
    return notes_write(name, notes_lines(name) + ["%s (%s)" % (text, _time.strftime("%d %b %Y"))])


def notes_remove(name, number):
    lines = notes_lines(name)
    if not 1 <= int(number) <= len(lines):
        raise ValueError("no note %s (there are %d)" % (number, len(lines)))
    del lines[int(number) - 1]
    return notes_write(name, lines)


def notes_list():
    if not os.path.isdir(NOTES_DIR):
        return []
    return sorted((n[:-3], len(notes_lines(n[:-3]))) for n in os.listdir(NOTES_DIR) if n.endswith(".md"))


def notes_names(notes):
    names = [n.strip() for n in (notes.split(",") if isinstance(notes, str) else (notes or [])) if str(n).strip()]
    for n in names:
        _notes_path(n)  # validates the name
    if os.path.exists(_notes_path("general")) and "general" not in names:
        names.insert(0, "general")
    return list(dict.fromkeys(names))[:4]


def notes_block(names):
    parts, total = [], 0
    for n in names:
        body = notes_read(n).strip() or "(empty)"
        if total + len(body) > NOTES_TOTAL:
            body = body[:max(0, NOTES_TOTAL - total)] + "\n(cut: notes too long)"
        total += len(body)
        parts.append("<NOTES name=\"%s\">\n%s\n</NOTES>" % (n, body))
    return "\n".join(parts)


def notes_call(a):
    act, name = a.get("action"), a.get("name")
    if act == "list":
        ls = notes_list()
        return "\n".join("%s: %d notes" % x for x in ls) or "no notes yet"
    if not name:
        raise ValueError("name is required")
    if act == "add":
        notes_add(name, a.get("text", ""))
    elif act == "remove":
        notes_remove(name, a.get("number", 0))
    elif act != "read":
        raise ValueError("action must be list, read, add or remove")
    lines = notes_lines(name)
    return "\n".join("%d. %s" % (i, l) for i, l in enumerate(lines, 1)) or "notes '%s' is empty" % name

