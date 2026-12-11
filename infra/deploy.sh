#!/usr/bin/env bash
# ============================================================================
# infra/deploy.sh — the email server's host in a cloud (infra/<provider>/, in
# OpenTofu) and the server on it. Run by whoever owns the cloud account, signed
# in as themselves; CI never runs it (ci.yml only validates the modules).
#
#   infra/deploy.sh             # plan: what would change in the cloud; saved for --apply
#   infra/deploy.sh --apply     # apply exactly that plan, then start the server on the host
#   infra/deploy.sh --update    # only restart the server: a new version, or a changed server.env
#   infra/deploy.sh --check     # does the door answer, and does DNS point at it
#   infra/deploy.sh --tunnel    # the host's inbox, API and MCP on http://127.0.0.1:8025
#   infra/deploy.sh --destroy   # plan removing everything; --apply then removes it
#
#   --ref REF        the branch, tag or commit the host runs (default: main)
#   --env ENV        which instance: prod (default) or dev; each has its own state
#   --provider NAME  which cloud: azure (default, and the only root so far)
#
# Inputs: infra/<provider>/<env>.tfvars (region, size, budget) and
# infra/server.env (the server's own settings), and from the environment:
#   EMAIL_SSH_PUBLIC_KEY_FILE  the key allowed to log in (default: ~/.ssh/id_ed25519.pub, then id_rsa.pub)
#   EMAIL_SSH_FROM             who may reach SSH, as CIDR (default: the public address of this machine)
#   EMAIL_REPO_URL             the repository the host clones (default: https://github.com/bamr87/email)
#   EMAIL_TUNNEL_PORT          the local port --tunnel listens on (default: 8025)
#   EMAIL_INFRA_STATE          where state and saved plans live (default: ~/.local/state/email-infra)
#
# --apply applies the plan the last run saved, and refuses when a module
# changed after it or when the cloud account is another one: a change after
# the plan needs a new plan that someone has read. State lives outside the
# checkout, so a clone, a worktree and a fresh checkout share it.
# ============================================================================
set -euo pipefail

usage() { sed -n '2,/^# =====/p' "${BASH_SOURCE[0]}" | sed -n 's/^#   //p'; }
die() {
  echo "deploy: $*" >&2
  exit 1
}

MODE=plan
REF=main
ENVIRONMENT=prod
PROVIDER=azure
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply | --update | --check | --tunnel | --destroy) MODE="${1#--}" ;;
    --ref | --env | --provider)
      [[ $# -ge 2 ]] || die "$1 needs a value"
      case "$1" in
        --ref) REF="$2" ;;
        --env) ENVIRONMENT="$2" ;;
        --provider) PROVIDER="$2" ;;
      esac
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
  shift
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$HERE/$PROVIDER"
VARS="$DIR/$ENVIRONMENT.tfvars"
SERVER_ENV="$HERE/server.env"
REPO="${EMAIL_REPO_URL:-https://github.com/bamr87/email}"
TOOL="${TOFU:-tofu}"

[[ "$PROVIDER" =~ ^[a-z]+$ && -f "$DIR/main.tf" ]] || die "there is no root module for '$PROVIDER' (infra/$PROVIDER/main.tf)"
[[ -f "$VARS" ]] || die "there is no $PROVIDER instance '$ENVIRONMENT' (infra/$PROVIDER/$ENVIRONMENT.tfvars)"
command -v "$TOOL" >/dev/null 2>&1 || die "OpenTofu is required (brew install opentofu; https://opentofu.org/docs/intro/install/)"

setting() { sed -n "s/^$1=//p" "$SERVER_ENV" | tail -1; }
DOMAIN="$(setting EMAIL_DOMAIN)"
[[ -n "$DOMAIN" ]] || die "server.env sets no EMAIL_DOMAIN: the host would take mail for no real domain"
ACCEPTED="$(setting EMAIL_INBOUND_DOMAINS)"
ACCEPTED="${ACCEPTED:-$DOMAIN}"
# These two are written into a script that runs as root on the host.
[[ "$REF" =~ ^[A-Za-z0-9._/-]+$ ]] || die "--ref takes a branch, tag or commit, got '$REF'"
[[ "$REPO" =~ ^https://[A-Za-z0-9._/-]+$ ]] || die "EMAIL_REPO_URL must be an https:// address, got '$REPO'"

STATE_DIR="${EMAIL_INFRA_STATE:-$HOME/.local/state/email-infra}"
STATE="$STATE_DIR/$PROVIDER-$ENVIRONMENT.tfstate"
PLAN="$STATE_DIR/$PROVIDER-$ENVIRONMENT.tfplan"
PLANNED_FOR="$PLAN.account" # the cloud account the saved plan was made for
export TF_DATA_DIR="$STATE_DIR/$PROVIDER-$ENVIRONMENT/.terraform"
export TF_IN_AUTOMATION=1

# Sign-in, and the account everything is created in. It is never written in
# the repository: it is whatever the person running this is signed in to.
account() {
  case "$PROVIDER" in
    azure)
      command -v az >/dev/null 2>&1 || die "the az CLI is required (https://aka.ms/azcli)"
      ARM_SUBSCRIPTION_ID="${ARM_SUBSCRIPTION_ID:-$(az account show --query id -o tsv 2>/dev/null || true)}"
      [[ -n "$ARM_SUBSCRIPTION_ID" ]] || die "not signed in to Azure; run: az login"
      export ARM_SUBSCRIPTION_ID
      ACCOUNT="$ARM_SUBSCRIPTION_ID"
      ;;
    *) die "no sign-in is written for '$PROVIDER' yet" ;;
  esac
}

ssh_key() {
  local file="${EMAIL_SSH_PUBLIC_KEY_FILE:-}"
  if [[ -z "$file" ]]; then
    for file in "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_rsa.pub"; do
      [[ -f "$file" ]] && break
    done
  fi
  [[ -f "$file" ]] || die "no SSH public key found; make one (ssh-keygen -t ed25519) or set EMAIL_SSH_PUBLIC_KEY_FILE"
  # The type and the key, without the comment: that is often a name or an address.
  awk 'NR == 1 { print $1 " " $2 }' "$file"
}

ssh_from() {
  local from="${EMAIL_SSH_FROM:-}"
  if [[ -z "$from" ]]; then
    # Google's name servers answer this name with the address that asked.
    from="$(dig -4 +short TXT o-o.myaddr.l.google.com @ns1.google.com 2>/dev/null | tr -d '"' | head -1 || true)"
    [[ "$from" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || die "could not find this machine's public address; set EMAIL_SSH_FROM to an address or CIDR"
  fi
  [[ "$from" =~ ^[0-9]+(\.[0-9]+){3}(/[0-9]+)?$ ]] || die "EMAIL_SSH_FROM must be an IPv4 address or CIDR, got '$from'"
  [[ "$from" == */* ]] || from="$from/32"
  echo "$from"
}

# A value the last apply recorded, or nothing while there is no host.
output() {
  [[ -f "$STATE" && -d "$TF_DATA_DIR" ]] || return 0
  "$TOOL" -chdir="$DIR" output -raw "$1" 2>/dev/null || true
}

host() {
  IP="$(output public_address)"
  LOGIN="$(output admin_username)"
  [[ -n "$IP" && -n "$LOGIN" ]] || die "there is no host yet; run: $0, read the plan, then: $0 --apply"
}

remote() { ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ServerAliveInterval=30 "${LOGIN}@${IP}" "$@"; }

# Put the repository at $REF on the host and (re)start the server there.
start_server() {
  local script tries=0
  grep -qx 'FLEETMAIL_SERVER_ENV' "$SERVER_ENV" && die "server.env must not hold the line FLEETMAIL_SERVER_ENV"
  script="$(mktemp "${TMPDIR:-/tmp}/email-host-up.XXXXXX")"
  # shellcheck disable=SC2064  # the path is fixed now, on purpose
  trap "rm -f '$script'" EXIT
  {
    echo "EMAIL_REPO='${REPO}'"
    echo "EMAIL_REF='${REF}'"
    echo 'export EMAIL_REPO EMAIL_REF'
    echo 'mkdir -p /etc/email'
    echo "cat > /etc/email/server.env <<'FLEETMAIL_SERVER_ENV'"
    cat "$SERVER_ENV"
    echo 'FLEETMAIL_SERVER_ENV'
    sed '1{/^#!/d;}' "$HERE/host-up.sh"
  } >"$script"
  echo "deploy: waiting for SSH on ${IP}"
  until remote true </dev/null 2>/dev/null; do
    tries=$((tries + 1))
    [[ "$tries" -lt 30 ]] || die "no SSH answer from ${IP} after 5 minutes; is this machine still inside the range the plan allowed? (run $0 again to see)"
    sleep 10
  done
  echo "deploy: starting ${REPO} at ${REF} for ${ACCEPTED} (a new host takes several minutes: it is still installing Docker)"
  remote 'sudo sh -s' <"$script" || die "the server did not start on the host (its output is above)"
}

# What the domain's DNS must say, and whether it says it yet.
records() {
  local name mx
  echo "DNS records, where ${DOMAIN}'s DNS is hosted:"
  printf '  %-28s A    %s\n' "mail.${DOMAIN}." "$IP"
  for name in ${ACCEPTED//,/ }; do
    printf '  %-28s MX   10 mail.%s.\n' "${name}." "$DOMAIN"
  done
  command -v dig >/dev/null 2>&1 || return 0
  echo "What DNS answers now:"
  printf '  %-28s A    %s\n' "mail.${DOMAIN}." "$(dig +short A "mail.${DOMAIN}" | tr '\n' ' ')"
  for name in ${ACCEPTED//,/ }; do
    mx="$(dig +short MX "$name" | tr '\n' ' ')"
    printf '  %-28s MX   %s\n' "${name}." "${mx:-(none: mail for this domain does not reach the host yet)}"
  done
}

# Speak SMTP to the door from here, as a mail server would. Nothing is stored:
# the conversation stops before any message is sent.
probe() {
  python3 - "$IP" "${ACCEPTED%%,*}" <<'PY'
import smtplib
import ssl
import sys

host, domain = sys.argv[1], sys.argv[2]
try:
    with smtplib.SMTP(host, 25, timeout=20) as smtp:
        smtp.ehlo("door-check.invalid")
        encrypted = smtp.has_extn("starttls")
        if encrypted:
            # The certificate is self-signed unless the operator replaced it.
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            smtp.starttls(context=context)
            smtp.ehlo("door-check.invalid")
        smtp.mail("check@door-check.invalid")
        own = smtp.rcpt(f"postmaster@{domain}")[0]
        other = smtp.rcpt("postmaster@door-check.invalid")[0]
        smtp.rset()
except OSError as error:
    print(f"  no answer from {host}:25 ({error}).")
    print("  Many home and office networks block outgoing port 25, so this alone does not")
    print("  mean mail servers cannot reach it: send a real message to find out.")
    sys.exit(1)
print("  answers on port 25:        yes")
print(f"  offers encryption:         {'yes' if encrypted else 'NO'}")
print(f"  mail for {domain}:".ljust(29) + ("accepted" if own == 250 else f"REFUSED ({own})"))
print("  mail for any other domain: " + ("refused" if other != 250 else "ACCEPTED: the door is open to the world"))
sys.exit(0 if own == 250 and other != 250 else 1)
PY
}

case "$MODE" in
  plan | destroy)
    account
    mkdir -p "$STATE_DIR"
    TF_VAR_ssh_public_key="$(ssh_key)"
    TF_VAR_ssh_source="$(ssh_from)"
    export TF_VAR_ssh_public_key TF_VAR_ssh_source
    # A plan that fails leaves nothing an --apply could pick up.
    rm -f "$PLAN" "$PLANNED_FOR"
    "$TOOL" -chdir="$DIR" init -input=false -upgrade -reconfigure -backend-config="path=$STATE" >/dev/null
    ARGS=(-input=false -var-file="$VARS" -out="$PLAN")
    [[ "$MODE" == destroy ]] && ARGS+=(-destroy)
    "$TOOL" -chdir="$DIR" plan "${ARGS[@]}"
    printf '%s\n%s\n' "$ACCOUNT" "$MODE" >"$PLANNED_FOR"
    echo
    if [[ "$MODE" == destroy ]]; then
      echo "deploy: nothing was changed. This plan REMOVES the host and the mail stored on it."
      echo "deploy: remove the domain's MX record and the mail.${DOMAIN} A record first: the address"
      echo "        goes back to the cloud, and whoever is given it next would receive the domain's mail."
    else
      echo "deploy: nothing was changed. SSH would be allowed from ${TF_VAR_ssh_source}."
    fi
    echo "deploy: to apply exactly this plan: $0 --apply"
    ;;
  apply)
    account
    [[ -f "$PLAN" && -s "$PLANNED_FOR" ]] || die "no saved plan; run '$0' first and read it"
    # A plan made before the last edit describes a change nobody has read.
    newer="$(find "$DIR" "$HERE/modules" -type f -newer "$PLAN" -print -quit)"
    [[ -z "$newer" ]] || die "$newer changed after the plan was made; run '$0' again and read the new plan"
    planned_account="$(sed -n 1p "$PLANNED_FOR")"
    planned_mode="$(sed -n 2p "$PLANNED_FOR")"
    [[ "$ACCOUNT" == "$planned_account" ]] || die "the saved plan is for another account than the one signed in now; run '$0' again and read the new plan"
    # A saved plan carries the values it was planned with, and OpenTofu refuses
    # it when the environment gives a different one, so an apply passes none.
    env -u TF_VAR_ssh_public_key -u TF_VAR_ssh_source "$TOOL" -chdir="$DIR" apply -input=false "$PLAN"
    rm -f "$PLAN" "$PLANNED_FOR"
    if [[ "$planned_mode" == destroy ]]; then
      echo "deploy: the host is gone. If the domain's MX record or the mail.${DOMAIN} A record"
      echo "        still exists, remove it now: the address is no longer yours."
      exit 0
    fi
    host
    start_server
    echo
    echo "The host is up at ${IP}."
    records
    echo "Read its mail with: $0 --tunnel"
    ;;
  update)
    host
    start_server
    ;;
  check)
    host
    echo "The door at ${IP}:"
    status=0
    probe || status=1
    records
    exit "$status"
    ;;
  tunnel)
    host
    PORT="${EMAIL_TUNNEL_PORT:-8025}"
    echo "The host's inbox is at http://127.0.0.1:${PORT}/ and its MCP endpoint at http://127.0.0.1:${PORT}/mcp"
    echo "while this runs. Ctrl-C closes it."
    exec ssh -N -o StrictHostKeyChecking=accept-new -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
      -L "127.0.0.1:${PORT}:127.0.0.1:8025" "${LOGIN}@${IP}"
    ;;
esac
