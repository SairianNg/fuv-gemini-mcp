"""Explicit, local one-to-one links between OpenCode chats and Gemini web chats."""
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from . import chat_state, config


LEGACY_ACK_PREFIX = "FUV: Đã ghép chat này với Gemini Project "
ACK = "FUV: Đã ghép chat này với Gemini Project của folder."
TABLE = "CREATE TABLE IF NOT EXISTS links (chat TEXT PRIMARY KEY, session TEXT NOT NULL, web_id TEXT NOT NULL UNIQUE)"


def command(message):
    if message.get("role") != "user":
        return None
    value = chat_state.content(message.get("content"))
    if isinstance(value, str):
        match = re.fullmatch(r"FUV(?:-|[ \t]+)(LINK|PROJECT)\b\s*(.*)", value.strip(), re.S | re.I)
        if match:
            return match[2].strip(), match[1].upper() == "PROJECT"
    return None


def database():
    return Path(config.DATA_DIR, "opencode-chats", "project-links.sqlite3")


def lookup(path):
    if not path or not database().exists():
        return None
    with closing(sqlite3.connect(database())) as db:
        db.execute(TABLE)
        row = db.execute("SELECT session FROM links WHERE chat=?", (path.stem,)).fetchone()
    return row[0] if row else None


def guidance(message, folder, steps, files):
    lines = [message]
    if folder:
        lines.append("Thư mục đang mở: `%s`" % folder)
    lines.append("**Cách xử lý**\n\n" + "\n".join("%d. %s" % (i, step) for i, step in enumerate(steps, 1)))
    lines.append("**File liên quan trên máy**\n\n" + "\n".join(
        "- %s: [%s](<%s>)" % (label, path, Path(path).as_posix()) for label, path in files))
    return "\n\n".join(lines)


def bind(path, folder, url, register=False):
    settings = Path(config.DATA_DIR, "opencode-projects.json")
    registry = ("Cơ sở dữ liệu lưu liên kết (provider tự cập nhật)", database())
    mapping_file = ("Cấu hình Project đã khai báo trên máy", settings)
    project_step = "Trong Brave, mở Gemini Enterprise → Projects → chọn Project dành cho thư mục code này."
    chat_step = "Trong Project đó, chọn New chat, gửi một tin nhắn rồi sao chép URL có cả `/project/` và `/session/`."
    link_step = "Quay lại chat OpenCode và gửi `FUV-LINK <URL vừa sao chép>`. Khi thấy thông báo đã ghép, bạn có thể bắt đầu code."
    def problem(reason, steps, *files):
        return guidance("FUV: " + reason, folder, steps, files or (registry,))
    if not path or not folder:
        return problem("Thiếu thông tin chat hoặc folder từ plugin OpenCode.",
                       ["Mở folder code trong OpenCode Desktop và chọn model FUV Gemini Neon.",
                        "Kiểm tra mục plugins trong cấu hình global trỏ tới thư mục chứa index.js bên dưới, rồi mở lại Desktop."],
                       ("Cấu hình OpenCode", Path.home()/".config/opencode/opencode.json"),
                       ("Plugin cung cấp mã chat và folder", Path(__file__).resolve().parents[1]/"opencode-plugin/index.js"))
    projects = json.loads(settings.read_text(encoding="utf-8-sig")) if settings.exists() else {}
    folder_key = os.path.normcase(os.path.realpath(folder))
    expected = next((item for name, item in projects.items()
                     if os.path.normcase(os.path.realpath(name)) == folder_key), None)
    try:
        uri = urlsplit(url)
    except ValueError:
        uri = None
    route = re.fullmatch(r"/home/cid/([A-Za-z0-9-]+)/r/project/([0-9]+)(?:/session/([0-9]+)|/knowledge)?/?", uri.path) if uri else None
    if not route or uri.scheme != "https" or uri.netloc.lower() != "vertexaisearch.cloud.google" or any(c.isspace() for c in url):
        return problem("URL chưa đúng định dạng của Gemini Enterprise.", [project_step,
                       "Để đăng ký folder, chọn Knowledge, sao chép URL trên thanh địa chỉ và gửi `FUV-PROJECT <URL>` trong OpenCode."
                       if register else chat_step] + ([] if register else [link_step]), mapping_file, registry)
    tenant, project, session_id = route.groups()
    database().parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database(), timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS folders (folder TEXT PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL)")
        mapping = ((expected["tenant"], expected["project"]) if expected else
                   db.execute("SELECT tenant, project FROM folders WHERE folder=?", (folder_key,)).fetchone())
        if mapping and mapping != (tenant, project):
            return problem("URL không thuộc Project đã đăng ký cho folder này.",
                           ["Kiểm tra folder hiển thị ở trên. Project đã đăng ký có ID `%s`; URL vừa dán có ID `%s`." % (mapping[1], project),
                            "Mở đúng Project và sao chép lại URL, hoặc mở folder tương ứng trong OpenCode rồi gửi lại lệnh."], mapping_file, registry)
        if not mapping and tenant not in {p["tenant"] for p in projects.values()}:
            return problem("Tenant trong URL chưa được cấu hình cho provider FUV.",
                               ["Trong Brave, chọn hồ sơ đã đăng nhập Gemini Enterprise bằng tài khoản FUV.",
                                "Mở lại Project từ tài khoản đó và sao chép URL mới. Nếu lỗi vẫn còn, nhờ người cài provider kiểm tra cấu hình tenant."], mapping_file)
        if register:
            if not mapping:
                db.execute("INSERT INTO folders VALUES (?, ?, ?)", (folder_key, tenant, project))
            return "FUV: Đã đăng ký Gemini Project " + project + " cho folder " + folder + "."
        if not session_id:
            return problem("FUV-LINK cần URL của cuộc trò chuyện. URL vừa dán chỉ xác định Project.",
                           ["Nếu chỉ đăng ký folder, gửi `FUV-PROJECT <URL vừa dán>`.",
                            chat_step, link_step], mapping_file, registry)
        handle = config.URL.split("/v1alpha/")[1].split("/assistants/")[0] + "/sessions/" + session_id
        db.execute(TABLE)
        row = db.execute("SELECT session FROM links WHERE chat=?", (path.stem,)).fetchone()
        if row:
            return ACK if row[0] == handle else problem("Chat OpenCode này đã ghép với một session khác.",
                        ["Để tiếp tục chat hiện tại, gửi yêu cầu code trực tiếp.",
                         "Để dùng URL mới, tạo chat OpenCode khác trong cùng folder rồi gửi lại FUV-LINK."])
        # Also protect sessions created by the provider before web linking was added.
        for file in database().parent.glob("*.json"):
            if file != path and chat_state.load(file).get("session", "").endswith("/sessions/" + session_id):
                return problem("Session này đã thuộc một chat OpenCode khác.", [chat_step, link_step])
        try:
            db.execute("INSERT INTO links VALUES (?, ?, ?)", (path.stem, handle, session_id))
        except sqlite3.IntegrityError:
            return problem("Session này đã thuộc một chat OpenCode khác.", [chat_step, link_step])
        if not mapping:
            db.execute("INSERT INTO folders VALUES (?, ?, ?)", (folder_key, tenant, project))
    return ACK
