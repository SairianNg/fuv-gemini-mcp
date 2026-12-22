"""Reading Gemini's JSON reply into one action, and hiding email addresses in text."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import EMAIL


_DEC = json.JSONDecoder(strict=False)   # strict=False: raw newlines/tabs inside strings are allowed


def _fix_escapes(s):
    """A backslash JSON doesn't know (JS regex \\. or \\d, or \\') -> a literal backslash.
    Pairs are read left to right, so an existing \\\\ stays as it is."""
    return _re.sub(r"\\(.)", lambda m: m.group(0) if m.group(1) in '"\\/bfnrtu' else "\\\\" + m.group(1), s, flags=_re.S)


def _loads(s):
    """Strict JSON first; then the two slips Gemini makes in long writes (8 Dec 2026: 5 of the 6 big
    "cut off" writes were whole replies with raw newlines or a regex escape inside content)."""
    try:
        return json.loads(s)
    except Exception:
        pass
    for t in (s, _fix_escapes(s)):
        try:
            return _DEC.decode(t)
        except Exception:
            pass
    raise ValueError("not JSON")


def _raw_first(s):
    for t in (s, _fix_escapes(s)):
        try:
            return _DEC.raw_decode(t)[0]
        except Exception:
            pass
    raise ValueError("not JSON")


def _parse(text):
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`").removeprefix("json").strip()
    try:
        o = _loads(s)
    except Exception:
        o = None
    if o is None and "{" in s:  # first whole object, ignore anything after it
        try:
            o = _raw_first(s[s.index("{"):])
        except Exception:
            o = None
    if o is None:
        m = _re.search(r"\{.*\}", s, _re.S)
        try:
            o = _loads(m.group(0)) if m else None
        except Exception:
            o = None
    return o if isinstance(o, dict) and ({"tool", "tools", "final", "blocked", "note"} & o.keys()) else None


def _red(s):
    return EMAIL.sub("[email]", s)
