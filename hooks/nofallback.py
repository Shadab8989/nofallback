#!/usr/bin/env python3
"""nofallback: stops AI agents from hiding errors behind silent fallbacks.

Two ways to run it:
  * Claude Code PreToolUse hook: reads the Write/Edit call as JSON on stdin and
    blocks it, with a reason, if it adds a silent fallback. Claude then rewrites.
  * `python nofallback.py --staged`: a git pre-commit check for any AI tool
    (Cursor, Codex, Copilot...). Exits 1 if the staged changes add silent fallbacks.

Only code an edit ADDS is checked. Test, mock, fixture, seed and example files are
skipped. Standard library only. If this script crashes, the edit is allowed.
"""
import bisect
import json
import os
import re
import subprocess
import sys
from collections import Counter

PY, RB, GO = {"py", "pyw"}, {"rb", "rake"}, {"go"}
BRACE = {"js", "jsx", "ts", "tsx", "mjs", "cjs", "vue", "svelte", "java", "kt", "kts", "cs",
         "php", "swift", "dart", "scala", "groovy"}

SKIP_PATH = re.compile(
    r"(^|/)(tests?|__tests__|specs?|fixtures?|mocks?|__mocks__|stories|e2e|seeds?|seeders?|"
    r"examples?|demos?)/"
    r"|(^|/)(test_[^/]*|conftest\.py|[^/]*_test\.\w+|[^/]*\.(test|spec|stories)\.\w+|"
    r"[^/]*_spec\.rb|[^/]*Tests?\.(java|kt|cs|php|swift)|[^/]*\.blade\.php)$", re.I)

# Catching these means "catch everything". Catching a specific error is handling it.
# Python's "Error" is left out: there it is usually one module's own error (locale.Error).
BROAD = {"Exception", "BaseException", "Throwable", "Error", "StandardError", "dynamic", "Object"}
PY_BROAD = {"Exception", "BaseException"}

# Anything in a catch body that reports, re-raises or retries makes it a real handler.
LOUD = re.compile(r"\b(raise|throw|panic|die|exit|abort|reject|retry|redo)\b|err|exception|fail|"
                  r"log|warn|print|console|report|sentry|alert|notify|trace|debug|flash|toast", re.I)
CALL_WITH_ARGS = re.compile(r"[\w$\])]\s*\(\s*[^)\s]")
# Best-effort cleanup (delete a temp file, close a socket) may ignore its own failure.
CLEANUP = re.compile(r"\b(unlink|rm|rmdir|close|kill|remove|cleanup|clean_up|dispose|release|"
                     r"destroy|terminate|shutdown|disconnect)\w*\s*\(", re.I)
DOES_SOMETHING = re.compile(r"^(if|elif|else|for|foreach|while|do|try|with|await|del|assert|switch|"
                            r"case|echo|go|defer|unset|import|from|global|lock|using|delete)\b"
                            r"|^[\w$.]+\s*\(\s*\)$|[-+*/%|&^]=|\+\+|--")

SECRET_DEFAULT = "hardcoded fallback for a secret"
_DATA = r"data|values?|responses?|results?|records?|items|users?|list|json|payload|rows|products"
SECRET = r"[A-Z0-9_]*(KEY|SECRET|TOKEN|PASSWORD|PASSWD|PWD|DSN|DATABASE_URL|CONNECTION_STRING|CREDENTIALS?)"
LINE_RULES = [
    ("falls back to fake data", re.compile(
        r"\b(fall(ing)?\s?backs?|defaults?|defaulting|revert(s|ing)?|use[sd]?|using|"
        r"return(s|ing)?|serve[sd]?|serving|show(s|ing)?)\b.{0,40}?"
        r"\b(mock|dummy|fake|sample|stub|hard-?coded)[ _-]?(" + _DATA + r")\b"
        r"|(\?\?|\|\||\bor\b|\?:)\s*(mock|dummy|fake|sample)[\w$]*?(" + _DATA + r")", re.I)),
    (SECRET_DEFAULT, re.compile(
        r"\b(os\.environ\.get|os\.getenv|getenv|env|ENV\.fetch)\(\s*['\"]" + SECRET +
        r"['\"]\s*,\s*(['\"])[^'\"]+\3"
        r"|\b(os\.environ\.get|os\.getenv|getenv)\(\s*['\"]" + SECRET +
        r"['\"]\s*\)\s*(or|\?:|\|\|)\s*['\"][^'\"]+['\"]"
        r"|\b(process\.env|import\.meta\.env)(\.|\[['\"])" + SECRET +
        r"(['\"]\])?\s*(\|\||\?\?)\s*['\"`][^'\"`]+['\"`]"
        r"|\bENV\[['\"]" + SECRET + r"['\"]\]\s*(\|\||or)\s*['\"][^'\"]+['\"]")),
]
SWALLOW = "swallows the error: nothing logs it or raises it"
MADE_UP = "returns a made-up value when it fails"
CODE_RULES = [  # checked on code only, with strings and comments blanked out
    (SWALLOW, PY, re.compile(r"\bsuppress\(\s*(Exception|BaseException)\s*\)")),
    (SWALLOW, BRACE, re.compile(r"\.catch\(\s*(_\.|lodash\.)?noop\s*\)")),
    (MADE_UP, RB, re.compile(r"\S\s+rescue\s+(nil|false|true|\[\]|\{\}|0|\"\s*\"|'\s*')\s*$")),
    ("suppresses the error with @", {"php"},
     re.compile(r"(^|[=(,!.:?\s])@\s*\$?[A-Za-z_]\w*\s*[(\[-]")),
]

POLICY = """nofallback is on. When code can fail:
- Let errors surface. Do not wrap code in try/catch just to keep it running.
- Catch only errors you expect, and handle them visibly: log, re-raise, retry, or return an error.
- Never return fake, mock, sample or default data when the real thing fails.
- Never hardcode a fallback for an API key, password, token or database URL. Fail when it is missing.
- Do not keep old code paths "for backwards compatibility" unless asked.
- If a fallback is truly needed, log it and say so in your summary.
A hook blocks edits that add silent fallbacks."""

STR = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|'
                 r'`(?:\\.|[^`\\])*`')


def ext_of(path):
    name = os.path.basename(path).lower()
    return "blade" if name.endswith(".blade.php") else name.rsplit(".", 1)[-1]


def mask(text):
    """Blank out string contents but keep the quotes."""
    return STR.sub(lambda m: m.group(0)[0] + re.sub(r"[^\n]", " ", m.group(0)[1:-1])
                   + m.group(0)[-1], text)


def code_only(text, ext):
    """(text without comments, same with strings blanked too). Both keep positions."""
    parts = []
    if ext in BRACE or ext in GO:
        parts += [r"/\*.*?\*/", r"//[^\n]*"]
    if ext in PY or ext in RB or ext == "php":
        parts.append(r"#[^\n]*")
    masked = mask(text)
    spans = [m.span() for m in re.finditer("|".join(parts), masked, re.S)]
    code = list(text)
    for a, b in spans:
        for k in range(a, b):
            if code[k] != "\n":
                code[k] = " "
    code = "".join(code)
    return code, mask(code)


def verdict(body, names):
    """Why a catch body is a silent fallback, or None if it handles the error."""
    if any(re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(n), body) for n in names):
        return None
    body = re.sub(r"\breturn\s*\(", "return  ", body)  # "return ({})" is a value, not a call
    if LOUD.search(body) or CALL_WITH_ARGS.search(body):
        return None
    value = False
    for s in re.split(r"[\n;]", body):
        s = s.strip()
        if not s or s in ("pass", "...", "continue", "break", "return", "{", "}"):
            continue
        if DOES_SOMETHING.search(s):
            return None
        value = True  # return X, x = X, or a bare value (Ruby, Kotlin)
    return MADE_UP if value else SWALLOW


def _close(masked, i):
    """Index of the bracket that closes the one at masked[i], or -1.

    Gives up after 2,000 characters: a silent catch body is short, and the cap keeps
    the hook fast on odd or unbalanced code."""
    pairs = {"{": "}", "(": ")"}
    o, c, depth = masked[i], pairs[masked[i]], 0
    for j in range(i, min(len(masked), i + 2000)):
        if masked[j] == o:
            depth += 1
        elif masked[j] == c:
            depth -= 1
            if depth == 0:
                return j
    return -1


def _indented(lines, i, indent):
    """Lines after i that are blank or indented deeper than indent."""
    out = []
    for line in lines[i + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


def _vars(param):
    words = re.findall(r"(?<![\w$])\$?[a-z_]\w*", param)
    return [w for w in words if w not in ("let", "var", "final", "const", "as", "unknown", "any")]


def catch_blocks(text, ext):
    """[(first line no, last line no, body, exception var names)] for catch-all blocks."""
    code, masked = code_only(text, ext)
    lines, mlines, out = code.split("\n"), masked.split("\n"), []
    breaks = [m.start() for m in re.finditer("\n", masked)]
    line_at = lambda pos: bisect.bisect_left(breaks, pos)
    if ext in PY or ext in RB:
        head = (re.compile(r"^(\s*)except\b(?!\*)\s*([^:]*):(.*)$") if ext in PY
                else re.compile(r"^(\s*)rescue\b(?!\s*:)()(.*)$"))
        for i, line in enumerate(mlines):
            m = head.match(line)
            if not m:
                continue
            clause = m.group(2) if ext in PY else m.group(3)
            pattern = r"[A-Za-z_][\w.]*" if ext in PY else r"[A-Z][\w.:]*"
            types = re.findall(pattern, re.sub(r"\bas\s+\w+|=>\s*\w+", "", clause))
            broad = PY_BROAD if ext in PY else BROAD
            if types and not any(re.split(r"[.:]", t)[-1] in broad for t in types):
                continue
            names = re.findall(r"(?:\bas|=>)\s*(\w+)", clause)
            inline = lines[i][m.start(3):].strip() if ext in PY else ""
            n = 0 if inline else len(_indented(mlines, i, len(m.group(1))))
            body = [inline] if inline else lines[i + 1:i + 1 + n]
            if inline or n:
                out.append((i, i + n, "\n".join(body), names))
        return out
    if ext in GO:
        for m in re.finditer(r"\bif\b[^{\n]*?\b([A-Za-z_]\w*)\s*!=\s*nil\s*\{", masked):
            end = _close(masked, m.end() - 1)
            if "err" in m.group(1).lower() and end != -1:
                out.append((line_at(m.start()), line_at(end), code[m.end():end], [m.group(1)]))
        return out
    for m in re.finditer(r"(?<![.\w$])catch\b\s*(?:\(([^)]*)\)|([^{};()\n]*))\s*\{", masked):
        param = (m.group(1) or m.group(2) or "").strip()
        before = masked[masked.rfind("\n", 0, m.start()) + 1:m.start()]
        types = re.findall(r"\\?[A-Z][\w\\.]*", param)
        if re.search(r"\bon\s+\w+\s*$", before) or (
                types and not any(re.split(r"[\\.]", t)[-1] in BROAD for t in types)):
            continue  # Dart "on FormatException catch", Java "catch (IOException e)"
        end = _close(masked, m.end() - 1)
        if end != -1:
            out.append((line_at(m.start()), line_at(end), code[m.end():end],
                        _vars(param) or ["error"]))
    promise = re.compile(r"\.catch\(\s*(?:async\s+)?(?:\(\s*([\w$]*)[^)]*\)\s*=>|([\w$]+)\s*=>|"
                         r"function\s*[\w$]*\s*\(\s*([\w$]*)[^)]*\))\s*")
    for m in promise.finditer(masked):
        names = [n for n in m.groups() if n]
        if masked[m.end():m.end() + 1] == "{":
            end = _close(masked, m.end())
            body = code[m.end() + 1:end]
        else:
            end = _close(masked, m.start() + len(".catch"))
            body = "return " + code[m.end():end]
        if end != -1:
            out.append((line_at(m.start()), line_at(end), body, names))
    return out


def findings(path, new_text, old_text=""):
    """[(line, reason)] for silent fallbacks that new_text adds over old_text."""
    ext = ext_of(path)
    if ext not in PY | RB | GO | BRACE or SKIP_PATH.search(path.replace("\\", "/")):
        return []
    raw = new_text.split("\n")
    if ".min." in path or max(map(len, raw)) > 3000:
        return []  # minified or generated code: not written by hand, and slow to scan
    sig = lambda lines, a, b: " ".join(" ".join(lines[a:b + 1]).split())
    old_raw = old_text.split("\n")
    old = Counter(sig(old_raw, a, b) for a, b, _, _ in catch_blocks(old_text, ext))
    code, masked = (t.split("\n") for t in code_only(new_text, ext))
    out = []
    for a, b, body, names in catch_blocks(new_text, ext):
        why = verdict(body, names)
        key = sig(raw, a, b)
        if not why or "nofallback:ok" in sig(raw, max(a - 1, 0), b):
            continue
        if CLEANUP.search(" ".join(code[max(a - 2, 0):a + 1])):
            continue
        if old[key]:
            old[key] -= 1
            continue
        out.append((a, raw[a].strip()[:120], why))
    old_lines = {l.strip() for l in old_raw}
    for i, line in enumerate(raw):
        if line.strip() in old_lines or "nofallback:ok" in line:
            continue
        for why, rx in LINE_RULES:
            if rx.search(line):
                text = line.strip()
                if why == SECRET_DEFAULT:  # never repeat the secret itself
                    text = re.sub(r"(['\"`])[^'\"`]+\1", r"\1***\1", text)
                out.append((i, text[:120], why))
        for why, exts, rx in CODE_RULES:
            if ext in exts and i < len(masked) and rx.search(masked[i]):
                out.append((i, line.strip()[:120], why))
    return [(text, why) for _, text, why in sorted(out)]


def read(path):
    try:
        if os.path.isfile(path) and os.path.getsize(path) < 2_000_000:
            with open(path, encoding="utf-8", errors="ignore") as f:
                return f.read()
    except OSError:
        pass
    return ""


def check(payload):
    tool = payload.get("tool_name")
    ti = payload.get("tool_input") or {}
    path = ti.get("file_path") or ""
    if path and not os.path.isabs(path):
        path = os.path.join(payload.get("cwd") or "", path)
    if tool == "Write":
        return findings(path, ti.get("content") or "", read(path))
    if tool == "Edit":
        return findings(path, ti.get("new_string") or "", ti.get("old_string") or "")
    if tool == "MultiEdit":
        return [h for e in ti.get("edits") or []
                for h in findings(path, e.get("new_string") or "", e.get("old_string") or "")]
    return []


def report(hits, where=""):
    shown = ["  %s%s   <- %s" % (where, text, why) for text, why in hits[:8]]
    if len(hits) > 8:
        shown.append("  ... and %d more" % (len(hits) - 8))
    return "\n".join(shown)


def deny(hits, path):
    reason = (
        "nofallback blocked this edit: it hides errors instead of letting them show.\n"
        + report(hits) + "\n\n"
        "Rewrite it so a failure is visible. Let the error propagate (drop the try/catch), "
        "or catch only the specific error you expect and handle it: log it, re-raise it, "
        "retry, or return an error the caller must deal with. Do not just delete error "
        "handling the program needs to keep running: keep the catch and make it log. Never return fake, sample or "
        "default data when something fails, and never hardcode a fallback for a secret: "
        "fail when it is missing. If a fallback is truly the right behaviour here, log it, "
        "tell the user in your summary, and add 'nofallback:ok <reason>' on that line."
    )
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
        "systemMessage": "nofallback: blocked %d silent fallback(s) in %s, Claude will rewrite it"
                         % (len(hits), os.path.basename(path) or "an edit"),
    }


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8",
                          errors="ignore").stdout


def staged():
    """git pre-commit mode: compare each staged file with HEAD. Returns exit code."""
    msgs = []
    for path in git("diff", "--cached", "--name-only", "--diff-filter=AMR", "-z").split("\0"):
        if path:
            hits = findings(path, git("show", ":" + path), git("show", "HEAD:" + path))
            if hits:
                msgs.append(report(hits, path + ": "))
    if msgs:
        print("nofallback: these staged changes hide errors:\n" + "\n".join(msgs)
              + "\nLet the errors show, or add 'nofallback:ok <reason>' to a line that must stay.",
              file=sys.stderr)
        return 1
    return 0


def main():
    if "--policy" in sys.argv:
        print(POLICY)
        return 0
    if "--staged" in sys.argv:
        sys.stderr.reconfigure(errors="replace")  # Windows consoles can't print every character
        return staged()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        if not raw.strip():
            return 0
        payload = json.loads(raw)
        hits = check(payload)
        if hits:
            print(json.dumps(deny(hits, (payload.get("tool_input") or {}).get("file_path", ""))))
    except Exception as exc:  # nofallback:ok a bug here must never block every edit
        print("nofallback error (allowed the edit): %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
