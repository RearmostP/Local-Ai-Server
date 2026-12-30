"""Attachments: save to disk, describe, detect images.

Every attachment is saved as a real file so the agent can read it
with its tools later. The disk name is safe (no paths, no ".."),
unique with a timestamp, keeps the original extension, and never
overwrites an existing file. The brain gets a text block with name,
type, size and the saved full path — plus inline content for text
files, truncated like the interface already truncates.

Limits are enforced here on the server, not only in the interface:
at most 2MB decoded (the interface limit), base64 and field types
validated, and invalid input raises ValueError, which the server
turns into HTTP 400. Files land inside the conversation sandbox,
in its default attachments folder:
  <conversations_dir>/<agent>/<session>/attachments/
conversations_dir sits inside the tools allowed_dirs, so the
agent can read its own attachment without root, and deleting the
conversation deletes its attachments with it. Older files saved
in the old global folder stay readable by their full path, which
is what the session history records. On every save, files in
that conversation older than attachment_retention_days (default
30) are deleted and the folder is capped at
attachment_max_files (default 200), oldest first; the message
to the brain quotes those configured values, not hard-coded ones.
"""
import base64
import binascii
import os
import re
import time
import uuid

INLINE_LIMIT = 50000  # same limit the interface cuts text at
MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024  # same cap the interface shows
RETENTION_DAYS = 30
MAX_FILES_PER_AGENT = 200

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
IMAGE_MIMES = {"png": "image/png", "jpg": "image/jpeg",
               "jpeg": "image/jpeg", "webp": "image/webp",
               "gif": "image/gif"}


def retention_days(config):
    try:
        return float(config.get("attachment_retention_days", RETENTION_DAYS))
    except (TypeError, ValueError, AttributeError):
        return float(RETENTION_DAYS)


def max_files(config):
    try:
        return int(config.get("attachment_max_files", MAX_FILES_PER_AGENT))
    except (TypeError, ValueError, AttributeError):
        return MAX_FILES_PER_AGENT


def _format_number(value):
    return str(int(value)) if float(value).is_integer() else str(value)


def _safe_part(value, fallback):
    safe = "".join(c for c in str(value or "")
                   if c.isalnum() or c in "-_")
    return safe or fallback


def conversation_dir(config, workspace, agent_id=None, session_id=None):
    """The conversation sandbox folder for one chat.

    <conversations_dir>/<agent>/<session>/ — inside the tools
    allowed_dirs, so attachments there are readable without root.
    """
    base = config.get("conversations_dir") or os.path.join(
        os.path.dirname(os.path.abspath(workspace)),
        "workspace", "conversations")
    return os.path.join(base, _safe_part(agent_id, "agent"),
                        _safe_part(session_id, "default"))


def attachments_dir(config, workspace, agent_id=None, session_id=None):
    """Default attachments folder inside the conversation sandbox.

    Legacy configs with an explicit attachments_dir and no
    conversations_dir keep the old per-agent folder.
    """
    if config.get("attachments_dir") and not config.get("conversations_dir"):
        base = config["attachments_dir"]
        if agent_id:
            return os.path.join(base, _safe_part(agent_id, "agent"))
        return base
    return os.path.join(
        conversation_dir(config, workspace, agent_id, session_id),
        "attachments")


def safe_name(name):
    """Strip any path and weird chars, keep the extension. Never '..'."""
    name = os.path.basename(str(name or "file"))
    name = re.sub(r"[^\w.\-]", "_", name).strip("._") or "file"
    return name[:120]


def extension_of(attachment):
    name = attachment.get("name", "")
    if not isinstance(name, str):
        return ""
    _, ext = os.path.splitext(name)
    return ext.lstrip(".").lower() if ext else ""


def is_image(attachment):
    kind = attachment.get("type") or ""
    return ((isinstance(kind, str) and kind.startswith("image/"))
            or extension_of(attachment) in IMAGE_EXTENSIONS)


def image_mime(attachment):
    kind = attachment.get("type") or ""
    if isinstance(kind, str) and kind.startswith("image/"):
        return kind
    return IMAGE_MIMES.get(extension_of(attachment), "image/png")


def _decode(attachment):
    """Validated attachment bytes, or raise ValueError (-> HTTP 400)."""
    for field in ("name", "type"):
        value = attachment.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"attachment {field} must be a string")
    content_base64 = attachment.get("content_base64")
    content_text = attachment.get("content_text")
    if content_base64 is not None:
        if not isinstance(content_base64, str):
            raise ValueError("attachment content_base64 must be a string")
        compact = "".join(content_base64.split())
        # Reject by encoded length before decoding a huge payload.
        if len(compact) > (MAX_ATTACHMENT_BYTES * 4 // 3) + 8:
            raise ValueError("attachment too large (max 2MB)")
        try:
            data = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("attachment content_base64 is not valid base64")
    elif content_text is not None:
        if not isinstance(content_text, str):
            raise ValueError("attachment content_text must be a string")
        data = content_text.encode("utf-8")
    else:
        raise ValueError("attachment has no content")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise ValueError("attachment too large (max 2MB)")
    return data


def _cleanup(directory, config, cap_count):
    """Delete old files in one folder; never raise on cleanup."""
    cutoff = time.time() - retention_days(config) * 86400
    try:
        names = os.listdir(directory)
    except OSError:
        return
    files = []
    for name in names:
        path = os.path.join(directory, name)
        try:
            if os.path.isfile(path):
                files.append((os.path.getmtime(path), path))
        except OSError:
            continue
    files.sort()  # oldest first
    keep = []
    for mtime, path in files:
        if mtime < cutoff:
            try:
                os.remove(path)
            except OSError:
                pass
        else:
            keep.append(path)
    if cap_count:
        cap = max_files(config)
        # Room for the file about to be saved.
        for path in keep[:max(0, len(keep) - (cap - 1))]:
            try:
                os.remove(path)
            except OSError:
                pass


def save_attachment(config, workspace, attachment, agent_id=None,
                    session_id=None):
    """Save the attachment to disk. Returns {"path", ...} or None.

    Raises ValueError on invalid or oversized input. Never
    overwrites: the file name carries a timestamp and a uuid.
    """
    if attachment is None:
        return None
    if not isinstance(attachment, dict):
        raise ValueError("attachment must be an object")
    if not attachment:
        return None
    data = _decode(attachment)

    directory = attachments_dir(config, workspace, agent_id, session_id)
    os.makedirs(directory, exist_ok=True)
    # This conversation only: age + count cap.
    _cleanup(directory, config, cap_count=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem, ext = os.path.splitext(safe_name(attachment.get("name")))
    # Unique, readable, and collision-safe: retry with a new uuid.
    while True:
        file_name = f"{stamp}-{uuid.uuid4().hex[:8]}-{stem}{ext}"
        path = os.path.join(directory, file_name)
        if not os.path.exists(path):
            break
    try:
        with open(path, "wb") as f:
            f.write(data)
    except OSError:
        # No partial orphan left for retention cleanup to find.
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return {"path": path, "size": len(data)}


def describe(config, attachment, saved):
    """The text block the brain sees: name, type, size, saved path.

    Text files also carry inline content (truncated). PDF gets an
    explicit note that no extraction tool exists on this system.
    Binary gets a note only, never the raw base64.
    """
    if not attachment:
        return ""
    name = attachment.get("name", "?")
    kind = attachment.get("type") or "לא ידוע"
    size = (saved or {}).get("size", attachment.get("size", 0))
    path = (saved or {}).get("path", "?")
    head = (f"[קובץ מצורף '{name}' (סוג {kind}, גודל {size} בתים) — "
            f"שמור בנתיב: {path}. העותק זמני: נמחק אחרי "
            f"{_format_number(retention_days(config))} יום או מעל "
            f"{max_files(config)} "
            f"קבצים בשיחה, אז נתיב ישן בהיסטוריה עלול לא "
            f"להיות קיים יותר.]")

    content_text = attachment.get("content_text")
    if isinstance(content_text, str) and content_text:
        # Text/code/markdown/json/csv: inline + path.
        return f"{head}\n[תוכן הקובץ המצורף:]\n{content_text[:INLINE_LIMIT]}\n[/תוכן הקובץ]"

    if kind == "application/pdf" or extension_of(attachment) == "pdf":
        return (f"{head}\n[PDF: אין במערכת כלי חילוץ טקסט PDF "
                f"(fitz/PyPDF2/pdfplumber/pdftotext לא מותקנים), "
                f"התוכן לא חולץ. אפשר לגשת לקובץ בנתיב המלא באמצעות כלי "
                f"read_file/exec.]")

    if is_image(attachment):
        # Image: sent to the brain as a vision block, so it's visible.
        return (head + "\n[התמונה מצורפת להודעה גם כבלוק חזון "
                f"(image_url) ואפשר לראות אותה. העתק שמור בנתיב: {path}]")

    return head + "\n[תוכן בינארי, אי אפשר לקרוא אותו כטקסט]"


def vision_message(attachment, text_block):
    """OpenAI-style content list for image attachments (Basalt supports it).

    Returns None when the attachment is not an image with base64.
    The base64 was already validated and size-capped on save.
    """
    if not attachment or not isinstance(attachment.get("content_base64"), str):
        return None
    if not attachment["content_base64"] or not is_image(attachment):
        return None
    compact = "".join(attachment["content_base64"].split())
    data_url = f"data:{image_mime(attachment)};base64,{compact}"
    return [
        {"type": "text", "text": text_block},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]
