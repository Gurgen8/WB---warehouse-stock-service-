#!/usr/bin/env python3
"""PreToolUse-хук Claude Code: не даёт агенту утечь токеном.

- Write/Edit: запрещает писать JWT-подобные строки куда-либо, кроме .env.
- Bash: перед `git commit` сканирует проиндексированные файлы на токены и
  запрещает индексировать .env.

Код выхода 2 блокирует вызов инструмента, stderr уходит агенту как причина.
"""

import json
import re
import subprocess
import sys

JWT = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")


def block(reason: str) -> None:
    print(f"block_secrets: {reason}", file=sys.stderr)
    sys.exit(2)


def main() -> None:
    event = json.load(sys.stdin)
    tool = event.get("tool_name")
    args = event.get("tool_input") or {}

    if tool in ("Write", "Edit"):
        path = args.get("file_path", "")
        text = args.get("content") or args.get("new_string") or ""
        if JWT.search(text) and not path.endswith("/.env"):
            block(f"в {path} похоже на токен. Секреты храним только в .env.")

    if tool == "Bash":
        cmd = args.get("command", "")
        if re.search(r"git\s+add\b.*(\s|/)\.env(\s|$)", cmd) or re.search(r"git\s+add\s+(-f|--force)", cmd):
            block(".env и принудительное добавление игнорируемых файлов запрещены.")
        if re.search(r"git\s+commit\b", cmd):
            staged = subprocess.run(["git", "diff", "--cached", "--name-only"], capture_output=True, text=True).stdout
            if any(f == ".env" or f.endswith("/.env") for f in staged.split()):
                block(".env в индексе. Уберите: git restore --staged .env")
            diff = subprocess.run(["git", "diff", "--cached"], capture_output=True, text=True).stdout
            if JWT.search(diff):
                block("в проиндексированных изменениях найден токен.")


if __name__ == "__main__":
    main()
