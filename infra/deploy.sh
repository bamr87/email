#!/usr/bin/env bash
# ============================================================================
# infra/deploy.sh — the email server's host on Azure (infra/azure/, in Bicep)
# and the server on it. Run by whoever owns the Azure subscription, signed in
# as themselves (az login); CI never runs it (ci.yml only builds the Bicep).
#
#   infra/deploy.sh             # plan: what would change in Azure (a what-if); saved for --apply
#   infra/deploy.sh --apply     # deploy exactly what that plan showed, then start the server on the host
#   infra/deploy.sh --update    # only restart the server: a new version, or a changed server.env
#   infra/deploy.sh --check     # does the door answer, and does DNS point at it
#   infra/deploy.sh --tunnel    # the host's inbox, API and MCP on http://127.0.0.1:8025
#   infra/deploy.sh --destroy   # plan removing everything; --apply then removes it
#
#   --ref REF        the branch, tag or commit the host runs (default: main)
#
# Inputs: infra/azure/parameters.json (region, names, size, budget) and
# infra/server.env (the server's own settings), and from the environment:
#   EMAIL_SSH_PUBLIC_KEY_FILE  the key allowed to log in (default: ~/.ssh/id_ed25519.pub, then id_rsa.pub)
#   EMAIL_SSH_FROM             who may reach SSH, as CIDR (default: the public address of this machine)
#   EMAIL_REPO_URL             the repository the host clones (default: https://github.com/bamr87/email)
#   EMAIL_TUNNEL_PORT          the local port --tunnel listens on (default: 8025)
#   EMAIL_INFRA_STATE          where the saved plan lives (default: ~/.local/state/email-infra)
#
# A plan is the compiled template and its parameter values, saved as they were
# when the what-if ran. --apply deploys those files, and refuses when the Bicep
# changed after them or when another subscription is signed in: a change after
# the plan needs a new plan that someone has read. Nothing else is kept on this
# machine: where the host is, is asked of Azure each time.
# ============================================================================
set -euo pipefail

usage() { sed -n '2,/^# =====/p' "${BASH_SOURCE[0]}" | sed -n 's/^#   //p'; }
die() {
  echo "deploy: $*" >&2
  exit 1
}

MODE=plan
REF=main
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply | --update | --check | --tunnel | --destroy) MODE="${1#--}" ;;
    --ref)
      [[ $# -ge 2 ]] || die "$1 needs a value"
      REF="$2"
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
DIR="$HERE/azure"
TEMPLATE="$DIR/main.bicep"
PARAMS="$DIR/parameters.json"
FIRST_BOOT="$HERE/cloud-init.yml"
SERVER_ENV="$HERE/server.env"
REPO="${EMAIL_REPO_URL:-https://github.com/bamr87/email}"

command -v az >/dev/null 2>&1 || die "the az CLI is required (https://aka.ms/azcli)"

setting() { sed -n "s/^$1=//p" "$SERVER_ENV" | tail -1; }
DOMAIN="$(setting EMAIL_DOMAIN)"
[[ -n "$DOMAIN" ]] || die "server.env sets no EMAIL_DOMAIN: the host would take mail for no real domain"
ACCEPTED="$(setting EMAIL_INBOUND_DOMAINS)"
ACCEPTED="${ACCEPTED:-$DOMAIN}"
# These two are written into a script that runs as root on the host.
[[ "$REF" =~ ^[A-Za-z0-9._/-]+$ ]] || die "--ref takes a branch, tag or commit, got '$REF'"
[[ "$REPO" =~ ^https://[A-Za-z0-9._/-]+$ ]] || die "EMAIL_REPO_URL must be an https:// address, got '$REPO'"

# A name is written once, in parameters.json, and read from there.
param() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["parameters"][sys.argv[2]]["value"])' "$PARAMS" "$1"; }
LOCATION="$(param location)"
RG="$(param resourceGroupName)"
NAME="$(param name)"

STATE_DIR="${EMAIL_INFRA_STATE:-$HOME/.local/state/email-infra}"
BUILT="$STATE_DIR/$NAME.template.json"   # main.bicep, compiled when the plan was made
GIVEN="$STATE_DIR/$NAME.parameters.json" # every parameter value the plan was made with
PLANNED="$STATE_DIR/$NAME.plan"          # line 1: the subscription it was made for; line 2: plan or destroy

# Sign-in, and the subscription everything is created in. It is never written
# in the repository: it is whatever the person running this is signed in to.
account() {
  ACCOUNT="$(az account show --query id -o tsv 2>/dev/null || true)"
  [[ -n "$ACCOUNT" ]] || die "not signed in to Azure; run: az login"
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
  [[ "$from" != */0 ]] || die "EMAIL_SSH_FROM must not be the whole internet: SSH reaches the inbox"
  echo "$from"
}

# The start date of the budget that exists, or nothing while there is none.
# Azure refuses a deployment that would move it, and main.bicep's default is
# the current month, so from the second month on the existing date is passed.
budget_start() {
  az rest --method get --subscription "$ACCOUNT" \
    --url "https://management.azure.com/subscriptions/${ACCOUNT}/resourceGroups/${RG}/providers/Microsoft.Consumption/budgets?api-version=2023-11-01" \
    --query 'value[0].properties.timePeriod.startDate' -o tsv 2>/dev/null || true
}

# The host as Azure has it now. The resource group holds only this host, so
# its one VM is the host.
host() {
  local found
  account
  found="$(az vm list --subscription "$ACCOUNT" --resource-group "$RG" --show-details \
    --query '[0].[publicIps, osProfile.adminUsername]' -o tsv 2>/dev/null || true)"
  IP="${found%%$'\t'*}"
  LOGIN="${found##*$'\t'}"
  [[ "$IP" =~ ^[0-9]+(\.[0-9]+){3}$ && -n "$LOGIN" ]] || die "there is no host yet; run: $0, read the plan, then: $0 --apply"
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
  plan)
    account
    mkdir -p "$STATE_DIR"
    # A plan that fails leaves nothing an --apply could pick up.
    rm -f "$BUILT" "$GIVEN" "$PLANNED"
    KEY="$(ssh_key)"
    FROM="$(ssh_from)"
    az bicep build --file "$TEMPLATE" --outfile "$BUILT"
    python3 - "$PARAMS" "$GIVEN" "$KEY" "$FROM" "$(budget_start)" <<'PY'
import json
import sys

source, target, key, ssh_from, budget_start = sys.argv[1:6]
with open(source, encoding="utf-8") as handle:
    document = json.load(handle)
document["parameters"]["sshPublicKey"] = {"value": key}
document["parameters"]["sshSource"] = {"value": ssh_from}
if budget_start:
    document["parameters"]["budgetStartDate"] = {"value": budget_start}
with open(target, "w", encoding="utf-8") as handle:
    json.dump(document, handle, indent=2)
PY
    az deployment sub what-if --subscription "$ACCOUNT" --name "$NAME" --location "$LOCATION" \
      --template-file "$BUILT" --parameters "@$GIVEN"
    printf '%s\n%s\n' "$ACCOUNT" plan >"$PLANNED"
    echo
    echo "deploy: nothing was changed. SSH would be allowed from ${FROM}."
    echo "deploy: to deploy exactly this plan: $0 --apply"
    ;;
  destroy)
    account
    mkdir -p "$STATE_DIR"
    rm -f "$BUILT" "$GIVEN" "$PLANNED"
    az group show --subscription "$ACCOUNT" --name "$RG" --output none 2>/dev/null || die "there is no resource group ${RG} in this subscription: nothing to remove"
    echo "The resource group ${RG} and everything in it would be DELETED:"
    az resource list --subscription "$ACCOUNT" --resource-group "$RG" --query '[].{name:name, type:type}' --output table
    printf '%s\n%s\n' "$ACCOUNT" destroy >"$PLANNED"
    echo
    echo "deploy: nothing was changed. This plan REMOVES the host, its budget and the mail stored on it."
    echo "deploy: remove the domain's MX record and the mail.${DOMAIN} A record first: the address"
    echo "        goes back to Azure, and whoever is given it next would receive the domain's mail."
    echo "deploy: to carry it out: $0 --apply"
    ;;
  apply)
    account
    [[ -s "$PLANNED" ]] || die "no saved plan; run '$0' first and read it"
    planned_account="$(sed -n 1p "$PLANNED")"
    planned_mode="$(sed -n 2p "$PLANNED")"
    [[ "$ACCOUNT" == "$planned_account" ]] || die "the saved plan is for another subscription than the one signed in now; run '$0' again and read the new plan"
    if [[ "$planned_mode" == destroy ]]; then
      az group delete --subscription "$ACCOUNT" --name "$RG" --yes
      rm -f "$PLANNED"
      echo "deploy: the host is gone. If the domain's MX record or the mail.${DOMAIN} A record"
      echo "        still exists, remove it now: the address is no longer yours."
      exit 0
    fi
    [[ -s "$BUILT" && -s "$GIVEN" ]] || die "the saved plan is incomplete; run '$0' again and read the new plan"
    # A plan made before the last edit describes a change nobody has read.
    newer="$(find "$DIR" "$FIRST_BOOT" -type f -newer "$PLANNED" -print -quit)"
    [[ -z "$newer" ]] || die "$newer changed after the plan was made; run '$0' again and read the new plan"
    az deployment sub create --subscription "$ACCOUNT" --name "$NAME" --location "$LOCATION" \
      --template-file "$BUILT" --parameters "@$GIVEN" \
      --query '{state: properties.provisioningState, address: properties.outputs.publicAddress.value}' --output table
    rm -f "$BUILT" "$GIVEN" "$PLANNED"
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
