#!/usr/bin/env bash
# Read-only self-check for agent-mesh on the Mac. Changes nothing.
#   ./check.sh      exit 0 = all PASS, 1 = at least one FAIL (each FAIL line says what to do)
#   --lang en|zh-CN  language of the text after PASS/FAIL/SKIP; default: the language recorded at install, then
#                    AGENT_MESH_LANG, then en
# Agents: run it after install.sh and after the cloud side joins; paste the output to the user as is.
# It changes no deployment, configuration or state file and stops nothing. Engine commands it runs (team, who) may
# start a stopped engine daemon, as any Reason Network command does.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/scripts/msg.sh"
both_langs() { printf '%s / %s\n' "$(AGENT_MESH_LANG=en tq "$@")" "$(AGENT_MESH_LANG=zh-CN tq "$@")"; }
CHECK_LANG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --lang) [ $# -ge 2 ] || { both_langs check.lang_value >&2; exit 2; }; CHECK_LANG="$2"; shift 2
      case "$CHECK_LANG" in en|zh-CN) ;; *) both_langs check.lang_unsupported "$CHECK_LANG" >&2; exit 2 ;; esac ;;
    --lang=*) CHECK_LANG="${1#--lang=}"; shift
      case "$CHECK_LANG" in en|zh-CN) ;; *) both_langs check.lang_unsupported "$CHECK_LANG" >&2; exit 2 ;; esac ;;
    *) both_langs check.unknown_option "$1" >&2; exit 2 ;;
  esac
done
if [ -z "$CHECK_LANG" ] && command -v python3 >/dev/null; then
  CHECK_LANG="$(python3 "$HERE/scripts/deploy_state.py" lang 2>/dev/null)" || CHECK_LANG=""
fi
if [ -z "$CHECK_LANG" ]; then
  case "${AGENT_MESH_LANG:-}" in zh-CN) CHECK_LANG=zh-CN ;; *) CHECK_LANG=en ;; esac
fi
export AGENT_MESH_LANG="$CHECK_LANG"
ENGINE="$HERE/box/rn-engine.py"
LIB="$HOME/.local/lib/agent-mesh"
RN="${RN_BIN:-$HOME/.local/bin/reason-network}"
CFG="$HOME/.reason/network/config.toml"
LABEL="com.local.agent-relay"
PERSON="$(sed -n 's/^person = "\(.*\)"/\1/p' "$CFG" 2>/dev/null | head -n 1)"
fail=0
ok()   { printf 'PASS  %s\n' "$1"; }
bad()  { printf 'FAIL  %s\n      -> %s\n' "$1" "$2"; fail=1; }
warn() { printf 'WARN  %s\n      -> %s\n' "$1" "$2"; }
skip() { printf 'SKIP  %s\n' "$(tq check.skip_reason "$1" "$2")"; }
probe_relay() { curl -sS -o /dev/null -m 10 -w '%{http_code}' "$1" 2>/dev/null | grep -q '^200$'; }

# prerequisites
[ "$(uname -s)" = Darwin ] || { bad "$(tq check.not_macos)" "$(tq check.not_macos_fix)"; exit 1; }
ok "macOS"
[ "${REASON_NETWORK_HOME:-$HOME/.reason/network}" = "$HOME/.reason/network" ] \
  || { bad "$(tq check.custom_rn_home)" "$(tq check.custom_rn_home_fix)"; exit 1; }
export REASON_NETWORK_HOME="$HOME/.reason/network"
if command -v python3 >/dev/null && python3 -c 'import sys, ssl, sqlite3; sys.exit(sys.version_info < (3, 9))'; then
  ok "$(tq check.python_ok)"
else
  bad "$(tq check.python_bad)" "$(tq check.python_fix)"
fi
case ":$PATH:" in *":$HOME/.local/bin:"*) ok "$(tq check.path_ok)";; *) bad "$(tq check.path_bad)" "$(tq check.path_fix)";; esac
relay_hint="$(tq check.relay_hint)"
pinned="$(sed -n 's/^VERSION="\(.*\)"$/\1/p' "$(dirname "$0")/install.sh" | head -n 1)"
if relays="$(python3 "$(dirname "$0")/scripts/relay_targets.py" --rn "$RN" --home "$HOME/.reason/network" --pinned "${pinned:-unknown}" 2>/dev/null)"; then
  source="$(printf '%s\n' "$relays" | head -n 1)"
  down=""; again=""
  for url in $(printf '%s\n' "$relays" | tail -n +2); do
    probe_relay "$url" && continue
    sleep 3
    if probe_relay "$url"; then again="$again $url"; else down="$down $url"; fi
  done
  if [ -n "$down" ]; then
    bad "$(tq check.relay_bad "$source" "$down")" "$relay_hint"
  elif [ -n "$again" ]; then
    ok "$(tq check.relay_ok_again "$source" "$again")"
  else
    ok "$(tq check.relay_ok "$source")"
  fi
else
  skip "$(tq check.relay_unknown)" "$(tq check.relay_unknown_why "${relays:-$(tq check.targets_failed)}" "$relay_hint")"
fi

# engine and team
if [ -x "$RN" ]; then
  have="$("$RN" --version 2>/dev/null | awk '{print $2}')"
  case "$(python3 "$ENGINE" compare "$have" "${pinned#v}")" in
    same) ok "$(tq check.engine_same "$have")" ;;
    newer) warn "$(tq check.engine_newer "$have" "${pinned#v}")" "$(tq check.engine_newer_hint)" ;;
    older) bad "$(tq check.engine_older "$have" "${pinned#v}")" "$(tq check.engine_older_fix)" ;;
    *) bad "$(tq check.engine_other "${have:-$(tq check.unknown_version)}")" "$(tq check.engine_other_fix "${pinned#v}")" ;;
  esac
  if [ -f "$LIB/engine-upgrade.json" ]; then
    phase="$(python3 "$ENGINE" txn-get --txn "$LIB/engine-upgrade.json" phase 2>&1)"
    backup="$(python3 "$ENGINE" txn-get --txn "$LIB/engine-upgrade.json" backup 2>&1)"
    case "$phase" in
      committed) ok "$(tq check.upgrade_committed)" ;;
      prepared|stopped)
        if [ -z "$backup" ]; then
          bad "$(tq check.upgrade_not_switched)" "$(tq check.upgrade_not_switched_fix)"
        else
          bad "$(tq check.upgrade_unfinished)" "$(tq check.upgrade_unfinished_fix "$backup")"
        fi ;;
      *) bad "$(tq check.upgrade_unfinished)" "$(tq check.upgrade_unfinished_fix "${backup:-$(tq check.unknown)}")" ;;
    esac
  fi
  if team="$("$RN" team 2>/dev/null)"; then
    team="$(printf '%s\n' "$team" | sed -E 's/^([[:space:]]+[^[:space:]]+) \(verified\)([[:space:]])/\1\2/')"
    [ -n "$PERSON" ] && ok "$(tq check.team_name "$PERSON")" || bad "$(tq check.no_person "$CFG")" "$(tq check.run_install)"
    echo "$team" | grep -Eq "^\s+$PERSON\s+cloud\s" && ok "$(tq check.cloud_joined)" || skip "$(tq check.cloud_machine)" "$(tq check.cloud_not_joined)"
    # Rows are "  <person>  <machine>  <link>"; only this machine and the person's cloud belong here.
    # Members are endpoints, so a second machine may reuse the label <person> cloud: count those rows as well.
    extra="$(echo "$team" | awk -v p="$PERSON" '
      NR > 1 && NF >= 3 && !/this machine$/ {
        if ($1 == p && $2 == "cloud" && !clouds++) next
        printf "%s%s/%s", sep, $1, $2; sep = ", "
      }')"
    [ -z "$extra" ] && ok "$(tq check.team_only)" \
      || bad "$(tq check.team_extra "$extra")" "$(tq check.team_extra_fix)"
  else
    bad "$(tq check.no_team)" "$(tq check.run_install)"
  fi
  daemon="$(python3 "$ENGINE" info --home "$HOME/.reason/network" --bin "$RN" 2>&1)"
  case "$daemon" in
    *state=fresh) ok "$(tq check.daemon_fresh "${daemon%% *}")" ;;
    *state=stale) bad "$(tq check.daemon_stale "${daemon%% *}")" "$(tq check.daemon_stale_fix)" ;;
    *state=none) skip "$(tq check.daemon)" "$(tq check.daemon_none)" ;;
    *) skip "$(tq check.daemon)" "$(tq check.daemon_unknown "$daemon")" ;;
  esac
  setting_rc=0
  python3 "$HERE/scripts/engine_config.py" check --path "$CFG" auto_update >/dev/null 2>&1 || setting_rc=$?
  case "$setting_rc" in
    0) ok "$(tq check.auto_update_ok)" ;;
    1) bad "$(tq check.auto_update_bad)" "$(tq check.auto_update_fix "$CFG")" ;;
    *) bad "$(tq check.auto_update_unknown)" "$(tq check.settings_unknown_fix "$CFG")" ;;
  esac
  setting_rc=0
  python3 "$HERE/scripts/engine_config.py" check --path "$CFG" lan >/dev/null 2>&1 || setting_rc=$?
  case "$setting_rc" in
    0) ok "$(tq check.lan_ok)" ;;
    1) bad "$(tq check.lan_bad)" "$(tq check.lan_fix "$CFG")" ;;
    *) bad "$(tq check.lan_unknown)" "$(tq check.settings_unknown_fix "$CFG")" ;;
  esac
  if [ "$(python3 "$HERE/scripts/deploy_state.py" config-state 2>/dev/null)" = reload ]; then
    bad "$(tq check.settings_reload)" "$(tq check.settings_reload_fix)"
  fi
else
  bad "$(tq check.no_engine)" "$(tq check.run_install)"
fi

# relay
env="$HOME/.config/agent-relay/env"; key="$HOME/.config/agent-relay/outbound.key"
names="$HERE/scripts/relay_names.py"; state="$HERE/scripts/deploy_state.py"
lockfile="$HOME/.local/lib/agent-mesh.lock"
NAME=""
MULTI=0
roster_rc=0
ROSTER="$(python3 "$HERE/scripts/bots.py" list --paths 2>&1)" || roster_rc=$?
if [ "$roster_rc" = 0 ]; then
  if printf '%s\n' "$ROSTER" | awk -F '\t' '$2 == "added" { found = 1 } END { exit !found }'; then MULTI=1; fi
elif ! { [ -f "$env" ] && ! python3 "$names" env "$env" >/dev/null 2>&1; }; then
  bad "$(tq check.roster_unreadable)" "$(tq check.roster_unreadable_fix "$(printf '%s\n' "$ROSTER" | head -n 1)")"
  ROSTER=""
else
  ROSTER=""
fi

log_checks() {
  local log="$1"
  [ -f "$log" ] || return 0
  grep -q "agent-relay up" "$log" && ok "$(tq check.log_up)" || bad "$(tq check.log_never_up)" "tail $log"
  local codes code before
  codes="$(grep -E ' POST [0-9]+ chars [0-9]+ bytes sha256=[0-9a-f]+ code=.* items=' "$log" | tail -n 2 \
    | sed -E 's/.* code=(.*) items=.*/\1/')"
  if [ -n "$codes" ]; then
    code="$(printf '%s\n' "$codes" | tail -n 1)"
    before=""
    [ "$(printf '%s\n' "$codes" | wc -l)" -lt 2 ] || before="$(printf '%s\n' "$codes" | head -n 1)"
    case "$code" in
      2[0-9][0-9])
        case "$before" in
          ""|2[0-9][0-9]) ok "$(tq check.post_ok "$code")" ;;
          *) ok "$(tq check.post_recovered "$code")" ;;
        esac ;;
      error\ *) bad "$(tq check.post_failed "$code")" "$(tq check.post_local_fix)" ;;
      *) bad "$(tq check.post_failed "$code")" "$(tq check.post_fix)" ;;
    esac
  elif tail -n 50 "$log" | grep -q "webhook POST got no HTTP response"; then
    bad "$(tq check.post_failures)" "$(tq check.post_local_fix)"
  elif tail -n 50 "$log" | grep -q "webhook POST failed"; then
    bad "$(tq check.post_failures)" "$(tq check.post_fix)"
  fi
}

python_gone_check() {
  local label="$1" marker="$2" pid gone rc=0
  pid="$(launchctl print "gui/$(id -u)/$label" 2>/dev/null | sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\)$/\1/p' | head -n 1)"
  [ -n "$pid" ] || return 0
  gone="$(python3 "$names" python-gone "$marker" "$pid" 2>&1)" || rc=$?
  [ "$rc" = 1 ] && [ -n "$gone" ] || return 0
  bad "$(tq check.relay_python_gone "$gone")" "./install.sh --restart-relay"
}

registration() {
  local name="$1" label="$2" marker="$3" fix="$4" registered rc relay_pid reg
  registered="$(python3 "$names" registered "$name" 2>&1)"; rc=$?
  relay_pid="$(launchctl print "gui/$(id -u)/$label" 2>/dev/null | sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\)$/\1/p' | head -n 1)"
  if [ -z "$relay_pid" ]; then
    reg="fail $(tq check.no_process)"
  else
    reg="$(python3 "$ENGINE" registered --home "$HOME/.reason/network" \
      --marker "$marker" --name "$PERSON/$name" --relay-pid "$relay_pid" 2>&1)" || reg="fail $reg"
  fi
  if [ "$rc" = 0 ] && [ -n "$registered" ] && [ "$registered" != "$name" ]; then
    bad "$(tq check.registered_other "$PERSON/$registered")" "$(tq check.registered_other_fix "$name" "$PERSON/$name")"
  else
    case "$reg" in
      ok\ *) ok "$(tq check.listening "$PERSON/$name")" ;;
      wait\ *) skip "$(tq check.registration)" "${reg#wait }" ;;
      *) bad "$(tq check.not_registered "${reg#fail }")" "$fix" ;;
    esac
  fi
}

shared_checks() {
  [ -s "$key" ] && ok "$(tq check.key_ok)" || bad "$(tq check.key_bad)" "$(tq check.run_install)"
  local installed="$LIB/agent_relay.py" lock
  if [ ! -f "$installed" ]; then
    bad "$(tq check.relay_missing)" "$(tq check.run_webhook)"
  elif cmp -s "$installed" "$HERE/agent_relay.py"; then
    ok "$(tq check.relay_current)"
  elif ! grep -qF '/terminal(-[0-9]+|@' "$installed"; then
    bad "$(tq check.relay_old)" "$(tq check.relay_old_fix)"
  else
    skip "$(tq check.relay_version)" "$(tq check.relay_differs)"
  fi
  local py_out py="" py_source="" py_stale="" py_odd=0 k v
  py_out="$(python3 "$state" relay-python 2>/dev/null)" || true
  while read -r k v; do
    case "$k" in
      python) py="$v" ;; source) py_source="$v" ;; stale) py_stale="$v" ;;
      note) [ "$v" = mixed ] || py_odd=1 ;;
    esac
  done <<EOF_PYTHON
$py_out
EOF_PYTHON
  if [ -n "$py_stale" ]; then
    bad "$(tq check.relay_python_missing "$py_stale")" "$(tq check.relay_python_fix)"
  elif [ "$py_source" != recorded ] && [ "$py_source" != plist ]; then
    skip "$(tq check.relay_python)" "$(tq check.relay_python_none)"
  elif [ "$py_odd" = 1 ]; then
    ok "$(tq check.relay_python_odd "$py")"
  else
    ok "$(tq check.relay_python_ok "$py")"
  fi
  lock="$(python3 - "$lockfile" <<'PY' 2>&1
import os, stat, sys
try:
    st = os.lstat(sys.argv[1])
except FileNotFoundError:
    print("absent")
    raise SystemExit
except OSError as error:
    print(f"error {error.strerror or error}")
    raise SystemExit
if stat.S_ISLNK(st.st_mode):
    print("link")
elif not stat.S_ISREG(st.st_mode):
    print("other")
elif st.st_uid != os.getuid():
    print("owner")
elif st.st_mode & 0o022:
    print("writable")
else:
    print("ok")
PY
)"
  case "$lock" in
    ok) ok "$(tq check.lock_ok)" ;;
    absent) skip "$(tq check.lock)" "$(tq check.lock_absent)" ;;
    writable) bad "$(tq check.lock_writable "$lockfile")" "chmod go-w $lockfile" ;;
    link) bad "$(tq check.lock_link "$lockfile")" "$(tq check.lock_fix "$lockfile")" ;;
    other) bad "$(tq check.lock_other "$lockfile")" "$(tq check.lock_fix "$lockfile")" ;;
    owner) bad "$(tq check.lock_owner "$lockfile")" "$(tq check.lock_fix "$lockfile")" ;;
    *) bad "$(tq check.lock_unreadable "$lockfile" "$lock")" "$(tq check.lock_fix "$lockfile")" ;;
  esac
}

removing_of() {
  printf '%s\n' "$ROSTER" | awk -F '\t' -v n="$1" '$1 == n { print $5; exit }'
}

single_bot() {
  if [ -f "$env" ] && ! name="$(python3 "$names" env "$env" 2>&1)"; then
    bad "$(tq check.env_names)" "$(tq check.env_names_fix "$name")"
  else
    rc=0
    if [ -f "$env" ]; then NAME="$name"; else NAME="$(python3 "$state" recorded-name 2>&1)" || rc=$?; fi
    if [ "$rc" != 0 ] && [ "$rc" != 3 ]; then
      bad "$(tq check.bot_address)" "$NAME"; NAME=""
    elif [ -z "$NAME" ] || [ "$rc" = 3 ]; then
      NAME=""
      skip "$(tq check.bot_address)" "$(tq check.no_address)"
    elif label="$(python3 "$state" label --person "$PERSON" --relay-name "$NAME" 2>&1)"; then
      case "$label" in
        *" → Grok: "*) ok "$(tq check.bot_address_is "$label")" ;;
        *) ok "$(tq check.bot_address_no_grok "$label")" ;;
      esac
    else
      ok "$(tq check.bot_address_grok_unreadable "$PERSON/$NAME" "$label")"
    fi
  fi
  if [ -n "$NAME" ] && [ "$(removing_of "$NAME")" = 1 ]; then
    bad "$(tq check.bot_removing "$NAME")" "./uninstall.sh --level bot --relay-name $NAME"
  fi
  if [ -f "$env" ]; then
    [ "$(stat -f %Lp "$env" 2>/dev/null)" = "600" ] && ok "$(tq check.env_mode_ok)" || bad "$(tq check.env_mode_bad)" "chmod 600 $env"
    python3 "$names" webhook "$env" && ok "$(tq check.webhook_ok)" || bad "$(tq check.webhook_bad)" "$(tq check.run_webhook)"
  else
    bad "$(tq check.relay_unconfigured)" "$(tq check.run_webhook)"
  fi
  shared_checks
  launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && ok "$(tq check.service_ok)" || bad "$(tq check.service_bad)" "$(tq check.run_webhook)"
  python_gone_check "$LABEL" "$HOME/Library/Application Support/agent-relay/registered"
  log_checks "$HOME/Library/Logs/agent-relay.log"

  # sessions
  if [ -z "$NAME" ]; then
    skip "$(tq check.registration)" "$(tq check.name_unknown)"
  elif [ -x "$RN" ] && who="$("$RN" who 2>/dev/null)"; then
    registration "$NAME" "$LABEL" "$HOME/Library/Application Support/agent-relay/registered" "$(tq check.not_registered_fix)"
    n=$(echo "$who" | grep -Ec 'claude-code|codex|pi |dsh')
    [ "$n" -gt 0 ] && ok "$(tq check.sessions_ok "$n")" || skip "$(tq check.sessions)" "$(tq check.sessions_none)"
  fi
}

cloud_registration() {
  local name="$1" cloud="$2" addr="$3" out rc directory
  local wake="./install.sh --relay-name $name --wake-bot"
  if [ "$cloud" = confirmed ]; then
    ok "$(tq check.cloud_reg_ok)"
    return
  fi
  out="$(python3 "$state" add-reply --relay-name "$name" --check --lang "$CHECK_LANG" 2>&1)"; rc=$?
  case "$rc" in
    0) ok "$(tq check.cloud_reg_reply)" ;;
    1) bad "$(tq check.cloud_reg_mismatch "$(printf '%s\n' "$out" | tr '\n' ' ')")" "$wake" ;;
    4) skip "$(tq check.cloud_reg)" "$(tq check.cloud_reg_unknown "$out")" ;;
    *)
      if [ -x "$RN" ] && directory="$("$RN" who --all --json 2>/dev/null)"; then
        if printf '%s' "$directory" | python3 "$names" cloud-sessions "$PERSON" "$addr" >/dev/null 2>&1; then
          skip "$(tq check.cloud_reg)" "$(tq check.cloud_reg_sessions "$wake")"
        else
          skip "$(tq check.cloud_reg)" "$(tq check.cloud_reg_none "$wake")"
        fi
      else
        skip "$(tq check.cloud_reg)" "$(tq check.cloud_reg_none "$wake")"
      fi ;;
  esac
}

bot_section() {
  local name="$1" kind="$2" stage="$3" cloud="$4" removing="$5" envf="$6" label="$7" marker="$8" log="$9"
  local addr="${10:-$1}" title derived webhook_fix fix
  echo
  title="$(python3 "$state" label --person "$PERSON" --relay-name "$name" 2>/dev/null)" || title="$PERSON/$addr"
  printf '== %s\n' "$(tq check.bot_address_is "$title")"
  if [ "$removing" = 1 ]; then
    bad "$(tq check.bot_removing "$name")" "./uninstall.sh --level bot --relay-name $name"
    return
  fi
  webhook_fix="./install.sh --webhook --relay-name $name"
  fix="$(tq check.not_registered_fix_bot "$log" "$name")"
  if [ -f "$envf" ]; then
    if derived="$(python3 "$names" env "$envf" 2>&1)" && [ "$derived" = "$addr" ]; then
      ok "$(tq check.env_names_ok "$addr")"
    else
      bad "$(tq check.env_names)" "$(tq check.env_names_fix "$derived")"
    fi
    [ "$(stat -f %Lp "$envf" 2>/dev/null)" = "600" ] && ok "$(tq check.env_mode_ok)" || bad "$(tq check.env_mode_bad)" "chmod 600 $(printf '%q' "$envf")"
    python3 "$names" webhook "$envf" && ok "$(tq check.webhook_ok)" || bad "$(tq check.webhook_bad)" "$webhook_fix"
  else
    bad "$(tq check.relay_unconfigured)" "$webhook_fix"
  fi
  if [ "$stage" = configured ]; then
    skip "$(tq check.service)" "$(tq check.service_configured "./install.sh --relay-name $name --wake-bot")"
  else
    launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 && ok "$(tq check.service_ok)" || bad "$(tq check.service_bad)" "./install.sh --restart-relay"
    python_gone_check "$label" "$marker"
    log_checks "$log"
    if [ -x "$RN" ] && [ -n "$WHO_OK" ]; then
      registration "$addr" "$label" "$marker" "$fix"
    fi
  fi
  [ "$kind" != added ] || cloud_registration "$name" "$cloud" "$addr"
}

if [ "$MULTI" = 0 ]; then
  single_bot
else
  shared_checks
  WHO_OK=""
  who=""
  if [ -x "$RN" ] && who="$("$RN" who 2>/dev/null)"; then WHO_OK=1; fi
  while IFS="$(printf '\t')" read -r b_name b_kind b_stage b_cloud b_removing _ b_label _ b_marker b_addr; do
    [ -n "$b_name" ] || continue
    b_env="$(python3 "$HERE/scripts/bots.py" paths "$b_name" --lenient 2>/dev/null | awk -F '\t' '$1 == "ENV_FILE" { print $2 }')"
    b_log="$(python3 "$HERE/scripts/bots.py" paths "$b_name" --lenient 2>/dev/null | awk -F '\t' '$1 == "LOG" { print $2 }')"
    bot_section "$b_name" "$b_kind" "$b_stage" "$b_cloud" "$b_removing" "$b_env" "$b_label" "$b_marker" "$b_log" "$b_addr"
  done <<EOF_ROSTER
$ROSTER
EOF_ROSTER
  echo
  if [ -n "$WHO_OK" ]; then
    n=$(echo "$who" | grep -Ec 'claude-code|codex|pi |dsh')
    [ "$n" -gt 0 ] && ok "$(tq check.sessions_ok "$n")" || skip "$(tq check.sessions)" "$(tq check.sessions_none)"
  fi
fi

rename_rc=0
rename_out="$(python3 "$state" rename-get 2>&1)" || rename_rc=$?
case "$rename_rc" in
  0)
    r_stage="$(printf '%s\n' "$rename_out" | sed -n 's/^stage //p')"
    r_old="$(printf '%s\n' "$rename_out" | sed -n 's/^old //p')"
    r_new="$(printf '%s\n' "$rename_out" | sed -n 's/^new //p')"
    bad "$(tq check.rename_open "$PERSON/$r_old" "$PERSON/$r_new" "$r_stage")" "$(tq check.rename_open_fix)" ;;
  3) ;;
  *) bad "$(tq check.rename_damaged)" "$(printf '%s\n' "$rename_out" | head -n 1)" ;;
esac
while read -r f_word _ f_name f_state f_until f_current; do
  [ "$f_word" = former ] || continue
  if [ "$f_state" = live ]; then
    ok "$(tq check.former_live "$PERSON/$f_name" "$PERSON/$f_current" "$f_until")"
  else
    f_fix="agent-mesh rename $f_name"
    [ "$MULTI" = 0 ] || f_fix="$f_fix --relay-name $f_current"
    warn "$(tq check.former_expired "$PERSON/$f_name" "$PERSON/$f_current" "$f_until")" "$(tq check.former_expired_fix "$f_fix")"
  fi
done <<EOF_FORMER
$(python3 "$state" former 2>/dev/null)
EOF_FORMER

# deployment record
cengine="$(python3 - "$LIB/deployed.json" <<'PY' 2>&1
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except FileNotFoundError:
    print("none")
    raise SystemExit
except (OSError, ValueError) as error:
    print(f"unreadable {error}")
    raise SystemExit
value = data.get("cloud_engine") if isinstance(data, dict) else None
if not isinstance(value, dict):
    print("none")
else:
    print(value.get("state") or "?", value.get("version") or "?")
PY
)"
case "$cengine" in
  "confirmed ${pinned#v}") ok "$(tq check.cloud_engine_ok "${pinned#v}")" ;;
  confirmed\ *)
    if [ "$(python3 "$ENGINE" compare "${cengine#confirmed }" "${pinned#v}")" = newer ]; then
      warn "$(tq check.cloud_engine_ok "${cengine#confirmed }")" "$(tq check.engine_newer "${cengine#confirmed }" "${pinned#v}")"
    else
      bad "$(tq check.cloud_engine_old "${cengine#confirmed }" "${pinned#v}")" "$(tq check.cloud_engine_old_fix)"
    fi ;;
  pending\ *) skip "$(tq check.cloud_engine)" "$(tq check.cloud_engine_pending)" ;;
  none) skip "$(tq check.cloud_engine)" "$(tq check.cloud_engine_none)" ;;
  *) skip "$(tq check.cloud_engine)" "$(tq check.cloud_engine_unreadable "$LIB/deployed.json" "$cengine")" ;;
esac

recover="$(python3 - "$LIB/deployed.json" <<'PY' 2>&1
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit
if isinstance(data, dict):
    bots = data.get("bots") if isinstance(data.get("bots"), dict) else {}
    homes = [data] + [item for item in bots.values() if isinstance(item, dict)]
    print(sum(1 for item in homes if isinstance(item.get("prompt"), dict) and item["prompt"].get("recover")))
PY
)"
case "$recover" in
  ""|0) ;;
  *) bad "$(tq check.prompt_recover)" "$(tq check.prompt_recover_fix)" ;;
esac

stage="$(python3 "$state" txn-get stage 2>/dev/null)" || stage=""
[ -z "$stage" ] || warn "$(tq check.update_unfinished "$stage")" "$(tq check.update_unfinished_fix)"

echo
[ "$fail" = 0 ] && echo "RESULT ok" || echo "RESULT $(tq check.result_fail)"
exit "$fail"
