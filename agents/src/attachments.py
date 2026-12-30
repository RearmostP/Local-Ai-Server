"""Attachments: save to disk, describe, detect images.

Every attachment is saved as a real file so the agent can read it
with its tools later. The disk name is safe (no paths, no ".."),
unique with a timestamp, keeps the original extension, and never
overwrites an existing file. The brain gets a text block with name,
type, size and the saved full path — plus inline content for text
files, truncated like the interface already truncates.
"""
import base64
import binascii
import os
import re
import time
import uuid

INLINE_LIMIT = 50000  # same limit the interface cuts text at

# Extensions we treat as readable text (inline in the message too).
TEXT_EXTENSIONS = {
    "txt", "md", "py", "js", "ts", "json", "csv", "tsv", "html",
    "htm", "css", "xml", "yaml", "yml", "sh", "log", "ini", "toml",
    "c", "h", "cpp", "go", "rs", "rb", "php", "sql", "conf",
}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
IMAGE_MIMES = {"png": "image/png", "jpg": "image/jpeg",
               "jpeg": "image/jpeg", "webp": "image/webp",
               "gif": "image/gif"}


def attachments_dir(config, workspace):
    """Configured dir, or a sane default next to the agent workspace."""
    return config.get("attachments_dir") or os.path.join(workspace, "attachments")


def safe_name(name):
    """Strip any path and weird chars, keep the extension. Never '..'."""
    name = os.path.basename(str(name or "file"))
    name = re.sub(r"[^\w.\-]", "_", name).strip("._") or "file"
    return name[:120]


def extension_of(attachment):
    name = attachment.get("name", "")
    _, ext = os.path.splitext(name)
    return ext.lstrip(".").lower() if ext else ""


def is_text(attachment):
    kind = attachment.get("type") or ""
    return (kind.startswith("text/") or kind == "application/json"
            or extension_of(attachment) in TEXT_EXTENSIONS)


def is_image(attachment):
    kind = attachment.get("type") or ""
    return kind.startswith("image/") or extension_of(attachment) in IMAGE_EXTENSIONS


def image_mime(attachment):
    kind = attachment.get("type") or ""
    if kind.startswith("image/"):
        return kind
    return IMAGE_MIMES.get(extension_of(attachment), "image/png")


def save_attachment(config, workspace, attachment):
    """Save the attachment to disk. Returns {"path", ...} or None.

    Never overwrites: the file name carries a timestamp and a uuid.
    """
    if not attachment:
        return None
    content_base64 = attachment.get("content_base64")
    content_text = attachment.get("content_text")
    if content_base64:
        try:
            data = base64.b64decode(content_base64, validate=False)
        except (binascii.Error, ValueError):
            return None
    elif content_text is not None:
        data = str(content_text).encode("utf-8")
    else:
        return None

    directory = attachments_dir(config, workspace)
    os.makedirs(directory, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem = os.path.splitext(safe_name(attachment.get("name")))[0]
    ext = os.path.splitext(safe_name(attachment.get("name")))[1]
    # Unique, readable, and collision-safe: retry with a new uuid.
    while True:
        file_name = f"{stamp}-{uuid.uuid4().hex[:8]}-{stem}{ext}"
        path = os.path.join(directory, file_name)
        if not os.path.exists(path):
            break
    with open(path, "wb") as f:
        f.write(data)
    return {"path": path}


def describe(attachment, saved):
    """The text block the brain sees: name, type, size, saved path.

    Text files also carry inline content (truncated). PDF gets an
    explicit note that no extraction tool exists on this system.
    Binary gets a note only, never the raw base64.
    """
    if not attachment:
        return ""
    name = attachment.get("name", "?")
    kind = attachment.get("type") or "לא ידוע"
    size = attachment.get("size", 0)
    path = (saved or {}).get("path", "?")
    head = (f"[קובץ מצורף '{name}' (סוג {kind}, גודל {size} בתים) — "
            f"שמור בנתיב: {path}]")

    content_text = attachment.get("content_text")
    if content_text:
        # Text/code/markdown/json/csv: inline + path.
        return f"{head}\n[תוכן הקובץ המצורף:]\n{content_text}\n[/תוכן הקובץ]"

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
    """
    if not attachment or not attachment.get("content_base64"):
        return None
    if not is_image(attachment):
        return None
    data_url = (f"data:{image_mime(attachment)};base64,"
                f"{attachment['content_base64']}")
    return [
        {"type": "text", "text": text_block},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]