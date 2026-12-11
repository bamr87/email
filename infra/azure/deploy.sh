#!/usr/bin/env bash
# ============================================================================
# infra/azure/deploy.sh — the email server's host on Azure (main.bicep) and the
# server on it. Run by whoever owns the subscription, with the az CLI signed
# in; CI never runs it (ci.yml only builds the Bicep).
#
#   infra/azure/deploy.sh             # what-if: what would change in Azure
#   infra/azure/deploy.sh --apply     # create or change the host, then start the server
#   infra/azure/deploy.sh --update    # only restart the server: a new version, or a changed server.env
#   infra/azure/deploy.sh --check     # does the door answer, and does DNS point at it
#   infra/azure/deploy.sh --tunnel    # the inbox, API and MCP of the host on http://127.0.0.1:8025
#   infra/azure/deploy.sh --destroy   # what would be deleted; with --yes, delete it
#
#   --ref REF   the branch, tag or commit the host runs (default: main)
#
# Inputs: parameters.json (Azure names and sizes) and server.env (the server's
# own settings) beside this file, and from the environment:
#   EMAIL_SSH_PUBLIC_KEY_FILE  the key allowed to log in (default: ~/.ssh/id_ed25519.pub, then id_rsa.pub)
#   EMAIL_SSH_FROM             who may reach SSH, as CIDR, or `none` for nobody
#                              (default: the public address of the machine this runs on)
#   EMAIL_REPO_URL             the repository the host clones (default: https://github.com/bamr87/email)
#   EMAIL_TUNNEL_PORT          the local port --tunnel listens on (default: 8025)
# ============================================================================
set -euo pipefail

usage() { sed -n '2,/^# =====.*$/p' "${BASH_SOURCE[0]}" | sed -n '/^#   /p' | sed 's/^#   //'; }
die() { echo "deploy: $*" >&2; exit 1; }

MODE=plan
REF="main"
YES=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply | --update | --check | --tunnel | --destroy) MODE="${1#--}" ;;
    --ref)
      [[ $# -ge 2 ]] || die "--ref needs a branch, tag or commit"
      REF="$2"
      shift
      ;;
    --yes) YES=1 ;;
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
PARAMS="$HERE/parameters.json"
SERVER_ENV="$HERE/server.env"
REPO="${EMAIL_REPO_URL:-https://github.com/bamr87/email}"
DEPLOYMENT=email-host

command -v az >/dev/null 2>&1 || die "the az CLI is required (https://aka.ms/azcli)"
az account show >/dev/null 2>&1 || die "not signed in; run: az login"

param() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["parameters"][sys.argv[2]]["value"])' "$PARAMS" "$1"; }
setting() { sed -n "s/^$1=//p" "$SERVER_ENV" | tail -1; }

LOCATION="$(param location)"
RG="$(param resourceGroupName)"
VM="$(param vmName)"
DOMAIN="$(setting EMAIL_DOMAIN)"
[[ -n "$DOMAIN" ]] || die "server.env sets no EMAIL_DOMAIN: the host would take mail for no real domain"
ACCEPTED="$(setting EMAIL_INBOUND_DOMAINS)"
ACCEPTED="${ACCEPTED:-$DOMAIN}"
# These two are written into a script that runs as root on the host.
[[ "$REF" =~ ^[A-Za-z0-9._/-]+$ ]] || die "--ref takes a branch, tag or commit, got '$REF'"
[[ "$REPO" =~ ^https://[A-Za-z0-9._/-]+$ ]] || die "EMAIL_REPO_URL must be an https:// address, got '$REPO'"

# The host's public address, or nothing while it does not exist.
address() { az network public-ip show --resource-group "$RG" --name "${VM}-ip" --query ipAddress -o tsv 2>/dev/null || true; }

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
  [[ "$from" == none ]] && return 0
  if [[ -z "$from" ]]; then
    # Google's name servers answer this name with the address that asked.
    from="$(dig -4 +short TXT o-o.myaddr.l.google.com @ns1.google.com 2>/dev/null | tr -d '"' | head -1 || true)"
    [[ "$from" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || die "could not find this machine's public address; set EMAIL_SSH_FROM to a CIDR, or to none"
  fi
  [[ "$from" =~ ^[0-9]+(\.[0-9]+){3}(/[0-9]+)?$ ]] || die "EMAIL_SSH_FROM must be an IPv4 address or CIDR, or none; got '$from'"
  [[ "$from" == */* ]] || from="$from/32"
  echo "$from"
}

# Put the repository at $REF on the host and (re)start the server there.
start_server() {
  local script out
  grep -qx 'FLEETMAIL_SERVER_ENV' "$SERVER_ENV" && die "server.env must not hold the line FLEETMAIL_SERVER_ENV"
  script="$(mktemp "${TMPDIR:-/tmp}/email-host-up.XXXXXX")"
  # shellcheck disable=SC2064  # the path is fixed now, on purpose
  trap "rm -f '$script'" EXIT
  {
    echo '#!/bin/sh'
    echo "EMAIL_REPO='${REPO}'"
    echo "EMAIL_REF='${REF}'"
    echo 'export EMAIL_REPO EMAIL_REF'
    echo 'mkdir -p /etc/email'
    echo "cat > /etc/email/server.env <<'FLEETMAIL_SERVER_ENV'"
    cat "$SERVER_ENV"
    echo 'FLEETMAIL_SERVER_ENV'
    sed '1{/^#!/d;}' "$HERE/host-up.sh"
  } >"$script"
  echo "deploy: starting ${REPO} at ${REF} on ${VM} for ${ACCEPTED} (the first time takes several minutes)"
  out="$(az vm run-command invoke --resource-group "$RG" --name "$VM" --command-id RunShellScript \
    --scripts "@${script}" --query 'value[0].message' -o tsv)"
  printf '%s\n' "$out"
  grep -qx 'host-up: OK' <<<"$out" || die "the server did not start on the host (its output is above)"
}

# What the domain's DNS must say, and whether it says it yet.
records() {
  local ip="$1" name mx
  echo "DNS records, where ${DOMAIN}'s DNS is hosted:"
  printf '  %-28s A    %s\n' "mail.${DOMAIN}." "$ip"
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
  python3 - "$1" "${ACCEPTED%%,*}" <<'PY'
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
print(f"  answers on port 25:        yes")
print(f"  offers encryption:         {'yes' if encrypted else 'NO'}")
print(f"  mail for {domain}:".ljust(29) + ("accepted" if own == 250 else f"REFUSED ({own})"))
print(f"  mail for any other domain: " + ("refused" if other != 250 else "ACCEPTED: the door is open to the world"))
sys.exit(0 if own == 250 and other != 250 else 1)
PY
}

case "$MODE" in
  plan | apply)
    KEY="$(ssh_key)"
    FROM="$(ssh_from)"
    ARGS=(--location "$LOCATION" --template-file "$HERE/main.bicep" --parameters "@${PARAMS}"
      sshPublicKey="$KEY" sshSource="$FROM")
    if [[ "$MODE" == plan ]]; then
      az deployment sub what-if --name "$DEPLOYMENT" "${ARGS[@]}"
      echo
      echo "Nothing changed. Run again with --apply to make these changes; it then"
      echo "starts ${REPO} at ${REF} on the host, taking mail for ${ACCEPTED}."
      echo "SSH would be allowed from: ${FROM:-nobody}"
      exit 0
    fi
    az deployment sub create --name "$DEPLOYMENT" "${ARGS[@]}" --query properties.provisioningState -o tsv
    start_server
    IP="$(address)"
    echo
    echo "The host is up at ${IP}. SSH is allowed from: ${FROM:-nobody}"
    records "$IP"
    echo "Read its mail with: $0 --tunnel"
    ;;
  update)
    [[ -n "$(address)" ]] || die "there is no host yet; run: $0 --apply"
    start_server
    ;;
  check)
    IP="$(address)"
    [[ -n "$IP" ]] || die "there is no host yet; run: $0 --apply"
    echo "The door at ${IP}:"
    status=0
    probe "$IP" || status=1
    records "$IP"
    exit "$status"
    ;;
  tunnel)
    IP="$(address)"
    [[ -n "$IP" ]] || die "there is no host yet; run: $0 --apply"
    LOGIN="$(az vm show --resource-group "$RG" --name "$VM" --query osProfile.adminUsername -o tsv)"
    PORT="${EMAIL_TUNNEL_PORT:-8025}"
    echo "The host's inbox is at http://127.0.0.1:${PORT}/ and its MCP endpoint at http://127.0.0.1:${PORT}/mcp"
    echo "while this runs. Ctrl-C closes it."
    exec ssh -N -o ExitOnForwardFailure=yes -L "127.0.0.1:${PORT}:127.0.0.1:8025" "${LOGIN}@${IP}"
    ;;
  destroy)
    az group show --name "$RG" >/dev/null 2>&1 || die "there is no resource group ${RG}"
    if [[ "$YES" != 1 ]]; then
      az resource list --resource-group "$RG" --query '[].{name:name, type:type}' -o table
      echo
      echo "Nothing deleted. Run again with --destroy --yes to delete the resource group"
      echo "${RG} and everything above, the stored mail included."
      echo "Remove the domain's MX record and the mail.${DOMAIN} A record first: the address"
      echo "goes back to Azure, and whoever is given it next would receive the domain's mail."
    else
      az group delete --name "$RG" --yes
      echo "Deleted ${RG}. If the domain's MX record or the mail.${DOMAIN} A record still"
      echo "exists, remove it now: the address is no longer yours."
    fi
    ;;
esac
