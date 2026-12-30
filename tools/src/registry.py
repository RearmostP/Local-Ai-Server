"""Tool registry, the nanobot pattern.

Each tool has a name, a description, a parameters JSON schema and
an execute function. Definitions go to the brain as OpenAI-style
function tools; Basalt supports native tool_calls.
"""
import files
import shell
import web


def tool(name, description, properties, required, execute):
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
        "execute": execute,
    }


def string(description):
    return {"type": "string", "description": description}


TOOLS = [
    tool("read_file",
         "Read a text file. Returns lines from offset. Without root, "
         "only inside allowed directories.",
         {"path": string("File path, absolute or relative to the workspace"),
          "offset": {"type": "integer", "description": "First line, 0-based"},
          "limit": {"type": "integer", "description": "Max lines, default 400"}},
         ["path"],
         lambda c, r, a: files.read_file(c, r, a["path"], a.get("offset", 0), a.get("limit", 400))),
    tool("write_file",
         "Write a whole file, creating parent directories. Overwrites. "
         "Use for new files or full rewrites, not small edits.",
         {"path": string("File path"),
          "content": string("Full file content")},
         ["path", "content"],
         lambda c, r, a: files.write_file(c, r, a["path"], a["content"])),
    tool("edit_file",
         "Exact search-and-replace in one file. old_text must appear "
         "exactly once; copy it from read_file.",
         {"path": string("File path"),
          "old_text": string("Exact text to replace"),
          "new_text": string("Replacement text")},
         ["path", "old_text", "new_text"],
         lambda c, r, a: files.edit_file(c, r, a["path"], a["old_text"], a["new_text"])),
    tool("list_dir",
         "List one directory with entry kinds and sizes.",
         {"path": string("Directory path, default workspace root")},
         [],
         lambda c, r, a: files.list_dir(c, r, a.get("path", "."))),
    tool("exec",
         "Run a shell command with a timeout. Without root, the "
         "working directory must be inside an allowed directory.",
         {"command": string("Shell command"),
          "working_dir": string("Working directory, optional"),
          "timeout": {"type": "integer", "description": "Seconds, optional"}},
         ["command"],
         lambda c, r, a: shell.exec_command(
             c, r, a["command"], a.get("working_dir"), a.get("timeout"))),
    tool("web_search",
         "Search the web. Returns titles, URLs and snippets. Use for "
         "current information instead of guessing.",
         {"query": string("Search query")},
         ["query"],
         lambda c, r, a: web.web_search(c, r, a["query"])),
    tool("web_fetch",
         "Fetch a web page and return its readable text.",
         {"url": string("Full http(s) URL")},
         ["url"],
         lambda c, r, a: web.web_fetch(c, r, a["url"])),
]

BY_NAME = {t["name"]: t for t in TOOLS}


def definitions(config=None):
    """OpenAI-style function definitions for the brain.

    A tool whose level is "disabled" is not advertised at all;
    check_level in permissions.py still refuses it if called.
    """
    levels = (config or {}).get("tool_levels", {})
    return [{
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["parameters"],
        },
    } for t in TOOLS if levels.get(t["name"]) != "disabled"]
