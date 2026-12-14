# nofallback

**Fail loud.** Stops AI from hiding errors in your code.

You ask your agent to fetch a user. It writes:

```python
def get_user(user_id):
    try:
        return api.fetch_user(user_id)
    except Exception:
        # Fallback to mock data if the API fails
        return {"id": user_id, "name": "John Doe"}
```

The API is down, your app shows "John Doe", the logs are clean, and you find out a week later.

nofallback is a Claude Code hook that catches this **before** it reaches your file. Claude gets a short note, rewrites the code so the failure shows, and moves on.

Why a hook and not a rule in `CLAUDE.md`? Because people have tried the rule. Threads like ["Fallbacks are killing me"](https://www.reddit.com/r/ClaudeCode/comments/1mt3yy3/fallbacks_are_killing_me/) (r/ClaudeCode), ["Please turn off Claude Code's insatiable need for fallback code"](https://www.reddit.com/r/ClaudeAI/comments/1jgtgc2/please_turn_off_claude_codes_insatiable_need_for/) (r/ClaudeAI) and ["Why do all AI models insist on creating fallback code?"](https://www.reddit.com/r/cursor/comments/1mioycf/why_do_all_ai_models_insist_on_creating_fallback/) (r/cursor) all say the same thing: the rule is in `CLAUDE.md`, and the agent still does it.

## Install

In Claude Code:

```
/plugin marketplace add Shadab8989/nofallback
/plugin install nofallback@nofallback
```

Or from a terminal:

```
claude plugin marketplace add Shadab8989/nofallback
claude plugin install nofallback@nofallback
```

Restart Claude Code. Needs **Python 3.9+** (`python3 --version` or `python --version`).

## What it blocks

| Silent fallback | Example | Why it hurts |
|---|---|---|
| Swallows the error | `except Exception: pass`, `catch (e) {}`, `.catch(() => {})`, `if err != nil { continue }` | The failure vanishes. Nothing in the logs. |
| Returns a made-up value | `except Exception: return []`, `.catch(() => null)`, `rescue nil`, `if err != nil { return nil }` | The caller can't tell "no data" from "broken". |
| Falls back to fake data | `# Fallback to mock data`, `users = fetch() or SAMPLE_USERS` | Demo data ships to production. |
| Hardcoded fallback for a secret | `os.getenv("API_KEY", "sk-test")`, `process.env.JWT_SECRET \|\| "secret"`, `env('STRIPE_SECRET', 'sk_test_x')` | Works on your laptop, breaks (or leaks) in prod. A missing key should stop the app. |
| PHP error suppression | `$body = @file_get_contents($url);` | The `@` hides the warning that says why it failed. |

Works in Python, JavaScript, TypeScript, PHP, Java, Kotlin, C#, Swift, Dart, Go and Ruby.

## What it leaves alone

- **Catching one specific error.** `except KeyError: return default`, `catch (NumberFormatException e)`, `rescue ActiveRecord::RecordNotFound`. That's handling it.
- **A catch that does something visible.** It logs, re-raises, retries, returns an error, or uses the error object.
- **Best-effort cleanup.** `unlink(tmp).catch(() => {})`, closing a socket.
- **Normal defaults.** `os.getenv("PORT", "8000")`, `process.env.NODE_ENV || "development"`, empty defaults like `env('DB_PASSWORD', '')`.
- **Code that was already there.** Only what the edit **adds** is checked.
- **Tests, mocks, fixtures, seeders, examples**, and non-code files.
- Any catch with `nofallback:ok` on its line, the line above, or in its body.

## When a fallback is the right call

Sometimes it is: a cache miss, an optional plugin, a "does this file exist" check. Then mark it with a reason:

```python
try:
    return cache.get(key)
except Exception:  # nofallback:ok the cache is optional, a miss only means a slower request
    return None
```

The reason stays in the code, so the next person knows it was a choice, not an accident.

## Using Cursor, Codex, Copilot or another tool?

Use it as a git pre-commit check. The script is pinned to release `v0.1.0`, so what runs on your machine never changes unless you download it again. It compares each staged file with your last commit:

```sh
curl -fsSL https://raw.githubusercontent.com/Shadab8989/nofallback/v0.1.0/hooks/nofallback.py -o .git/hooks/nofallback.py
cat > .git/hooks/pre-commit <<'EOF'
#!/bin/sh
for p in python3 python; do
  $p -c "" 2>/dev/null && exec $p .git/hooks/nofallback.py --staged
done
EOF
chmod +x .git/hooks/pre-commit
```

A commit that adds a silent fallback stops and lists it.

## How it works

- **Before every Write or Edit**, a `PreToolUse` hook finds the catch-all blocks the edit adds (`except Exception`, `catch (e)`, `.catch(...)`, `if err != nil`, `rescue`) and reads what their body does. Empty, or only a default value, means the error is hidden. It also scans added lines for fake-data and secret-default patterns. If it finds any, it blocks the edit and tells Claude which lines and why.
- **At session start**, it gives Claude the error-handling rules up front, so most fallbacks are never written and few edits get blocked.
- One Python file, standard library only, nothing to install. If the hook itself crashes, it allows the edit and prints a warning, so a bug never locks you out.

## Honest limits

- It reads patterns, not meaning. It catches the common shapes, not every way to hide an error.
- Human code trips it too, and some of that is on purpose. Measured with every line treated as new (the worst case):
  - Python 3.12's `Lib` folder with its installed packages (803,359 lines): 169 flags, about **1 per 5,000 lines**.
  - The npm CLI with its dependencies (208,195 lines, mostly JavaScript): 225 flags, about **1 per 1,000 lines**. Many were "does this file exist" checks like `stat(f).catch(() => false)`.
  - Every flag we checked by hand really was a catch-all that hid an error. Many were deliberate. That's what `nofallback:ok` is for.
  - Run it on your own code: `python scripts/false_positives.py <folder>`.
- A catch that calls any function with arguments counts as handled, so `catch (e) { setLoading(false) }` passes even though it drops the error. It prefers missing a case to blocking good code.
- It checks code written with Claude's Write and Edit tools. Code written through a shell command (`cat > file`, `Set-Content`) is not checked as it is written; the git pre-commit mode catches it when you commit.
- It only ever blocks. It never approves an action for you, never sends anything over the network, never changes your files, and adds nothing to your repo. A normal check takes under 0.1 seconds.
- Minified files (lines over 3,000 characters) are skipped.
- On Windows, Claude Code runs hooks through Git Bash (it comes with Git for Windows). The hook tries `python3`, then `python`.

## Tests

```
pip install pytest
pytest -q
```

122 tests: every rule in every language, the real error handling it must leave alone, old vs new code, the hook's JSON output, and real git repos for the pre-commit mode. CI runs them on Linux and Windows, Python 3.9 to 3.14.

## Contributing

Found a fallback it misses, or good code it blocks? Open an issue with the snippet and the language.

## License

MIT
