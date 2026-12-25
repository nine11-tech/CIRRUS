#!/bin/sh
# S03-17: the CIRRUS gateway CA and the certificate Traefik serves on websecure.
#
#   gateway-cert.sh ca CA_DIR SAN...                 make the CA (CA_DIR must be empty)
#   gateway-cert.sh issue CA_DIR OUT_DIR SAN...      issue the gateway certificate (OUT_DIR empty)
#
# SAN is IP:<address> (IPv4 or IPv6), one per argument, at least one: the gateway's floating
# IP. Nothing here knows the address: it is given at issue time, and the same list must be
# given to `ca` and to `issue`. Clients open the gateway by that IP, never by a host name.
#
# The CA is IP-only. Its nameConstraints (RFC 5280, critical) permit exactly the given
# addresses, each with a full mask (/32 for IPv4, /128 for IPv6, so one address and no
# neighbour), and no DNS name at all: DNS names under the reserved `invalid.` (RFC 6761) are
# both permitted and excluded, which leaves none, and a hostname-like subject CN is held to the
# same rule by OpenSSL. DNS: arguments are refused. A DNS constraint is a subtree (adding labels
# on the left stays inside it, so a CA for gateway.example could sign x.gateway.example); a host
# name could be added later only with that limit documented. With serverAuth only, a browser or
# uploader that trusts this CA trusts it for the gateway's IP only. TLS clients match a server
# by its DNS and IP SANs (and CN), not by URI or email SANs, which are left unconstrained.
#
# Output (PEM):
#   CA_DIR/ca.pem    the CA certificate: the only trust anchor clients get (public)
#   CA_DIR/ca.key    its private key, mode 0600. It stays on the integration host: never in
#                    git, never in a Secret, never copied to a client.
#   OUT_DIR/tls.crt  the gateway certificate, OUT_DIR/tls.key its PKCS#8 key (mode 0600):
#                    the two keys of the kubernetes.io/tls Secret cirrus-gateway-tls.
#
# Keys are ECDSA P-256, signatures SHA-256. The CA lasts CIRRUS_CA_DAYS (default 30, at most
# 90), the certificate CIRRUS_CERT_DAYS (default 7, at most 30): reissue it, not the CA, when
# it runs out. Leaf: CA:FALSE, keyUsage digitalSignature, extendedKeyUsage serverAuth, the
# SANs exactly as given, subject CN "CIRRUS gateway" (not a host name; clients match SANs).
# Before it reports success, `issue` checks the certificate with `openssl verify -x509_strict
# -purpose sslserver` against the CA, once with -verify_ip per SAN.
# Directories inside a git repository are refused; only git's "not a git repository" answer
# counts as outside (without git, set CIRRUS_CERT_NO_GIT=1 on a machine that has no clone).
# Needs OpenSSL 3 (the pinned Python image has it).
set -eu
umask 077

usage() {
    echo "usage: $0 ca CA_DIR SAN... | $0 issue CA_DIR OUT_DIR SAN...   (SAN: IP:<address>)" >&2
    exit 2
}

fail() {
    echo "$*" >&2
    exit 2
}

days() {  # days VALUE DEFAULT MAX: a whole number of days, 1..MAX
    value="${1:-$2}"
    case "$value" in ''|*[!0-9]*|0*) fail "invalid number of days '$value'" ;; esac
    [ "$value" -le "$3" ] || fail "at most $3 days, got $value"
    printf '%s' "$value"
}

outside_git() {  # outside_git DIR: exit 2 unless git says plainly that DIR is in no repository
    # The CA key must never be committed. Only git's own "not a git repository" answer counts
    # as outside; any other result (inside a work tree or a .git directory, "dubious ownership",
    # another git error) refuses the directory. The C locale keeps the message in English, and
    # discovery may cross file systems, so a repository above a mount point is still found.
    if ! command -v git >/dev/null 2>&1; then
        [ "${CIRRUS_CERT_NO_GIT:-}" = 1 ] && return 0
        fail "git is not installed, so $1 cannot be shown to be outside a repository; install git, or set CIRRUS_CERT_NO_GIT=1 on a machine with no clone"
    fi
    if answer="$(cd "$1" && LC_ALL=C GIT_DISCOVERY_ACROSS_FILESYSTEM=1 git rev-parse --is-inside-work-tree 2>&1)"; then
        fail "$1 is inside a git repository; keep keys outside the repository"
    fi
    case "$answer" in
        *'not a git repository'*) return 0 ;;
        *) fail "git could not show that $1 is outside a repository, so it is refused: $answer" ;;
    esac
}

empty_dir() {
    [ -d "$1" ] || fail "$1 is not a directory"
    [ -z "$(ls -A "$1")" ] || fail "$1 is not empty"
    outside_git "$1"
}

ipv4() {  # ipv4 ADDRESS: exit 0 for a dotted quad with octets 0..255
    case "$1" in ''|*[!0-9.]*|.*|*.|*..*) return 1 ;; esac
    old_ifs="$IFS"; IFS=.
    # shellcheck disable=SC2086
    set -- $1
    IFS="$old_ifs"
    [ $# -eq 4 ] || return 1
    for octet in "$@"; do
        case "$octet" in 0) ;; 0*|????*) return 1 ;; esac
        [ "$octet" -le 255 ] || return 1
    done
}

check_sans() {  # check_sans SAN...: exit 2 on anything but IP: entries, or a repeat
    [ $# -ge 1 ] || usage
    seen=' '
    for san in "$@"; do
        value="${san#*:}"
        case "$san" in
            IP:*)
                case "$value" in
                    *:*) case "$value" in *[!0-9A-Fa-f:]*|*:::*) fail "invalid IPv6 address '$value'" ;; esac ;;
                    *) ipv4 "$value" || fail "invalid IPv4 address '$value'" ;;
                esac ;;
            DNS:*) fail "'$san' refused: the gateway CA is IP-only (a DNS name constraint also permits every name under it); give the floating IP as IP:<address>" ;;
            *) fail "invalid SAN '$san': use IP:<address>" ;;
        esac
        key="$(printf '%s' "$san" | tr '[:upper:]' '[:lower:]')"
        case "$seen" in *" $key "*) fail "SAN '$san' is given twice" ;; esac
        seen="$seen$key "
    done
}

constraints() {  # constraints SAN...: the CA's nameConstraints value (SANs already checked: IP only)
    out='critical'
    for san in "$@"; do
        value="${san#*:}"
        case "$value" in
            *:*) out="$out,permitted;IP:$value/ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff" ;;
            *) out="$out,permitted;IP:$value/255.255.255.255" ;;
        esac
    done
    # No DNS name: a list with no DNS entry would permit every DNS name, and the only one the
    # permitted entry allows, anything under invalid., is excluded again.
    printf '%s' "$out,permitted;DNS:invalid,excluded;DNS:invalid"
}

make_ca() {  # make_ca CA_DIR SAN...
    dir="$1"; shift
    empty_dir "$dir"
    check_sans "$@"
    ca_days="$(days "${CIRRUS_CA_DAYS:-}" 30 90)"
    run="$(openssl rand -hex 4)"
    openssl req -x509 -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 -days "$ca_days" \
        -subj "/O=CIRRUS/CN=CIRRUS gateway CA $run" \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
        -addext 'keyUsage=critical,keyCertSign,cRLSign' \
        -addext 'extendedKeyUsage=serverAuth' \
        -addext "nameConstraints=$(constraints "$@")" \
        -keyout "$dir/ca.key" -out "$dir/ca.pem" 2>/dev/null
    chmod 700 "$dir"
    chmod 600 "$dir/ca.key"
    chmod 644 "$dir/ca.pem"
    echo "CA $dir/ca.pem, valid $ca_days days, for: $*" >&2
}

issue() {  # issue CA_DIR OUT_DIR SAN...
    ca="$1" out="$2"; shift 2
    [ -f "$ca/ca.pem" ] && [ -f "$ca/ca.key" ] || fail "$ca has no ca.pem and ca.key (run: $0 ca $ca SAN...)"
    empty_dir "$out"
    check_sans "$@"
    cert_days="$(days "${CIRRUS_CERT_DAYS:-}" 7 30)"
    sans="$(printf '%s,' "$@")"
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' \
        'extendedKeyUsage=serverAuth' "subjectAltName=${sans%,}" \
        'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' > "$out/tls.ext"
    openssl req -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 \
        -subj '/O=CIRRUS/CN=CIRRUS gateway' -keyout "$out/tls.key" -out "$out/tls.csr" 2>/dev/null
    openssl x509 -req -in "$out/tls.csr" -CA "$ca/ca.pem" -CAkey "$ca/ca.key" -sha256 -days "$cert_days" \
        -set_serial "0x$(openssl rand -hex 16)" -extfile "$out/tls.ext" -out "$out/tls.crt" 2>/dev/null
    rm -f "$out/tls.csr" "$out/tls.ext"
    chmod 600 "$out/tls.key"
    chmod 644 "$out/tls.crt"
    # The CA's name constraints refuse a SAN it was not made for; verify says so here.
    if ! openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.pem" "$out/tls.crt" >/dev/null 2>&1; then
        detail="$(openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.pem" "$out/tls.crt" 2>&1 || true)"
        rm -f "$out/tls.crt" "$out/tls.key"
        fail "the certificate does not verify against $ca/ca.pem (a SAN the CA was not made for?): $detail"
    fi
    # One verify per SAN, judged by the exit status: no OpenSSL output text is parsed.
    for san in "$@"; do
        if ! openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.pem" -verify_ip "${san#*:}" \
                "$out/tls.crt" >/dev/null 2>&1; then
            rm -f "$out/tls.crt" "$out/tls.key"
            fail "the certificate does not match $san"
        fi
    done
    echo "certificate $out/tls.crt, valid $cert_days days, for: $*" >&2
}

openssl version | grep -q '^OpenSSL 3' || { echo "OpenSSL 3 is required" >&2; exit 1; }
[ $# -ge 1 ] || usage
command="$1"; shift
case "$command" in
    ca) [ $# -ge 2 ] || usage; make_ca "$@" ;;
    issue) [ $# -ge 3 ] || usage; issue "$@" ;;
    *) usage ;;
esac
