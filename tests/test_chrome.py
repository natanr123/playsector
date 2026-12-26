"""End-to-end tests with a real, headless Chrome (or Edge/Chromium)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from conftest import CLI, SCRIPT

pytestmark = pytest.mark.chrome


def fingerprint(state: dict[str, Any]) -> str:
    cookies = sorted((c["name"], c["value"], c["domain"], c["path"], c["sameSite"]) for c in state["cookies"])
    origins = sorted(
        (o["origin"], sorted((i["name"], i["value"]) for i in o["localStorage"])) for o in state["origins"]
    )
    return hashlib.sha256(json.dumps([cookies, origins]).encode()).hexdigest()


def assert_no_values(result: Any) -> None:
    """Command output may name cookies and keys, never their values."""
    text = json.dumps(result)
    for value in ("cookie-secret-value", "local-storage-secret"):
        assert value not in text


def visit(cli: CLI, name: str, url: str) -> None:
    """Open the page in the session and give its script a moment to store data."""
    cli("open", name, url)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if cli("inspect", name)["cookies"] >= 2:
            return
        time.sleep(0.2)
    raise AssertionError("the page did not set its cookies")


def test_lifecycle_and_storage_state(cli: CLI, home: Path, site: str, tmp_path: Path) -> None:
    listing = cli("list")
    assert listing["home"] == str(home) and listing["sessions"] == []
    assert not home.exists(), "listing must not create the store"

    created = cli("create", "app-admin", "--purpose", "local app, admin", "--headless")
    assert created["created"] == "app-admin"

    opened = cli("open", "app-admin", f"{site}/?token=SECRET#frag")
    assert opened["status"] == "running"
    assert opened["reused"] is False
    assert opened["endpoint"].startswith("http://127.0.0.1:")
    assert "SECRET" not in json.dumps(opened)
    version = json.loads(urllib.request.urlopen(opened["endpoint"] + "/json/version", timeout=5).read())
    assert "Chrome" in version["Browser"] or "Edg" in version["Browser"]

    if os.name != "nt":
        session = home / "sessions" / "app-admin"
        for path in (home, home / "sessions", session, session / "profile"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o700, path
        for path in (session / "session.json", session / "runtime.json", session / "chrome.log"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path

    again = cli("open", "app-admin", f"{site}/")
    assert again["reused"] is True
    assert again["endpoint"] == opened["endpoint"]
    visit(cli, "app-admin", f"{site}/")

    overview = cli("inspect", "app-admin")
    assert_no_values(overview)
    assert {"sid", "pref"} <= set(overview["domains"][0]["names"])

    exported = cli("export-state", "app-admin", "--origin", site)
    assert exported["cookies"] == 2
    assert exported["origins"] == [{"origin": site, "localStorage_keys": 2}]
    assert_no_values(exported)
    state_file = Path(exported["path"])
    if os.name != "nt":
        assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    state = json.loads(state_file.read_text())
    assert {c["name"] for c in state["cookies"]} == {"sid", "pref"}
    assert {i["name"] for i in state["origins"][0]["localStorage"]} == {"auth_token", "theme"}

    cli("create", "app-copy", "--headless")
    cli("open", "app-copy")
    imported = cli("import-state", "app-copy", str(state_file))
    assert imported["cookies"] == 2
    assert_no_values(imported)
    copy_file = tmp_path / "copy.json"
    cli("export-state", "app-copy", "--origin", site, "--out", str(copy_file))
    assert fingerprint(json.loads(copy_file.read_text())) == fingerprint(state)

    tabs_before = cli("status", "app-admin")["tabs"]
    cli("export-state", "app-admin", "--origin", "https://example.com", "--out", str(tmp_path / "other.json"))
    assert cli("status", "app-admin")["tabs"] == tabs_before, "export must not leave tabs behind"

    stopped = cli("stop", "app-admin")
    assert stopped["results"][0]["stopped"] is True
    assert cli("status", "app-admin")["status"] == "stopped"
    assert cli("stop", "app-admin")["results"][0]["stopped"] is False

    reopened = cli("open", "app-admin")
    assert reopened["reused"] is False
    # The page has not run again, so what is left comes from disk: `sid`, which lasts a day.
    # `pref` has no expiry, so it ended with the browser.
    assert cli("inspect", "app-admin")["domains"][0]["names"] == ["sid"], "sign-ins must survive a restart"

    assert "Stop it first" in cli.fails("remove", "app-admin", "--yes")
    cli("stop", "--all")
    assert "--yes" in cli.fails("remove", "app-admin")
    cli("remove", "app-admin", "--yes")
    assert [s["session"] for s in cli("list")["sessions"]] == ["app-copy"]


def test_pinned_port_replace_and_conflicts(cli: CLI) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    cli("create", "alice", "--headless", "--port", port)
    cli("create", "bob", "--headless")
    assert cli("open", "alice")["endpoint"] == f"http://127.0.0.1:{port}"
    assert cli("status", "alice")["pinned_port"] == int(port)

    assert "used by session 'alice'" in cli.fails("open", "bob", "--port", port)
    replaced = cli("open", "bob", "--port", port, "--replace")
    assert replaced["endpoint"] == f"http://127.0.0.1:{port}"
    assert "stopped alice" in replaced["warnings"][0]
    assert cli("status", "alice")["status"] == "stopped"
    assert "Stop it first to move it" in cli.fails("open", "bob", "--port", "1999")

    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen(1)
        taken = str(squatter.getsockname()[1])
        assert "another program" in cli.fails("open", "alice", "--port", taken)


def test_concurrent_opens_start_one_browser(cli: CLI, home: Path) -> None:
    cli("create", "shared", "--headless")
    env = {**os.environ, "PLAYSECTOR_HOME": str(home)}
    script = Path(__file__).resolve().parents[1] / "skills" / "playsector" / "scripts" / "sessions.py"
    runs = [
        subprocess.Popen([sys.executable, str(script), "open", "shared"], stdout=subprocess.PIPE, env=env, text=True)
        for _ in range(3)
    ]
    results = [json.loads(run.communicate(timeout=120)[0]) for run in runs]
    assert len({r["endpoint"] for r in results}) == 1
    assert sorted(r["reused"] for r in results) == [False, True, True]


def test_profile_held_by_another_browser(cli: CLI, home: Path, sessions: ModuleType) -> None:
    cli("create", "manual", "--headless")
    executable = sessions.find_browser(None, None)[1]
    profile = home / "sessions" / "manual" / "profile"
    other = subprocess.Popen(
        [str(executable), f"--user-data-dir={profile}", "--headless=new", "--no-first-run", "about:blank"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while cli("status", "manual")["status"] != "busy":
            assert time.monotonic() < deadline, "the hand-started browser never took the profile"
            time.sleep(0.2)
        assert "without a DevTools endpoint" in cli.fails("open", "manual")
        assert "did not start" in cli.fails("stop", "manual")
        assert "is running" in cli.fails("remove", "manual", "--yes")
    finally:
        other.terminate()
        other.wait(20)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_export_refuses_unignored_path_in_repo(cli: CLI, site: str, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "playwright" / ".auth").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    cli("create", "tester", "--headless")
    visit(cli, "tester", f"{site}/")
    target = repo / "playwright" / ".auth" / "tester.json"
    error = cli.fails("export-state", "tester", "--origin", site, "--out", str(target))
    assert "not ignored by git" in error
    assert not target.exists()
    (repo / ".gitignore").write_text("playwright/.auth/\n")
    assert cli("export-state", "tester", "--origin", site, "--out", str(target))["cookies"] == 2
    assert "exists" in cli.fails("export-state", "tester", "--origin", site, "--out", str(target))


def test_doctor(cli: CLI) -> None:
    cli("create", "checked", "--headless")
    report = cli("doctor")
    assert report["result"] in ("ok", "warn")
    assert {c["check"] for c in report["checks"]} >= {"python", "browser", "session folder"}
    assert report["sessions"][0]["session"] == "checked"


def test_playwright_attaches_and_loads_exported_state(cli: CLI, site: str, tmp_path: Path) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    cli("create", "pw", "--headless")
    visit(cli, "pw", f"{site}/")
    endpoint = cli("status", "pw")["endpoint"]
    state_file = tmp_path / "pw.json"
    cli("export-state", "pw", "--origin", site, "--out", str(state_file))

    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(endpoint)
        assert len(browser.contexts) == 1, "attach must expose the profile's own context"
        context = browser.contexts[0]
        assert {c["name"] for c in context.cookies(site)} == {"sid", "pref"}
        page = context.new_page()
        page.goto(f"{site}/")
        assert page.evaluate("localStorage.getItem('auth_token')") == "local-storage-secret"
        page.close()

        fresh = browser.new_context(storage_state=str(state_file))
        assert {c["name"] for c in fresh.cookies(site)} == {"sid", "pref"}
        blank = fresh.new_page()
        blank.route("**/*", lambda route: route.fulfill(body="<html></html>", content_type="text/html"))
        blank.goto(f"{site}/")  # served blank, so only the loaded state can provide the values
        assert blank.evaluate("localStorage.getItem('auth_token')") == "local-storage-secret"
        fresh.close()
        browser.close()

    assert cli("status", "pw")["status"] == "running", "closing a CDP connection must not stop the session"


#: As people have them: characters that shells, dotenv files and JavaScript treat specially.
PASSWORD = "pä#s 'w\"o`$rd\\ €"

SIGN_IN_PAGE = """<!doctype html><title>sign in</title>
<form method="post" action="{path}"><input name="username" value="shop"><input name="password" type="password">
<input name="decoy" type="password" style="display:none"><button disabled>Log in</button></form>
<script>
const field = document.querySelector("[name=password]"), button = document.querySelector("button");
field.addEventListener("input", () => setTimeout(() => button.disabled = !field.value, 100));
</script>"""
PAGES = {
    "/login": SIGN_IN_PAGE.format(path="/login"),
    "/rejects": SIGN_IN_PAGE.format(path="/rejects").replace("<form", "<form onsubmit='return false'"),
    "/two": "<input type=password id=old><input type=password id=new>",
    "/shadow": "<div></div><script>document.querySelector('div').attachShadow({mode: 'open'}).innerHTML = "
    "`<form method=post action=/login><input name=password type=password></form>`</script>",
    "/home": "signed in",
}


@pytest.fixture
def login_site() -> Iterator[tuple[str, list[str]]]:
    """A site with sign-in pages. Returns its origin and the passwords it was sent."""
    received: list[str] = []

    class Login(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGES.get(self.path, "").encode())

        def do_POST(self) -> None:
            form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            received.extend(form["password"])
            self.send_response(303)
            self.send_header("Location", "/home")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Login)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", received
    server.shutdown()
    server.server_close()


def test_submit_password(cli: CLI, login_site: tuple[str, list[str]]) -> None:
    site, received = login_site
    cli("create", "shop", "--headless")
    for page in ("/login", "/shadow"):
        cli("open", "shop", site + page)
        done = cli("submit-password", "shop", "--origin", site, stdin=PASSWORD + "\n")
        assert (done["submitted"], done["still_in_page"]) == (True, False)
        assert done["tabs"][0]["url"] == f"{site}/home"
        assert received == [PASSWORD]
        assert PASSWORD not in json.dumps(done, ensure_ascii=False)
        received.clear()
    # The site keeps the page, as with a wrong password or a CAPTCHA. The agent has to know, because
    # the next snapshot of its driver would show the password.
    cli("open", "shop", f"{site}/rejects")
    kept = cli("submit-password", "shop", "--origin", site, "--timeout", "3", stdin=PASSWORD)
    assert (kept["submitted"], kept["still_in_page"]) == (True, True)
    assert "screenshot" in kept["next"]


def test_a_password_goes_only_where_it_belongs(cli: CLI, login_site: tuple[str, list[str]]) -> None:
    site, received = login_site
    cli("create", "shop", "--headless")

    def refused(*args: str) -> str:
        message = cli.fails("submit-password", "shop", "--timeout", "1", *args, stdin=PASSWORD)
        assert PASSWORD not in message
        return message

    assert "not running" in refused("--origin", site)
    cli("open", "shop", f"{site}/two")
    assert "no tab of shop is on https://shop.test" in refused("--origin", "https://shop.test")
    assert "no tab of shop is on http://localhost:" in refused("--origin", site.replace("127.0.0.1", "localhost"))
    assert "2 visible fields match" in refused("--origin", site)
    assert "no visible field matches 'input[name=pin]'" in refused("--origin", site, "--field", "input[name=pin]")
    assert "is not a CSS selector" in refused("--origin", site, "--field", "input[")
    assert cli("submit-password", "shop", "--origin", site, "--field", "#new", "--timeout", "1", stdin=PASSWORD)
    assert received == []


LOAD = """\
import importlib.util, socket, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("playsector_sessions", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
session = module.Store(Path(sys.argv[2])).get(sys.argv[3])
"""


def run_helper(code: str, home: Path, name: str, *args: str) -> list[str]:
    """Run code against the helper's own functions, with the session as `session`, and return what it
    prints. It runs in a process that exits as a command does, so a browser it starts is not a child
    of this test."""
    command = [sys.executable, "-B", "-c", LOAD + code, str(SCRIPT), str(home), name, *args]
    done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def start_signin(home: Path, name: str, url: str = "about:blank") -> int:
    """`signin` needs a display, so start its browser headless."""
    return int(
        run_helper("print(module.launch_signin(session, sys.argv[4], [], 60, headless=True))", home, name, url)[0]
    )


TAKEN = """\
squatter = socket.socket()
squatter.bind(("127.0.0.1", 0))
squatter.listen(1)
taken = squatter.getsockname()[1]
try:
    module.launch(session, taken, True, "about:blank", [], 60)
except module.UserError as error:
    print(error)
print(session.profile_in_use())
find, first = module.free_port, [taken]
module.free_port = lambda: first.pop() if first else find()
print(module.launch(session, 0, True, "about:blank", [], 60).port not in (0, taken))
"""


def test_a_port_taken_while_chrome_starts(cli: CLI, home: Path) -> None:
    # Chrome then runs on without a DevTools port that drivers can reach.
    cli("create", "late", "--headless")
    refusal, left_running, moved = run_helper(TAKEN, home, "late")
    assert "used by another program" in refusal
    assert left_running == "False", "a pinned port that is taken must not leave a browser behind"
    assert moved == "True", "without a pinned port, the next free one must do"
    assert cli("status", "late")["status"] == "running"


def test_signin_window_has_no_devtools_port(cli: CLI, home: Path, sessions: ModuleType) -> None:
    cli("create", "signer", "--headless")
    pid = start_signin(home, "signer")
    profile = home / "sessions" / "signer" / "profile"
    status = cli("status", "signer")
    assert (status["status"], status["pid"]) == ("signing-in", pid)
    assert "endpoint" not in status
    assert not (profile / "DevToolsActivePort").exists()
    assert sessions.runs_profile(pid, profile)
    if sys.platform.startswith("linux"):
        assert b"--remote-debugging" not in Path(f"/proc/{pid}/cmdline").read_bytes()
    assert "Wait until they are done" in cli.fails("export-state", "signer")
    opened = cli("open", "signer")
    assert (opened["status"], opened["closed_signin_window"]) == ("running", True)
    assert not sessions.runs_profile(pid, profile)


BOTH, LASTING = {"visitor=known", "lasting=yes"}, {"lasting=yes"}
DOOR_PAGES = {
    "/login": b"<script>fetch('/known')</script>",
    # A page may close its own tab. Its window closes with it, as when the person clicks the X.
    "/login-then-x": b"<script>addEventListener('pagehide', () => fetch('/closed', {keepalive: true}));"
    b"fetch('/known').then(() => setTimeout(() => window.close(), 300))</script>",
}


@pytest.fixture
def door() -> Iterator[tuple[str, dict[str, set[str]]]]:
    """A site that signs a visitor in twice: until the browser closes, and for a day.
    Returns its URL, and the cookies that each path was last asked with."""
    asked: dict[str, set[str]] = {}

    class Door(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked[self.path] = set(self.headers.get("Cookie", "").split("; "))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            if self.path.startswith("/login"):
                self.send_header("Set-Cookie", "visitor=known; Path=/")
                self.send_header("Set-Cookie", "lasting=yes; Path=/; Max-Age=86400")
            self.end_headers()
            self.wfile.write(DOOR_PAGES.get(self.path, b"ok"))

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()
    server.server_close()


def eventually(happened: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not happened():
        assert time.monotonic() < deadline, "it did not happen in 30 seconds"
        time.sleep(0.1)


@pytest.mark.parametrize("closed_by", ["open", "the menu", "the X"])
def test_sign_in_survives_the_change_of_window(
    cli: CLI, home: Path, door: tuple[str, dict[str, set[str]]], closed_by: str
) -> None:
    if closed_by == "the menu" and os.name == "nt":
        pytest.skip("no signal quits Chrome there")
    url, asked = door
    cli("create", "visitor", "--headless", "--account", "door: known")
    pid = start_signin(home, "visitor", url + ("/login-then-x" if closed_by == "the X" else "/login"))
    eventually(lambda: "/known" in asked)
    if closed_by == "the menu":
        os.kill(pid, signal.SIGINT)
    runs_on = closed_by == "the X" and sys.platform == "darwin"  # without a window, until `open` quits it
    if runs_on:
        eventually(lambda: "/closed" in asked)
    elif closed_by != "open":
        eventually(lambda: cli("status", "visitor")["status"] == "stopped")
    opened = cli("open", "visitor", f"{url}/orders")
    eventually(lambda: "/orders" in asked)
    # A Chrome that stops because its last window closed ends what lasts until the browser closes. One
    # that is told to quit does not. On Windows the helper can only close the window.
    window_closed = (closed_by == "the X" and not runs_on) or os.name == "nt"
    assert asked["/orders"] == (LASTING if window_closed else BOTH)
    # Whatever is recorded about the account, `open` says what to do when the session is signed out.
    assert "'door: known'" in opened["verify"]
    assert "`signin visitor <url>`" in opened["if_signed_out"]


@pytest.fixture
def hidden_display(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A screen that nobody looks at, for tests that need real windows."""
    if not sys.platform.startswith("linux"):
        if not os.environ.get("CI"):
            pytest.skip("it would open windows on this desktop")
        yield
        return
    xvfb = shutil.which("Xvfb")
    if xvfb is None:
        assert not os.environ.get("CI"), "install xvfb: without it nothing tests a real window"
        pytest.skip("needs Xvfb")
    reading, writing = os.pipe()
    command = [xvfb, "-displayfd", str(writing), "-screen", "0", "1280x800x24", "-nolisten", "tcp"]
    screen = subprocess.Popen(command, pass_fds=[writing], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(writing)
    with open(reading) as number:
        monkeypatch.setenv("DISPLAY", f":{number.readline().strip()}")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    yield
    screen.terminate()
    screen.wait(10)


@pytest.fixture
def witness() -> Iterator[tuple[str, dict[str, str]]]:
    """A page that reports by itself whether Chrome tells it that it is automated, so nothing has to
    attach to find out. Returns its URL, and what the page at each path was told."""
    told: dict[str, str] = {}

    class Witness(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            page, _, webdriver = self.path.strip("/").partition("/")
            if webdriver:
                told[page] = webdriver
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<script>new Image().src = location.pathname + '/' + navigator.webdriver</script>")

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Witness)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", told
    server.shutdown()
    server.server_close()


#: Chrome would otherwise look for the developer's own Wayland desktop.
WINDOWED = ["--chrome-arg=--ozone-platform=x11"] if sys.platform.startswith("linux") else []


def test_sign_in_survives_between_real_windows(
    hidden_display: None, cli: CLI, door: tuple[str, dict[str, set[str]]]
) -> None:
    url, asked = door
    cli("create", "visitor", *WINDOWED)
    cli("open", "visitor", f"{url}/login")
    eventually(lambda: "/known" in asked)
    cli("signin", "visitor", f"{url}/later")
    eventually(lambda: "/later" in asked)
    assert asked["/later"] == BOTH
    assert cli("open", "visitor", f"{url}/orders")["closed_signin_window"] is True
    eventually(lambda: "/orders" in asked)
    assert asked["/orders"] == (LASTING if os.name == "nt" else BOTH)
    cli("signin", "visitor", f"{url}/again")
    assert cli("stop", "visitor")["results"][0]["method"] == "quit"


def test_pages_see_an_ordinary_browser(hidden_display: None, cli: CLI, witness: tuple[str, dict[str, str]]) -> None:
    """Sites refuse to sign anyone in, the person included, in a browser that says it is automated."""
    url, told = witness
    cli("create", "shop", *WINDOWED)
    cli("open", "shop", f"{url}/opened")
    eventually(lambda: "opened" in told)
    assert cli("signin", "shop", f"{url}/signin")["status"] == "signing-in"
    eventually(lambda: "signin" in told)
    assert cli("open", "shop", f"{url}/reopened")["closed_signin_window"] is True
    eventually(lambda: "reopened" in told)
    assert told == {"opened": "false", "signin": "false", "reopened": "false"}


def test_pages_see_an_ordinary_browser_while_driven(
    hidden_display: None, cli: CLI, witness: tuple[str, dict[str, str]]
) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    url, told = witness
    cli("create", "shop", *WINDOWED)
    endpoint = cli("open", "shop")["endpoint"]
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(endpoint)
        browser.contexts[0].pages[0].goto(f"{url}/driven")
        eventually(lambda: "driven" in told)
        browser.close()
    assert told == {"driven": "false"}


STAND_IN = """#!{python}
import json, os, signal, socket, sys, time
from pathlib import Path
def leave(number, frame):
    (profile / "SingletonLock").unlink()
    time.sleep(0.6)  # as Chrome does, let go of the profile first and save after that
    (profile / "ended-by").write_text(signal.Signals(number).name)
    sys.exit()
signal.signal(signal.SIGINT, leave)
signal.signal(signal.SIGTERM, leave)
profile = Path(next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--user-data-dir=")))
(profile / "SingletonLock").unlink(missing_ok=True)
(profile / "SingletonLock").symlink_to(f"{{socket.gethostname()}}-{{os.getpid()}}")
(profile / "argv.json").write_text(json.dumps(sys.argv[1:]))
time.sleep(60)
"""


@pytest.mark.skipif(os.name == "nt", reason="the stand-in takes Chrome's profile lock as on Linux and macOS")
def test_signin_restarts_a_running_session_without_a_port(
    cli: CLI, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli("create", "shop", "--headless")
    assert cli("open", "shop")["status"] == "running"
    # A visible window would open on the developer's desktop, so a stand-in plays the browser:
    # it holds the profile as Chrome does and records the switches it was given.
    stand_in = tmp_path / "browser"
    stand_in.write_text(STAND_IN.format(python=sys.executable))
    stand_in.chmod(0o755)
    cli("set", "shop", "--browser-path", str(stand_in))
    if sys.platform.startswith("linux"):
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        assert "no display" in cli.fails("signin", "shop")
        assert cli("status", "shop")["status"] == "running", "a refused signin stopped the session"
        monkeypatch.setenv("DISPLAY", ":99")
    out = cli("signin", "shop", "https://shop.test/login")
    assert (out["status"], out["reused"]) == ("signing-in", False)
    assert any("stopped the running browser" in warning for warning in out["warnings"])
    switches = json.loads((home / "sessions" / "shop" / "profile" / "argv.json").read_text())
    assert not any(switch.startswith("--remote-debugging") for switch in switches)
    assert "--restore-last-session" in switches, "the sign-in window must keep the sign-ins of the driven one"
    assert switches[-2:] == ["--", "https://shop.test/login"]
    assert cli("signin", "shop")["reused"] is True
    assert cli("stop", "shop")["results"] == [{"session": "shop", "stopped": True, "method": "quit"}]
    # On SIGTERM, Chrome on Linux exits at once and can lose a new sign-in. The file is there only if
    # `stop` waited for the process, not just for the profile.
    assert (home / "sessions" / "shop" / "profile" / "ended-by").read_text() == "SIGINT"
    assert cli("status", "shop")["status"] == "stopped"
