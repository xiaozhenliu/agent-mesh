# agent-mesh: runbook for the installing agent

**English** | [简体中文](AGENT-INSTALL.zh-CN.md)

You are a coding agent (Claude Code, Codex or similar) running on the user's Mac. The user wants their local agent sessions and their cloud Grok Bot in one private Reason Network team, with wake-ups in both directions. This file is your instruction set; [README.md](README.md) is the English reference and [README.zh-CN.md](README.zh-CN.md) is the Chinese reference.

Speak to the user in their language. Keep status updates short. Run commands from the public distribution root. Select `--lang en` or `--lang zh-CN` from the user's preference and pass it on every installer invocation; examples below use English. Language controls printed prompts; diagnostics remain English.

## Ground rules

- `[LOCAL]` = the user's local computer (Mac); `[BOT-CLOUD]` = Grok Bot's cloud computer (machine name `cloud`); `[GROK-UI]` = the Grok Bot interface opened by the user. Labels are not part of commands.
- You are the `[LOCAL]` installing agent. Unlabeled commands in this runbook run on `[LOCAL]`; Grok Bot executes cloud commands on `[BOT-CLOUD]`. Each side has its own repository and state directories; they are not interchangeable.
- Steps identify both location and responsible party. Never do a user step yourself; never ask the user to do an agent step. The user performs `[GROK-UI]` actions.
- **Never read, print or paste** `~/.config/agent-relay/env`, `~/.config/agent-relay-bots/<name>/env`, `~/.config/agent-relay/outbound.key`, or a Webhook key. You may check that files exist.
- `install.sh` detects that it is not running in a terminal and stops wherever the user has to act, printing what to do. Relay that text to the user verbatim.
- Run `./check.sh` when a stage says so and paste its output to the user as is. A `FAIL` line names the fix; do not improvise.
- Do not install anything else (the user installs Apple's Command Line Tools in stage 0 if they are missing), do not change shell config beyond the PATH line in stage 0, do not edit other agents' config files (`reason-network setup` does that, after the user approves its plan).
- `install.sh` supports macOS only. On Linux, follow [Linux by hand (experimental)](#linux-by-hand-experimental) instead of stages 0–3, and only after the user agrees to its limits; on any other system, stop.

## Stage 0: prerequisites ([LOCAL] installing agent)

1. Check both `[LOCAL]` and `[BOT-CLOUD]` dependencies in the guide's Prerequisites first. On `[LOCAL]`, `uname -s` must print `Darwin` and the CPU must be arm64 or x86_64; use a regular user signed into the desktop, without sudo. The user's agents must already be installed, signed in, and working independently. Do not assume any developer tool is present; check in this order:
   - Run `xcode-select -p`. A printed path means Apple's Command Line Tools (or Xcode) are installed. If it fails, `/usr/bin/git` and `/usr/bin/python3` are only placeholders: `command -v` still finds them, but running one opens a macOS install dialog and exits with an error. A new Mac is in this state.
   - If `xcode-select -p` fails and `command -v git` or `command -v python3` prints a path under `/usr/bin`, the Command Line Tools are needed. Run `xcode-select --install` and tell the user: "A macOS dialog asks to install the Command Line Tools. Click Install, accept the licence and wait until the download finishes; it can take a while. Tell me when it is done." If no dialog appears, the user runs `xcode-select --install` in Terminal. If the dialog says the software is not available, the user downloads "Command Line Tools for Xcode" for their macOS version from https://developer.apple.com/download/all/ (Apple ID sign-in) and installs it. When the user is done, run `xcode-select -p` again; starting the installation does not mean it is ready. Homebrew is not needed.
   - Run `git --version` and `python3 -c 'import sys, ssl, sqlite3; print(sys.version)'`: Git must work and Python must be 3.9+. Older Command Line Tools can ship an older Python; then tell the user, who installs Python 3.9+ (for example from python.org or with Homebrew) and puts it on PATH. Do not install Python or Homebrew yourself.
   - `curl`, `tar`, `shasum`, `openssl`, `launchctl` and `plutil` come with macOS; check them with `command -v`. If one is missing, report it and stop.
2. `curl -sS -o /dev/null -m 10 -w '%{http_code}\n' https://aps1-1.relay.n0.iroh.link/` must print `200`. If it fails, retry with the VPN/proxy fully off. If that resolves it, add a direct/bypass rule for `iroh.link` and all subdomains (including TUN, virtual-NIC, enhanced, or global modes), and exclude the domain from HTTPS decryption/MITM. `curl -sv -o /dev/null https://aps1-1.relay.n0.iroh.link/ 2>&1 | grep issuer` should show a public CA (currently Let's Encrypt), not the proxy's own CA. The engine may use multiple relays, so cover the whole domain; cover `reasonmachines.com` and its subdomains the same way, because Reason Network 0.12 uses Reason's relays there by default. If it still fails without the proxy, investigate DNS, firewall rules, and the network. Continue only after the probe returns 200.
3. If `$HOME/.local/bin` is not in PATH, prefix later Bash/zsh commands with `export PATH="$HOME/.local/bin:$PATH";`. Before persisting it, identify the user's actual shell: use `~/.zshrc` for zsh, the startup file actually read by Bash, or `fish_add_path "$HOME/.local/bin"` for fish; do not always edit zsh configuration. Check the path, version, and default state directory of any existing Reason Network installation. If the local version is newer than the installer's default, relay the warning and continue with that version. Report other incompatibilities before proceeding; do not overwrite another installation or immediately uninstall it. If there is no checkout yet, clone one now that Git works, for example `git clone https://github.com/xiaozhenliu/agent-mesh.git ~/agent-mesh` (any folder works), and run later commands from its root. If the folder already exists, review its origin and local changes first. Then run `python3 scripts/deploy_state.py relay-python`; it changes nothing and prints `python <path>`, the Python the relay service will run on. The service does not use PATH: it takes only `/opt/homebrew/bin/python3`, `/usr/local/bin/python3` or `/usr/bin/python3` (the last only with the Command Line Tools), so a Python that works in the shell may not count. If it prints `source none`, offer the user two choices: install the Command Line Tools as in step 1, or use their own Python. For their own Python, take its real path from `python3 -c 'import sys; print(sys.executable)'`, not a version-manager shim, a virtual environment or a temporary directory; check it with `python3 scripts/deploy_state.py relay-python --python <path>`, and add `--python <path>` to every `./install.sh` command in stage 1, including the `--webhook` command the user runs. Tell the user the relay stops if that Python is removed later; `./install.sh --python <new-path>` then moves it to another. If `./check.sh` shows that this Mac already runs agent-mesh with the Bot the user means, do not install again: follow [Update](#update), or step 5 to connect another Bot.
4. Ask the user, in one message:
   - Which of Claude Code, Codex, pi, DeepSeek Harness they use. Anything else is out of scope; say so.
   - A **team name**, which is also their name inside the team: 1-40 ASCII lowercase letters, digits, or `-`, with no leading/trailing or repeated hyphen; not their real name; cannot be changed later.
   - What their **Grok Bot is called in Grok** (any language, stored as given; up to 64 characters, no spaces at the start or end, no line breaks or other control characters). Derive the **Bot address name** from it: lowercase letters and digits joined by single `-`, at most 34 characters, not `terminal`; once the installation is complete, `agent-mesh rename` can change it. An English name becomes lowercase (`Nova` → `nova`); for a Chinese or other non-Latin name propose pinyin or an English word (「小助手」 → `xiaozhushou`). Show the address to the user and use it once they confirm or correct it. There is no default: without `--relay-name`, a new installation stops and prints a suggestion.
   - Whether their Grok Bot can create a webhook-triggered routine and use CopyToBox (both required).
   - That the Mac will stay awake (System Settings: prevent sleep on power; a closed lid stops everything).
5. **One more Grok Bot on an existing installation.** If step 3 found an agent-mesh installation on this Mac (`./check.sh` prints its `Bot address:` lines) and the user wants to connect another Grok Bot, do not run stages 1 and 2 again and do not ask for a team name. Ask only what the new Bot is called in Grok, propose a pinyin or English address for it as in step 4, and use it once the user confirms or corrects it. Then run `./install.sh --add-bot --grok-name '<grok-name>' --relay-name <relay-name> --lang en`. Never pass `--yes`: `--add-bot` refuses it, and the plan must be confirmed by the user in a terminal. Without a terminal the installer prints the plan and exits with code 3 before changing anything; show the user the plan and ask them to run the same command in their own terminal, answer `y`, create a webhook-triggered routine in `[GROK-UI]` with the prompt it prints, and paste the Webhook URL and key into that terminal. No cloud prompt, invite or CopyToBox is needed: the new Bot registers itself on the shared cloud computer and the installer confirms it ([Several Grok Bots](README.md#several-grok-bots)). If the installer says `run ./update.sh first`, follow [Update](#update) first. If it reports that the Bot stays pending, run `./install.sh --relay-name <relay-name> --wake-bot --lang en` later; it continues where the addition stopped. Then run `./check.sh` and smoke-test the new address as in stage 3.

## Stage 1: local installation ([LOCAL] installing agent)

1. `cd` into the public distribution and run `./install.sh --name <team-name> --relay-name <relay-name> --grok-name '<grok-name>' --lang en`. Quote the Grok name for the shell. If stage 0 step 3 chose `--python <path>`, add it to this and every later command in this stage.
   It installs Reason Network, creates the team, prints the `reason-network setup --dry-run` plan and exits with code 3 because nothing can be confirmed without a terminal.
2. Show the plan to the user and ask "OK to apply?". On yes, run `./install.sh --name <team-name> --relay-name <relay-name> --grok-name '<grok-name>' --yes --lang en`.
   It applies setup, generates the signing key, prints the routine prompt and exits 0 at the webhook step.
3. Give the user, verbatim, the text the script printed between the dashed lines, with this instruction: "In `[GROK-UI]`, create a routine triggered by a webhook and paste this as its prompt. The panel then shows a Webhook URL and a key. Open a terminal on `[LOCAL]`, your local computer, run `./install.sh --webhook --lang en` in this repository folder and paste both there. Tell me when it says `relay up`." Use the selected language in that command too. The Bot will execute the routine prompt on `[BOT-CLOUD]`; the local installing agent must not run its commands.
4. Wait for the user. Then run `./check.sh`: everything under relay must be PASS. `cloud machine` may still be SKIP.

## Stage 2: connect the Bot's cloud computer (cross-computer handoff)

1. **`[LOCAL]` Installing agent:** run `./install.sh --cloud-prompt --lang en`. It prints the team invite (valid 24 hours while this Mac is online) and the instructions for Grok Bot, with the team name, the Mac home directory and this repository's URL filled in. Verify that the URL points to the public distribution, whose root contains `box/rn-cloud-setup.sh`; if the URL is missing or that repository's root lacks the script, replace it before handing the prompt to the user. If it is an SSH URL and `[BOT-CLOUD]` has no GitHub credentials, use the same public repository's HTTPS URL; do not copy the user's SSH private key to the cloud.
2. **`[GROK-UI]` User → `[BOT-CLOUD]` Grok Bot:** give the user the whole printed block and say: "Send this to the Bot as one message in the Grok Bot interface. On its cloud computer it will check and clone the release, install the engine and join the team, then ask you to approve CopyToBox: source `[LOCAL]` `<mac-home>/.config/agent-relay/outbound.key`, destination `[BOT-CLOUD]` `/workspace/agent-mesh/box/outbound.key`. Tell me when it replies that the cloud is in."
3. **`[LOCAL]` Installing agent:** wait for the user, then run `./check.sh`: `cloud machine joined` must be PASS. This verifies cloud team membership, not successful messaging in both directions.

## Stage 3: sessions and smoke test

1. **`[LOCAL]` User:** close and reopen any Claude Code or Codex session that was open before stage 1; Codex asks once, choose "Trust all and continue".
2. **`[LOCAL]` Installing agent:** run `reason-network send <team-name>/<relay-name> "test 1"`. Here `<relay-name>` is the Bot address name (the installer prints the Bot address as `Bot address:`; installations from before v0.8.0 usually use `bot`). Expected within 30 seconds: the local `~/Library/Logs/agent-relay.log` gains a `forwarded` line and a `POST … code=200` line. Grok Bot wakes, retrieves the body and replies on `[BOT-CLOUD]`; the reply may reach the user's local session or be collected with `reason-network listen --as terminal --wait 120` on `[LOCAL]`.
3. **`[GROK-UI]` User → `[BOT-CLOUD]` Grok Bot:** ask the Bot to run `/workspace/agent-mesh/box/rn-cloud.sh who` on its cloud computer and send one sentence to a specific `[LOCAL]` session, for example `<team-name>/<folder>-claude`. Expected: the sentence appears inside the local session even if it was idle; when the local session replies, Grok Bot is woken again.
4. Report both results as they happened. Do not claim success for a test you did not observe.

## Optional

All operations below run on `[LOCAL]` and modify local app or repository files.

- DeepSeek Harness auto-wake: `dsh/mac-install.sh <team-name>`, then the user quits and reopens the app. See the [bridge guide](dsh/README.md).
- Reply convention: append the filled-in copy `~/.local/lib/agent-mesh/templates/AGENTS.reason-network.md` (or `AGENTS.reason-network.zh-CN.md`) to the `AGENTS.md` of repositories the user works in; it names this team's Bot address and the Bot's name in Grok. For Claude Code also add `@AGENTS.md` to that repository's `CLAUDE.md`. Without an installation, use the [English template](templates/AGENTS.reason-network.md) or [Chinese template](templates/AGENTS.reason-network.zh-CN.md) and fill in the address yourself.
- Bot address name: to change it, run `agent-mesh rename <new-name> --lang <en|zh-CN> </dev/null` (with several Bots add `--relay-name <current-name>`). Outside a terminal it prints the plan and the same command with `--yes`, and exits with code 3; show the plan to the user and run that command only once they agree. A name taken back from an uninstalled Bot or an earlier setup, or one with unread messages waiting on this Mac, needs the user's own terminal: ask them to run the command there. If the wait for the Bot's reply runs out, run the same command again or, on the user's decision, `agent-mesh rename --cancel`. Then run `./check.sh` and refresh the reply convention copies as below. See [Rename a Bot](README.md#rename-a-bot).
- Grok name: `./install.sh --grok-name '<grok-name>'` records or changes it for an existing installation; the address stays. Then run `python3 scripts/reply_convention.py refresh <repository>/AGENTS.md` for each repository that holds a copy of the reply convention; it replaces only the lines between the `agent-mesh:bot-address` markers.

## If something fails

Repair commands below run on `[LOCAL]`; invite retries and `fetch` run on `[BOT-CLOUD]`, performed by Grok Bot.

- Cloud side reports `couldn't reach the machine that made the invite`: stage 0 step 2 regressed (the Mac's VPN/proxy is intercepting `*.iroh.link` again). Fix it as in stage 0 step 2, run `reason-network stop` on the Mac, and have Grok Bot retry with the same invite.
- Relay log shows `webhook POST failed` with an HTTP status code: check the Webhook URL and key by asking the user to run `./install.sh --webhook --lang en` again (substitute their chosen language). Do not read the env file.
- Relay log shows `code=error` or `webhook POST got no HTTP response`: a wrong key is not the cause. Check the Mac's network; if it works, run `./install.sh --restart-relay` (the relay may be running on a Python that was removed). If it still fails after the restart, check the Webhook URL as above.
- `install.sh` stops because the Mac is already in a team under another name: names cannot change. Only on the user's explicit decision, ask the user to run `./uninstall.sh --level identity` in their own terminal (it needs typed confirmation and a step with Grok Bot), then start again from stage 1.
- Anything else, including a stop or exit code 1 this runbook does not describe: show the user the exact output and follow the matching section of the [README](README.md), [UPGRADE](UPGRADE.md) or [UNINSTALL](UNINSTALL.md). Do not improvise a fix.

## Update

`[LOCAL]`, for an existing installation.

1. From v0.8.1 or earlier, run `git pull --ff-only` first ([Which version you come from](UPGRADE.md#which-version-you-come-from) explains why). If the pull refuses because of local changes, show them to the user and stop; never stash, reset or discard them.
2. Run `./update.sh --plan --lang <en|zh-CN>` (the language the user chose) and show the user its output. If it lists uncommitted changes in the checkout, do not add `--no-pull` on your own: the update would install code nobody reviewed. Add it only on the user's explicit decision.
3. When the user agrees to the plan, run `./update.sh --yes --lang <en|zh-CN> </dev/null`, so that standard input is not a terminal; never give it an interactive terminal or answer its questions for the user. `--yes` only skips the confirmation the user just gave; whatever needs the user (a routine prompt that must be pasted in `[GROK-UI]` before the cloud update, an unfinished cloud setup or manual update) still stops it with exit code 3 before the update is applied. Any other changed routine prompt is left as it is: the update finishes and its summary says the prompt was left as it is. If the plan shows the routine prompt as `read-back` (`待读回` with `--lang zh-CN`), nothing is pasted: the update asks the Bot through its relay to confirm the routine stub and waits for the reply. If the plan shows `./install.sh --relay-name <name> --wake-bot` for a Bot, run that command afterwards with the chosen `--lang <en|zh-CN>` added, and report that Bot separately.
4. Act on the exit code:
   - `0`: done or already up to date. Run `./check.sh`. If the summary says the routine prompt was left as it is, tell the user that Grok Bot keeps working with its current prompt and that `./update.sh --lang <en|zh-CN>` in their own terminal shows the new one when they want to change it.
   - `3`: the user's terminal is needed; the update was not applied, though the checkout may already have been moved to the newest release. Ask the user to run `./update.sh --lang <en|zh-CN>` in their own terminal; it shows the routine stub to paste when it changed (with several Bots, each Bot's), and then asks each Bot to confirm it.
   - `1`: not finished. Read the error and the summary. If they say Grok Bot has not replied (to the update request or the read-back request), the user checks in Grok what the Bot did; then run `./update.sh --no-pull --yes --lang <en|zh-CN> </dev/null`, which finds the reply by its request number and records it. If the summary says every part was done and only the final check failed, run `./check.sh` once more and report its result. For any other cause (an unrecognised engine version, a manual settings change it asks for, undelivered messages in a relay queue, local changes in the cloud's clone, a missing release tag, a Bot being removed) follow the matching part of [Upgrade with update.sh](UPGRADE.md#upgrade-with-updatesh), [Several Bots](UPGRADE.md#several-bots) or [Reason Network engine](UPGRADE.md#reason-network-engine). An interrupted update continues when the same command runs again.
   - `2`: wrong options; check the command.

Never edit `~/.local/lib/agent-mesh/deployed.json` or Reason Network's settings to get past a stop; when `./update.sh` asks for a manual change, give the user its instructions.

## Removal

`[LOCAL]`: first check the checkout's origin and local changes. If there are local changes, show them to the user and stop unless the user explicitly chooses to uninstall with this checkout; never stash, reset or discard them. Otherwise run `git pull --ff-only` (if it fails, show the output and stop), then `./uninstall.sh --plan` and show the user its output; it lists what is installed and what each level removes, and changes nothing. With the user's consent you may remove only the relay program: the user first pauses the routine in `[GROK-UI]` (every Bot's routine), then you run `./uninstall.sh --level program --yes`. `./install.sh --restart-relay` brings it back; once `./check.sh` passes, the user resumes the routine. Levels `identity` (also leave the team on both computers and remove keys and identity) and `all` (also logs, the engine and the cloud's data) need typed confirmation and a step in Grok Bot: ask the user to run `./uninstall.sh --level identity` or `--level all` in their own terminal and follow the [uninstall guide](UNINSTALL.md). With several Bots, all levels except `bot` cover every Bot; to remove only one Bot while another stays, ask the user to run `./uninstall.sh --level bot --relay-name <relay-name>` in their own terminal, which also needs typed confirmation and a step in Grok Bot; it refuses the last Bot, which needs `identity` or `all`. A Bot address removed this way can be used again only by taking it back, which needs the user's own terminal. If an older `./uninstall.sh --all` already ran, the [uninstall guide](UNINSTALL.md#remove-the-identity-or-everything) describes `--residual`. Without a terminal they exit with code 3. All levels keep this folder. Never remove files by hand instead, and never touch a deployment the uninstaller lists as foreign.

## Linux by hand (experimental)

`install.sh`, `check.sh`, `update.sh` and `uninstall.sh` run on macOS only ([#29](https://github.com/xiaozhenliu/agent-mesh/issues/29)). On a Linux computer you can set up the local side by hand, repeating what `install.sh` does for a first installation. Test runs on Debian have covered the engine, creating the team and the relay's real two-way messages with the cloud; these steps as a whole, the systemd service and CopyToBox from Linux have not been verified. Before you start, tell the user that afterwards:

- `check.sh`, `update.sh`, `uninstall.sh` and `agent-mesh` do not work: no check, no update, no rename and no second Bot;
- the cloud cannot be updated either, because cloud updates are requested by `update.sh`; it stays on the release installed now.

Requirements, besides stage 0 steps 2 and 4 (the network check, and the user's tools, team name, Bot name and address):

- Linux on x86_64 or aarch64, a regular user (not root), Git, Python 3.9+ with `ssl` and `sqlite3`, `curl`, `tar`, `sha256sum` and `openssl`. Check them with `command -v` and the Python command from stage 0 step 1. If any is missing, tell the user; they install it with the distribution's package manager, for example on Debian `sudo apt install git python3 curl openssl ca-certificates`. Whether to use sudo is the user's decision.
- No other Reason Network: `command -v reason-network` finds nothing and `~/.reason/network` does not exist. Otherwise stop and report, as in stage 0 step 3.
- The checkout is at the release tag. Without a checkout, clone one as in stage 0 step 3; then run `git checkout "v$(cat VERSION)"` in it. `git describe --tags --exact-match` must print `v` followed by the contents of `VERSION`.
- The Grok Bot desktop app for Linux, connected, with local execution allowed. CopyToBox copies the signing key from this computer and reads only files in the home folder, by absolute path. Without it the key cannot reach the cloud: stop. Never paste the key into a chat.
- The computer stays on and online while the user works with the Bot.

Use `<team-name>` and `<relay-name>` from stage 0 step 4, and a machine name `<machine>` for this computer (lowercase letters and digits joined by single `-`, for example `linux`). Run the commands from the checkout root, in one shell.

1. **Engine.** Take the version (`VERSION=` near the top of `install.sh`) and the checksum for your target (`pinned_sha256` in `install.sh`), then download and check:

   ```bash
   case "$(uname -m)" in x86_64) target=x86_64-unknown-linux-musl ;; aarch64|arm64) target=aarch64-unknown-linux-musl ;; esac
   tmp="$(mktemp -d)"
   curl -fsSL "https://github.com/reason-machines/reason-network/releases/download/<version>/reason-network-$target.tar.gz" -o "$tmp/e.tgz"
   sha256sum "$tmp/e.tgz"
   ```

   The checksum must equal the pinned one; otherwise stop. Then:

   ```bash
   tar --no-same-owner -xzf "$tmp/e.tgz" -C "$tmp" reason-network
   python3 box/rn-engine.py build --bin "$tmp/reason-network"
   mkdir -p ~/.local/bin && install -m 755 "$tmp/reason-network" ~/.local/bin/reason-network
   export PATH="$HOME/.local/bin:$PATH"
   ```

   `rn-engine.py build` prints the pinned version and the binary's checksum; if it exits 1, the binary is not the pinned build: stop. Persist the PATH line as in stage 0 step 3.
2. **Team.**

   ```bash
   python3 scripts/relay_names.py check <relay-name>
   export REASON_NETWORK_NO_PROMPT=1 REASON_NETWORK_MACHINE=<machine>
   reason-network init <team-name> --as <team-name> --no-setup
   python3 box/rn-engine.py config-off --path ~/.reason/network/config.toml auto_update lan
   reason-network stop; reason-network team
   reason-network who --all --json | python3 scripts/relay_names.py conflicts <relay-name>
   ```

   `config-off` turns off the engine's auto-update, which would replace the pinned engine; if it fails, stop. `conflicts` must exit 0.
3. **Agents.** Run `reason-network setup --dry-run`, show the user the plan as printed and ask "OK to apply?"; on yes, run `reason-network setup`. On Linux the plan may also add a user service for the engine, or say that no supported agent was found; report it as printed. The user then reopens open agent sessions, as in stage 3 step 1.
4. **Key and relay settings.**

   ```bash
   mkdir -p ~/.config/agent-relay && chmod 700 ~/.config/agent-relay
   (umask 077; openssl rand -hex 32 > ~/.config/agent-relay/outbound.key)
   (umask 077; cat > ~/.config/agent-relay/env <<CONF
   RN_BIN=$HOME/.local/bin/reason-network
   PERSON=<team-name>
   OUTBOUND_KEY_FILE=$HOME/.config/agent-relay/outbound.key
   LISTEN_NAME=<relay-name>
   CLOUD_NAME=<relay-name>-cloud
   INBOX_NAME=<relay-name>-inbox
   CONF
   )
   ```

   Both files must be mode 600 and the folder 700, or the relay refuses to start.
5. **Routine.** Run `python3 scripts/render_prompt.py routine --lang en` and give the user the printed block verbatim; it says "Mac", which does not matter. Tell the user: "In `[GROK-UI]`, create a routine triggered by a webhook and paste this as its prompt. Then run these lines in a terminal on this computer and paste the Webhook URL (it starts with `https://`) and the key when asked." Wait until the user has done it.

   ```bash
   read -r -p 'Webhook URL: ' url; read -r -s -p 'Webhook key: ' key; echo
   (umask 077; printf 'WEBHOOK_URL=%s\nWEBHOOK_KEY=%s\n' "$url" "$key" >> ~/.config/agent-relay/env)
   unset url key
   ```

6. **Relay.** Copy it and start it in the foreground, for example in `tmux`, with the absolute path of a Python 3.9+. The commands below use `/usr/bin/python3`. If that one is missing or older than 3.9, use the real path from `python3 -c 'import sys; print(sys.executable)'` instead, here and in `ExecStart` further down; it must not be a version-manager shim, a virtual environment or a temporary directory. Check it with `<path> -c 'import sys, ssl, sqlite3; print(sys.version)'`.

   ```bash
   mkdir -p ~/.local/lib/agent-mesh && install -m 644 agent_relay.py ~/.local/lib/agent-mesh/agent_relay.py
   AGENT_RELAY_STATE="$HOME/.local/state/agent-relay" AGENT_RELAY_LOG="$HOME/.local/state/agent-relay/agent-relay.log" \
     REASON_NETWORK_HOME="$HOME/.reason/network" PATH="$HOME/.local/bin:/usr/bin:/bin" \
     /usr/bin/python3 ~/.local/lib/agent-mesh/agent_relay.py
   ```

   It runs until it is stopped; closing the terminal or restarting the computer stops it. It is ready when its log has `agent-relay up: listening as <team-name>/<relay-name>` and `python3 scripts/relay_names.py registered <relay-name>` prints `<relay-name>`.

   Optional and untested: run it as a `systemd --user` service instead, so it starts again by itself. Stop the foreground relay, write `~/.config/systemd/user/agent-relay.service`, then run `systemctl --user daemon-reload && systemctl --user enable --now agent-relay`. The service runs while the user is logged in; to keep it running without a login session, `loginctl enable-linger "$USER"` is needed, which only the user may decide.

   ```ini
   [Unit]
   Description=agent-mesh relay

   [Service]
   ExecStart=/usr/bin/python3 %h/.local/lib/agent-mesh/agent_relay.py
   Environment=PATH=%h/.local/bin:/usr/bin:/bin
   Environment=REASON_NETWORK_HOME=%h/.reason/network
   Environment=AGENT_RELAY_STATE=%h/.local/state/agent-relay
   Environment=AGENT_RELAY_LOG=%h/.local/state/agent-relay/agent-relay.log
   Restart=always
   RestartSec=30

   [Install]
   WantedBy=default.target
   ```

7. **Cloud.** Render the cloud prompt as `install.sh --cloud-prompt` does:

   ```bash
   repo=https://github.com/xiaozhenliu/agent-mesh.git
   rel="$(python3 scripts/deploy_state.py release --repo-url "$repo")"
   tag="$(printf '%s\n' "$rel" | awk '$1=="tag"{print $2}')"
   commit="$(printf '%s\n' "$rel" | awk '$1=="commit"{print $2}')"
   sums="$(printf '%s\n' "$rel" | awk '$1=="sum"{print $2"  "$3}')"
   reason-network invite --me
   python3 scripts/render_prompt.py cloud-setup --lang en --team-name <team-name> --mac-home "$HOME" --repo-url "$repo" \
     --relay-name <relay-name> --release-tag "$tag" --release-commit "$commit" --cloud-checksums "$sums"
   ```

   `release` checks that this checkout's cloud scripts match the release tag; if it fails, stop. From the `invite --me` output take the link after `send it:` on the line that starts with `For a cloud agent of yours`. Give the user the link and the printed prompt together and continue as in stage 2 step 2; the CopyToBox source is this computer's `$HOME/.config/agent-relay/outbound.key`, already written out in the prompt. When the user reports that the cloud is in, `reason-network team` must list a row with `<team-name>` and `cloud`.
8. **Smoke test.** As in stage 3, with the relay log at `~/.local/state/agent-relay/agent-relay.log`. For the reply convention, `python3 scripts/reply_convention.py install` writes the filled-in copies to `~/.local/lib/agent-mesh/templates/`; use them as in [Optional](#optional).

There is no uninstaller on Linux. To switch it off, the user pauses the routine in `[GROK-UI]`; then stop the relay (Ctrl-C, or `systemctl --user disable --now agent-relay`). Leaving the team and removing keys or the cloud's data are not covered: show the user what [UNINSTALL](UNINSTALL.md) says each level removes, and do not improvise.
