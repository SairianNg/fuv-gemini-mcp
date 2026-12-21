"""A loopback rendezvous with the unpacked Brave extension. Only Project URLs cross it."""
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from . import config, project_chat

ORIGIN = "chrome-extension://ddlnbnojlcgkgghejljdofimaoknpgnn"
condition = threading.Condition()
pending = {}
last_poll = float("-inf")


def project_for(folder):
    settings = Path(config.DATA_DIR, "opencode-projects.json")
    if not folder or not settings.exists():
        return None
    projects = json.loads(settings.read_text(encoding="utf-8-sig"))
    key = os.path.normcase(os.path.realpath(folder))
    for name, item in projects.items():
        if item.get("brave") is True and key == os.path.normcase(os.path.realpath(name)):
            return "https://vertexaisearch.cloud.google/home/cid/%s/r/project/%s" % (item["tenant"], item["project"])
    return None


def provision(path, folder, project):
    with condition:
        if time.monotonic() - last_poll > 45 and not pending:
            raise RuntimeError("Mở Brave với tiện ích FUV Project Chats, nhấn biểu tượng tiện ích rồi gửi lại.")
        job_id = secrets.token_urlsafe(24)
        job = pending[job_id] = {"project": project, "claimed": False}
        condition.notify_all()
        try:
            if not condition.wait_for(lambda: job["claimed"], timeout=25):
                raise RuntimeError("Tiện ích Brave chưa nhận yêu cầu. Nhấn biểu tượng FUV Project Chats để kết nối lại.")
            if not condition.wait_for(lambda: "result" in job, timeout=95):
                stage = job.get("stage", "claimed")
                raise RuntimeError("Brave đã nhận yêu cầu nhưng chưa trả kết quả. Bước cuối: " + stage)
            result = job["result"]
        finally:
            del pending[job_id]
    if not re.fullmatch(re.escape(project) + r"/session/[0-9]+", result):
        raise RuntimeError("Brave: " + result[:220])
    status = project_chat.bind(path, folder, result)
    if status != project_chat.ACK:
        raise RuntimeError(status)
    return project_chat.lookup(path)


def poll():
    global last_poll
    with condition:
        last_poll = time.monotonic()
        condition.wait_for(lambda: any(not j["claimed"] for j in pending.values()), timeout=15)
        last_poll = time.monotonic()
        for job_id, job in pending.items():
            if not job["claimed"]:
                job["claimed"] = True
                condition.notify_all()
                return {"id": job_id, "project": job["project"]}
    return {}


def progress(job_id, stage):
    with condition:
        job = pending.get(job_id)
        if not job or not job["claimed"] or stage not in ("open", "compose", "check-input", "submit", "sent"):
            return False
        job["stage"] = stage
        return True


def finish(job_id, result):
    with condition:
        job = pending.get(job_id)
        if not job or not job["claimed"]:
            return False
        job.setdefault("result", result)
        condition.notify_all()
        return True
