# Changelog

All notable changes to this project are documented here. The project follows [Semantic Versioning](https://semver.org/).

## 0.8.0 - 2026-12-26

- Fixed: in the window of `open`, Chrome told every page that it was automated (`navigator.webdriver`), and sites refuse sign-ins from such a browser: TikTok with "Maximum number of attempts reached" at the first try, Google with "This browser or app may not be secure". The helper let Chrome pick its port, with `--remote-debugging-port=0`, which Chrome takes for ChromeDriver. The helper now picks the port. After updating, restart running sessions once: `stop`, then `open`.
- Sign-ins happen in the session's own window again, with nothing to close or reopen. The agent signs in with a login it was given, or you do it there yourself, and you finish a CAPTCHA or a 2-step code in place. `signin` is for sites that refuse that window too, and for passwords that no program should be able to read.
- New `submit-password <name> --origin <site>` types a password from stdin into the open sign-in page and presses Enter, only on that site and without printing it. So an agent can sign in with a login you keep in a file or a password manager. playwright-cli prints what it types, and saves snapshots that show a filled password field.
- Fixed: on Windows, `open` and `stop` could not close a sign-in window ("the sign-in window of … did not close"). A sign-in that a site ends when the browser closes is lost with that window there. Lasting ones are kept.
- Fixed: Chrome could ignore the request to close a sign-in window that had just opened, and `open` or `stop` then failed.
- Agents now ask you to leave the window open after you sign in. If you close it yourself on Linux or Windows, Chrome drops sign-ins that a site ends when the browser closes.
- If another program takes the port while Chrome starts, `open` uses another one. With a pinned port it says so at once. Before, it waited 30 seconds and left the browser running.

## 0.7.1 - 2026-12-24

- Fixed: on Linux, closing the sign-in window could lose a sign-in from the last half minute, even one meant to last. The helper closed Chrome with SIGTERM, which Chrome takes for the end of the desktop session, so it exits at once. It now quits Chrome as its own menu does, and waits for the process to end before it opens the session again.

## 0.7.0 - 2026-12-24

- Fixed: after `create`, the helper told agents to `open` the session for the person to sign in. A driver is attached to that window, so Google answers "This browser or app may not be secure". It now tells them to use `signin`, and `open` always says what to do if the session is signed out.
- Sign-ins carry over between the sign-in window and the driven one, both ways, even those a site ends when the browser closes. Before, the restart lost these.
- An agent may sign in itself when you ask it to and give it the login. It tries once, and leaves CAPTCHAs, 2-step codes and pages such as Google's to you, in the sign-in window.

## 0.6.0 - 2026-12-23

- Installs as a plugin in Codex CLI and Antigravity too. `plugin.json` at the repository root is in the shared [Agent Plugins](https://agent-plugins.org/) format, `.antigravity-plugin/plugin.json` is for Antigravity, and both show the new icon.
- The skill's description uses the words people search for: Playwright sessions, login, authentication and multiple accounts. What the skill does is unchanged.

## 0.5.0 - 2026-12-22

- Renamed from playwright-sessions to playsector: the repository, the skill, the plugin and its marketplace. Sessions are kept in the project's `tmp/playsector/`, the environment variables are `PLAYSECTOR_HOME` and `PLAYSECTOR_STATE`, and the per-user record is in a `playsector` folder.
- Nothing is carried over from playwright-sessions: install playsector, remove the old `playwright-sessions` skill or plugin, and create and sign in to sessions again. The old `tmp/playwright-sessions/` folders still hold live sign-ins, so delete them.
- Notes about sessions left by versions 0.1 and 0.2 are gone.

## 0.4.0 - 2026-12-15

- New `signin <name> [url]` opens a session in an ordinary Chrome window without a DevTools port, for the person to sign in. No driver can attach to it and no program can read what they type, and sign-in pages that refuse a browser under automation, such as Google's ("This browser or app may not be secure"), see an ordinary browser. `open` then closes the window and reopens the session for driving. `status` and `list` show such a session as `signing-in`. `stop` closes the window only after checking that the recorded process still holds the profile and has it on its command line.
- Agents are told never to drive a sign-in page, and to let the person sign in through `signin`.
- Chrome starts with the same switches as a person's own launch script: `--disable-search-engine-choice-screen` is gone.

## 0.3.0 - 2026-12-15

- Sessions are kept in the project's own `tmp/` folder, in `tmp/playwright-sessions/`, where many projects keep local files, instead of `.playwright-sessions/`. The folder's own `.gitignore` keeps it out of git even where the project does not ignore `tmp/`. `doctor` lists sessions left in `.playwright-sessions/` and explains how to move them.
- The Docker warning recognizes `.dockerignore` entries such as `tmp/`.

## 0.2.1 - 2026-12-15

- Outside a git repository, the working folder is the project. Its sessions are kept in its `.playwright-sessions/` without a question. The agent asks only when it works in the home folder, its Desktop, Documents or Downloads folder, or a shared or system folder such as `/tmp`.
- A session folder made in the home folder (`init ~`) serves the home folder and those three folders, not every folder below the home folder.
- A git repository at the home folder, as some people keep for dotfiles, no longer makes the home folder the project of every folder below it.

## 0.2.0 - 2026-12-15

Sessions are now kept with each project. Version 0.1 kept them in one per-user folder; `doctor` lists any left there and explains how to keep them.

- Each project keeps its sessions in `.playwright-sessions/` at the root of its git repository, made on first use and ignored by git. A linked worktree uses the main checkout's folder. `--home` and `PLAYWRIGHT_SESSIONS_HOME` still choose one folder everywhere.
- Outside a git repository the place is not clear, so the agent asks the person and offers options. The new `init [folder]` command makes the chosen folder, and `~/.playwright-sessions` serves work outside projects.
- Only session folders the helper made for the user on this machine, in that place, are used. A folder that comes with a repository or an archive, or is copied or moved, is refused until the person reviews it with the new `trust` command, which lists its browser, switches and extensions.
- A session folder in which git tracks any file is refused, because `git pull` can write tracked files into it.
- Outside a repository, the search for a session folder never enters folders the user does not own, such as `/tmp`.
- On Windows, a new session folder is limited to the user, SYSTEM and Administrators.
- Warnings when a Docker build would copy the sessions, or when they are in a synced folder such as OneDrive or Dropbox.
- More refused Chrome switches (`--renderer-cmd-prefix`, `--gpu-launcher` and others that run another program), and a warning for `--load-extension`.
- playwright-cli is the default driver. When it is missing, the agent asks before installing it, and without permission for a global install it runs the CLI through `npx`.
- When playwright-cli cannot be used, the agent offers the Playwright MCP through an entry for the project only, never by changing the global entry. There are steps for Claude Code, Codex CLI and Antigravity CLI, and an explanation of why an MCP entry without `--cdp-endpoint` cannot reach a session.

## 0.1.0 - 2026-12-15

First release.

- `sessions.py`, a standard-library helper (Python 3.9+) to create, open, reuse, switch, stop, inspect and remove named Chrome sessions, with a `doctor` check.
- Real Chrome, Edge, Chromium or Brave started on a private profile with a loopback DevTools endpoint. Ports are automatic or pinned, `--replace` switches what sits on a fixed port, and liveness is verified by browser id.
- Playwright storage-state export and import with origin-scoped cookies, a git-ignore guard, owner-only files, and no network access from the blank origin pages.
- Agent instructions for playwright-cli, the Playwright MCP server and scripts, with security rules for sign-ins, identity checks and secrets.
- Install as a Claude Code plugin, with `npx skills add`, or by copying the skill folder.
