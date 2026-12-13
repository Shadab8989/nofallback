import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "hooks", "nofallback.py")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))

import nofallback as nf  # noqa: E402

SWALLOW, MADE_UP = nf.SWALLOW, nf.MADE_UP


def reasons(path, new, old=""):
    return [why for _, why in nf.findings(path, new, old)]


def edit(path, old, new):
    return nf.check({"tool_name": "Edit",
                     "tool_input": {"file_path": path, "old_string": old, "new_string": new}})


# --- silent fallbacks that must be caught ------------------------------------------

@pytest.mark.parametrize("path,code,why", [
    ("a.py", "try:\n    x = load()\nexcept Exception:\n    pass\n", SWALLOW),
    ("a.py", "try:\n    x = load()\nexcept:\n    pass\n", SWALLOW),
    ("a.py", "try:\n    run()\nexcept BaseException:\n    continue\n", SWALLOW),
    ("a.py", "try:\n    x = load()\nexcept Exception: pass\n", SWALLOW),
    ("a.py", "try:\n    x = load()\nexcept (ValueError, Exception) as e:\n    ...\n", SWALLOW),
    ("a.py", "def f():\n    try:\n        return load()\n    except Exception:\n        return []\n", MADE_UP),
    ("a.py", "try:\n    users = api()\nexcept Exception:\n    users = None\n", MADE_UP),
    ("a.py", "try:\n    return api()\nexcept Exception:\n    return {\n        'items': [],\n        'total': 0,\n    }\n", MADE_UP),
    ("a.py", "try:\n    return api()\nexcept Exception:\n    return cached_value  # stale is fine\n", MADE_UP),
    ("a.ts", "try {\n  data = await api()\n} catch (e) {\n  return []\n}\n", MADE_UP),
    ("a.ts", "try {\n  data = await api()\n} catch {\n}\n", SWALLOW),
    ("a.ts", "try { save() } catch (e: unknown) { /* ignore */ }\n", SWALLOW),
    ("a.js", "fetchUsers().catch(() => [])\n", MADE_UP),
    ("a.js", "fetchUsers().catch(() => null)\n", MADE_UP),
    ("a.js", "fetchUsers().catch(() => {})\n", SWALLOW),
    ("a.js", "fetchUsers().catch(() => ({}))\n", MADE_UP),
    ("a.js", "fetchUsers().catch(function (e) { return [] })\n", MADE_UP),
    ("a.java", "try { run(); } catch (Exception e) { }\n", SWALLOW),
    ("a.java", "try { return load(); } catch (Throwable t) { return null; }\n", MADE_UP),
    ("a.cs", "try { Run(); } catch { }\n", SWALLOW),
    ("a.cs", "try { return Load(); } catch (Exception) { return 0; }\n", MADE_UP),
    ("a.php", "try { $u = find($id); } catch (\\Exception $e) { $u = null; }\n", MADE_UP),
    ("a.php", "try { send(); } catch (Throwable $e) {}\n", SWALLOW),
    ("a.kt", "val n = try { parse(s) } catch (e: Exception) { null }\n", MADE_UP),
    ("a.swift", "do { try run() } catch { return nil }\n", MADE_UP),
    ("a.dart", "try { run(); } catch (e) { }\n", SWALLOW),
    ("a.go", "v, err := load()\nif err != nil {\n\treturn nil\n}\n", MADE_UP),
    ("a.go", "for _, f := range files {\n\tif _, err := os.Stat(f); err != nil {\n\t\tcontinue\n\t}\n}\n", SWALLOW),
    ("a.rb", "begin\n  run\nrescue => e\n  nil\nend\n", MADE_UP),
    ("a.rb", "begin\n  run\nrescue StandardError\nend\nputs 1\n", None),
])
def test_catch_all_blocks(path, code, why):
    assert reasons(path, code) == ([why] if why else [])


@pytest.mark.parametrize("path,line,why", [
    ("a.py", "with suppress(Exception):\n    run()\n", SWALLOW),
    ("a.js", "load().catch(noop)\n", SWALLOW),
    ("a.rb", "n = Integer(s) rescue nil\n", MADE_UP),
    ("a.php", "$body = @file_get_contents($url);\n", "suppresses the error with @"),
    ("a.php", "$v = @$row['name'];\n", "suppresses the error with @"),
    ("a.py", "# Fallback to mock data if the API is down\nrows = api()\n", "falls back to fake data"),
    ("a.ts", "// use dummy data for now\nconst rows = await api()\n", "falls back to fake data"),
    ("a.py", "rows = fetch_rows() or SAMPLE_ROWS\n", "falls back to fake data"),
    ("a.ts", "const users = (await getUsers()) ?? mockUsers\n", "falls back to fake data"),
    ("a.py", "key = os.environ.get('OPENAI_API_KEY', 'sk-test-123')\n", "hardcoded fallback for a secret"),
    ("a.py", "pw = os.getenv(\"DB_PASSWORD\") or \"postgres\"\n", "hardcoded fallback for a secret"),
    ("a.ts", "const secret = process.env.JWT_SECRET || 'secret'\n", "hardcoded fallback for a secret"),
    ("a.js", "const url = process.env['DATABASE_URL'] ?? 'postgres://localhost/app'\n", "hardcoded fallback for a secret"),
    ("a.php", "'key' => env('STRIPE_SECRET', 'sk_test_123'),\n", "hardcoded fallback for a secret"),
    ("a.rb", "token = ENV.fetch('GITHUB_TOKEN', 'abc123')\n", "hardcoded fallback for a secret"),
])
def test_line_rules(path, line, why):
    assert reasons(path, line) == [why]


def test_readme_example():
    code = ("def get_user(user_id):\n"
            "    try:\n"
            "        return api.fetch_user(user_id)\n"
            "    except Exception:\n"
            "        # Fallback to mock data if the API fails\n"
            "        return {\"id\": user_id, \"name\": \"John Doe\"}\n")
    assert reasons("app.py", code) == [MADE_UP, "falls back to fake data"]


# --- real error handling that must pass ----------------------------------------------

@pytest.mark.parametrize("path,code", [
    # catching one specific error is handling it
    ("a.py", "try:\n    import ujson as json\nexcept ImportError:\n    json = None\n"),
    ("a.py", "try:\n    return d[k]\nexcept KeyError:\n    return default\n"),
    ("a.py", "try:\n    loc = setlocale(x)\nexcept Error:\n    pass\n"),
    ("a.java", "try { n = parse(s); } catch (NumberFormatException e) { n = 0; }\n"),
    ("a.php", "try { $u = find($id); } catch (ModelNotFoundException $e) { $u = null; }\n"),
    ("a.dart", "try { run(); } on FormatException catch (e) { }\n"),
    ("a.swift", "do { try run() } catch let error as DecodingError { return nil }\n"),
    ("a.rb", "begin\n  find(id)\nrescue ActiveRecord::RecordNotFound\n  nil\nend\n"),
    # reported, re-raised, retried or used
    ("a.py", "try:\n    x = load()\nexcept Exception as e:\n    logger.warning('load failed: %s', e)\n    raise\n"),
    ("a.py", "try:\n    x = load()\nexcept Exception:\n    log.exception('load failed')\n    x = None\n"),
    ("a.py", "try:\n    x = load()\nexcept Exception as e:\n    return {'error': str(e)}\n"),
    ("a.py", "try:\n    x = load()\nexcept Exception:\n    raise LoadError('could not load')\n"),
    ("a.py", "try:\n    x = load()\nexcept Exception:\n    return {'status': 'failed'}\n"),
    ("a.ts", "try {\n  data = await api()\n} catch (e) {\n  console.error(e)\n  return []\n}\n"),
    ("a.ts", "try { save() } catch (err) { throw new SaveError(err) }\n"),
    ("a.ts", "try { save() } catch (e) { setError(e) }\n"),
    ("a.ts", "try { save() } catch { setLoading(false) }\n"),
    ("a.js", "fetchUsers().catch((e) => console.error(e))\n"),
    ("a.js", "fetchUsers().catch(handleError)\n"),
    ("a.go", "v, err := load()\nif err != nil {\n\treturn nil, err\n}\n"),
    ("a.go", "v, err := load()\nif err != nil {\n\treturn nil, fmt.Errorf(\"load: %w\", err)\n}\n"),
    ("a.go", "if err != nil {\n\tlog.Fatal(err)\n}\n"),
    ("a.rb", "begin\n  run\nrescue => e\n  retry if (tries += 1) < 3\nend\n"),
    # best-effort cleanup may ignore its own failure
    ("a.js", "await fs.promises.unlink(tmp).catch(() => {})\n"),
    ("a.py", "try:\n    os.remove(tmp)\nexcept Exception:\n    pass\n"),
    ("a.ts", "try {\n  socket.close()\n} catch {}\n"),
    # not a fallback at all
    ("a.py", "def f():\n    \"\"\"Example:\n    try:\n        x()\n    except Exception:\n        pass\n    \"\"\"\n"),
    ("a.py", "msg = 'except Exception: pass'\n"),
    ("a.py", "port = int(os.environ.get('PORT', '8000'))\n"),
    ("a.py", "pw = os.environ.get('DB_PASSWORD', '')\n"),
    ("a.ts", "const env = process.env.NODE_ENV || 'development'\n"),
    ("a.php", "'password' => env('DB_PASSWORD', ''),\n"),
    ("a.php", "$email = 'support@example.com';\n"),
    ("a.php", "/** @param string $name */\nfunction f($name) {}\n"),
    ("a.ts", "<img src={user.avatar || placeholderImage} />\n"),
    ("a.ts", "const q = useQuery({ queryKey, placeholderData: keepPreviousData })\n"),
    ("a.py", "rate = config.rate or default_rate\n"),
    ("a.py", "users = MOCK_USERS\n"),
    # an edit that is incomplete: the catch body is not in this edit
    ("a.ts", "try {\n  await save()\n} catch (e) {\n"),
    ("a.py", "try:\n    save()\nexcept Exception:\n"),
])
def test_allowed(path, code):
    assert reasons(path, code) == []


@pytest.mark.parametrize("path", [
    "tests/test_api.py", "src/test_api.py", "api_test.go", "src/__tests__/api.ts",
    "api.test.ts", "api.spec.js", "spec/api_spec.rb", "src/UserServiceTest.java",
    "conftest.py", "fixtures/users.py", "database/seeders/UserSeeder.php",
    "examples/demo.py", "resources/views/home.blade.php", "README.md", "app.css",
])
def test_skipped_files(path):
    assert reasons(path, "try:\n  x()\nexcept Exception:\n  pass\n// use mock data\n") == []


def test_marker_keeps_a_line():
    code = "try:\n    x = load()\nexcept Exception:  # nofallback:ok optional plugin\n    pass\n"
    assert reasons("a.py", code) == []
    code = "try:\n    x = load()\nexcept Exception:\n    # nofallback:ok cache miss is fine here\n    x = None\n"
    assert reasons("a.py", code) == []
    assert reasons("a.ts", "const k = process.env.API_KEY || 'x' // nofallback:ok\n") == []


def test_existing_fallback_is_not_flagged():
    block = "try:\n    x = load()\nexcept Exception:\n    pass\n"
    assert edit("a.py", block, block + "y = 1\n") == []
    assert edit("a.py", "y = 1\n", block) != []


def test_one_new_copy_of_an_existing_block_is_flagged():
    block = "try:\n    x = load()\nexcept Exception:\n    pass\n"
    assert len(nf.findings("a.py", block + block, block)) == 1


def test_write_over_existing_file(tmp_path):
    f = tmp_path / "svc.py"
    old = "try:\n    x = load()\nexcept Exception:\n    pass\n"
    f.write_text(old)
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(f), "content": old + "z = 2\n"}}
    assert nf.check(payload) == []
    payload["tool_input"]["content"] = old + "try:\n    y()\nexcept Exception:\n    y = []\n"
    assert [w for _, w in nf.check(payload)] == [MADE_UP]


def test_multiedit_checks_every_edit():
    payload = {"tool_name": "MultiEdit", "tool_input": {"file_path": "a.js", "edits": [
        {"old_string": "a()", "new_string": "a().catch(() => null)"},
        {"old_string": "b()", "new_string": "b()"},
        {"old_string": "c()", "new_string": "c().catch(() => {})"},
    ]}}
    assert [w for _, w in nf.check(payload)] == [MADE_UP, SWALLOW]


def test_relative_path_uses_cwd():
    payload = {"tool_name": "Edit", "cwd": "/repo", "tool_input": {
        "file_path": "tests/test_x.py", "old_string": "", "new_string": "try:\n x()\nexcept:\n pass\n"}}
    assert nf.check(payload) == []


def test_other_tools_ignored():
    assert nf.check({"tool_name": "Bash", "tool_input": {"command": "echo hi"}}) == []


# --- the hook as Claude Code runs it ------------------------------------------------

def run(stdin, *args):
    return subprocess.run([sys.executable, SCRIPT, *args], input=stdin.encode("utf-8"),
                          capture_output=True)


def test_hook_denies_with_reason():
    payload = {"tool_name": "Edit", "tool_input": {
        "file_path": "/repo/app.py", "old_string": "x = load()",
        "new_string": "try:\n    x = load()\nexcept Exception:\n    x = []"}}
    r = run(json.dumps(payload))
    assert r.returncode == 0
    out = json.loads(r.stdout)
    hso = out["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny"
    assert "except Exception:" in hso["permissionDecisionReason"]
    assert "nofallback:ok" in hso["permissionDecisionReason"]
    assert "app.py" in out["systemMessage"]


def test_hook_is_silent_on_clean_edit():
    payload = {"tool_name": "Edit", "tool_input": {
        "file_path": "/repo/app.py", "old_string": "a", "new_string": "x = load()"}}
    r = run(json.dumps(payload))
    assert r.returncode == 0 and r.stdout == b""


def test_hook_fails_open_on_bad_input():
    r = run("{not json")
    assert r.returncode == 0 and r.stdout == b"" and b"allowed the edit" in r.stderr


def test_hook_ignores_empty_stdin():
    r = run("")
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""


def test_policy_text():
    r = run("", "--policy")
    assert r.returncode == 0 and b"nofallback is on" in r.stdout


def test_hook_handles_non_ascii():
    payload = {"tool_name": "Write", "tool_input": {
        "file_path": "/repo/app.ts", "content": "// café ✓\ntry { a() } catch { }\n"}}
    r = run(json.dumps(payload, ensure_ascii=False))
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# --- git pre-commit mode ------------------------------------------------------------

def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "app.py").write_text("try:\n    x = load()\nexcept Exception:\n    pass\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def staged(repo):
    return subprocess.run([sys.executable, SCRIPT, "--staged"], cwd=repo, capture_output=True)


def test_staged_blocks_new_fallback(repo):
    (repo / "svc.ts").write_text("export const get = () => api().catch(() => [])\n")
    git(repo, "add", ".")
    r = staged(repo)
    assert r.returncode == 1 and b"svc.ts" in r.stderr


def test_staged_ignores_fallback_already_committed(repo):
    with open(repo / "app.py", "a") as f:
        f.write("y = 2\n")
    git(repo, "add", ".")
    assert staged(repo).returncode == 0


def test_staged_non_ascii_does_not_crash(repo):
    (repo / "x.py").write_text("# café ✓\ntry:\n    a()\nexcept:\n    pass\n", encoding="utf-8")
    git(repo, "add", ".")
    r = staged(repo)
    assert r.returncode == 1 and b"except:" in r.stderr


# --- helpers ------------------------------------------------------------------------

def test_mask_keeps_positions():
    text = "a = 'x # y' # real\nb = \"\"\"doc\nexcept Exception:\n\"\"\"\n"
    code, masked = nf.code_only(text, "py")
    assert len(code) == len(masked) == len(text)
    assert "real" not in code and "x # y" in code
    assert "except" not in masked


def test_windows_line_endings():
    py = "try:\r\n    x = load()\r\nexcept Exception:\r\n    pass\r\n"
    assert reasons("a.py", py) == [SWALLOW]
    assert reasons("a.rb", "n = Integer(s) rescue nil\r\n") == [MADE_UP]
    assert reasons("a.ts", "try {\r\n  a()\r\n} catch {\r\n}\r\n") == [SWALLOW]


def test_secret_value_is_never_repeated():
    hits = nf.findings("a.py", "key = os.environ.get('OPENAI_API_KEY', 'sk-live-abc123')\n")
    assert hits and "sk-live-abc123" not in hits[0][0] and "'***'" in hits[0][0]


def test_minified_and_generated_files_skipped():
    line = "function a(b){try{return c(b)}catch(e){return null}}" * 100
    assert reasons("app.js", line + "\n") == []
    assert reasons("vendor.min.js", "try { a() } catch { }\n") == []


def test_big_file_stays_fast():
    import time
    code = "\n".join("function a%d(b) {\n  try { return c(b) } catch (e) { return null }\n}" % i
                     for i in range(5000))
    unclosed = "try { a() } catch (e) {\n" * 2000
    start = time.time()
    assert len(nf.findings("app.js", code)) == 5000
    nf.findings("app.ts", unclosed)
    assert time.time() - start < 5
