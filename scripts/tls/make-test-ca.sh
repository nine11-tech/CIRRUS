#!/bin/sh
# S03-17: generate a throwaway test CA, server certificates and an untrusted "rogue" CA.
#
#   make-test-ca.sh OUT_DIR NAME=DNS[,DNS...] ...      write the files into OUT_DIR (must be empty)
#   make-test-ca.sh --tar NAME=DNS[,DNS...] ... > x.tar  write a tar to stdout; nothing stays on disk
#
# Each NAME=DNS,... argument makes one server certificate whose subjectAltName holds exactly
# those DNS names. A NAME that starts with "rogue-" is signed by the rogue CA instead: a
# certificate with plausible names that no CIRRUS client trusts.
#
# Output (all PEM):
#   ca.pem           the test CA certificate (the trust anchor clients get)
#   rogue-ca.pem     the untrusted CA certificate (only for tests that expect a rejection)
#   NAME.pem         the server certificate, NAME.key its PKCS#8 private key (mode 0600)
#
# Keys are ECDSA P-256; certificates are SHA-256 signed, valid for one day (CAs: two days),
# serverAuth only, and the CAs are pathlen:0. Both CA private keys are deleted once the
# server certificates are signed, so nothing can be signed with them afterwards.
# Needs OpenSSL 3 (the pinned postgres image has it; make tls-check runs it there).
set -eu
umask 077

usage() {
    echo "usage: $0 (OUT_DIR | --tar) NAME=DNS[,DNS...] ..." >&2
    exit 2
}

[ $# -ge 2 ] || usage
TAR=0
if [ "$1" = --tar ]; then
    TAR=1
    OUT="$(mktemp -d)"
    trap 'rm -rf "$OUT"' EXIT HUP INT TERM
else
    OUT="$1"
    [ -d "$OUT" ] || { echo "$OUT is not a directory" >&2; exit 2; }
    [ -z "$(ls -A "$OUT")" ] || { echo "$OUT is not empty" >&2; exit 2; }
fi
shift

openssl version | grep -q '^OpenSSL 3' || { echo "OpenSSL 3 is required" >&2; exit 1; }
RUN="$(openssl rand -hex 4)"

make_ca() {  # make_ca FILE-STEM COMMON-NAME
    openssl req -x509 -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 -days 2 \
        -subj "/O=CIRRUS test only/CN=$2 $RUN" \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
        -addext 'keyUsage=critical,keyCertSign,cRLSign' \
        -keyout "$OUT/$1.ca-key" -out "$OUT/$1.pem" 2>/dev/null
}

check_spec() {  # check_spec NAME=DNS,DNS,...: exit 2 on anything but plain names
    name="${1%%=*}"
    [ "$name" != "$1" ] || usage
    case "$name" in
        ''|*[!a-z0-9-]*|ca|rogue-ca) echo "invalid certificate name '$name'" >&2; exit 2 ;;
    esac
    case "${1#*=}" in
        ''|,*|*,|*,,*|*[!A-Za-z0-9.,-]*) echo "invalid DNS names '${1#*=}' for $name" >&2; exit 2 ;;
    esac
}

make_server() {  # make_server NAME DNS,DNS,... CA-STEM
    first="${2%%,*}"
    sans="DNS:$(printf '%s' "$2" | sed 's/,/,DNS:/g')"
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' \
        'extendedKeyUsage=serverAuth' "subjectAltName=$sans" \
        'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' > "$OUT/$1.ext"
    openssl req -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 \
        -subj "/O=CIRRUS test only/CN=$first" -keyout "$OUT/$1.key" -out "$OUT/$1.csr" 2>/dev/null
    openssl x509 -req -in "$OUT/$1.csr" -CA "$OUT/$3.pem" -CAkey "$OUT/$3.ca-key" -sha256 -days 1 \
        -set_serial "0x$(openssl rand -hex 16)" -extfile "$OUT/$1.ext" -out "$OUT/$1.pem" 2>/dev/null
    rm -f "$OUT/$1.csr" "$OUT/$1.ext"
}

# Check every argument before anything is written.
for spec in "$@"; do
    check_spec "$spec"
done

make_ca ca 'CIRRUS S03-17 test CA'
make_ca rogue-ca 'CIRRUS S03-17 untrusted rogue CA'
for spec in "$@"; do
    name="${spec%%=*}"
    case "$name" in
        rogue-*) make_server "$name" "${spec#*=}" rogue-ca ;;
        *) make_server "$name" "${spec#*=}" ca ;;
    esac
done
rm -f "$OUT/ca.ca-key" "$OUT/rogue-ca.ca-key"
chmod 600 "$OUT"/*.key
chmod 644 "$OUT"/*.pem

if [ "$TAR" = 1 ]; then
    tar -C "$OUT" -cf - .
fi
