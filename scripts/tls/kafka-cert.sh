#!/bin/sh
# S03-22: the CIRRUS Kafka CA and the broker certificate of the release chart (S03-17 TLS).
#
#   kafka-cert.sh names [NAMESPACE]                  print the broker's DNS names, one per line
#   kafka-cert.sh ca CA_DIR [NAMESPACE]              make the CA (CA_DIR must be empty)
#   kafka-cert.sh issue CA_DIR OUT_DIR [NAMESPACE]   issue the broker keystore (OUT_DIR empty)
#
# NAMESPACE is the release namespace, default cirrus; give the same one to `ca` and `issue`.
# The names are the in-cluster names the chart's Kafka clients and the broker itself use
# (scripts/tls/kafka_cert_check.py compares them with the rendered chart):
#   cirrus-kafka                                     KAFKA_BOOTSTRAP_SERVERS of attendance and
#                                                    notifications, and the topic Job's bootstrap
#   cirrus-kafka.NAMESPACE.svc.cluster.local         the recognition worker's and KEDA's bootstrap
#   cirrus-kafka-0.cirrus-kafka.NAMESPACE.svc.cluster.local
#                                                    the advertised (and inter-broker) listener
# The KRaft controller listener is plaintext on the pod's loopback (localhost:9093), so it
# needs no name. No IP address is named: clients never connect to the broker by IP.
#
# S03-23 (#60), the opt-in HA chart (ha.enabled): set CIRRUS_KAFKA_BROKERS=3 (1 to 3, default 1)
# for one keystore that every broker presents, also naming cirrus-kafka-1 and cirrus-kafka-2
# (cirrus-kafka-N.cirrus-kafka.NAMESPACE.svc.cluster.local). There the controller listener is TLS
# on the pod names too, and the clients bootstrap from all of them. Unset, the output is the x1
# chart's three names, as before.
#
# The CA is DNS-only. Its nameConstraints (RFC 5280, critical) permit two DNS subtrees,
# cirrus-kafka and cirrus-kafka.NAMESPACE.svc.cluster.local, and exclude every IPv4 and IPv6
# address. A DNS constraint is a subtree, not one name: adding labels on the left stays inside
# it. So this CA can also sign x.cirrus-kafka and any x.cirrus-kafka.NAMESPACE.svc.cluster.local,
# such as another broker pod's name (cirrus-kafka-1...). Those names resolve only inside the
# cluster, to the cirrus-kafka Service or its pods; a certificate for any other name, or for an
# IP address, does not verify against this CA. With serverAuth only, a client that trusts this
# CA trusts it for the broker's names only. TLS clients match a server by its DNS and IP SANs
# (and CN), not by URI or email SANs, which are left unconstrained.
#
# Output (PEM):
#   CA_DIR/ca.pem        the CA certificate (public): the ConfigMap cirrus-kafka-ca, key ca.pem
#   CA_DIR/ca.key        its private key, mode 0600. It stays with the operator: never in git,
#                        never in a Secret, never in OUT_DIR, never copied to the cluster.
#   OUT_DIR/keystore.pem the broker's unencrypted PKCS#8 private key followed by its
#                        certificate, mode 0600: the Secret cirrus-kafka-tls, key keystore.pem
#                        (infrastructure/kubernetes/README.md, "Kafka takes TLS only")
#   OUT_DIR/ca.pem       a copy of CA_DIR/ca.pem, so OUT_DIR holds everything the cluster gets
#
# Keys are ECDSA P-256, signatures SHA-256. The CA lasts CIRRUS_CA_DAYS (default 30, at most
# 90), the certificate CIRRUS_CERT_DAYS (default 7, at most 30): reissue it, not the CA, when
# it runs out, and restart the broker (a new keystore takes effect on restart). Leaf: CA:FALSE,
# keyUsage digitalSignature, extendedKeyUsage serverAuth, the three names exactly, subject CN
# "CIRRUS Kafka broker" (not a host name; clients match SANs). Before it reports success,
# `issue` checks the certificate with `openssl verify -x509_strict -purpose sslserver` against
# the CA, once with -verify_hostname per name, and checks that the key in keystore.pem is the
# certificate's key.
# Directories inside a git repository are refused; only git's "not a git repository" answer
# counts as outside (without git, set CIRRUS_CERT_NO_GIT=1 on a machine that has no clone).
# Needs OpenSSL 3 (the pinned Python image has it).
set -eu
umask 077

usage() {
    echo "usage: $0 names [NAMESPACE] | $0 ca CA_DIR [NAMESPACE] | $0 issue CA_DIR OUT_DIR [NAMESPACE]" >&2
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
    # As in gateway-cert.sh: only git's own "not a git repository" answer counts as outside.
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

namespace() {  # namespace [VALUE]: a Kubernetes namespace name (RFC 1123 label), default cirrus
    value="${1:-cirrus}"
    case "$value" in
        *[!a-z0-9-]*|-*|*-) fail "invalid namespace '$value'" ;;
    esac
    [ "${#value}" -le 63 ] || fail "invalid namespace '$value'"
    printf '%s' "$value"
}

brokers() {  # brokers: CIRRUS_KAFKA_BROKERS, a whole number 1..3, default 1
    value="${CIRRUS_KAFKA_BROKERS:-1}"
    case "$value" in 1|2|3) printf '%s' "$value" ;; *) fail "CIRRUS_KAFKA_BROKERS must be 1, 2 or 3, got '$value'" ;; esac
}

names() {  # names NAMESPACE: the broker's DNS names, one per line
    count="$(brokers)"
    printf '%s\n' cirrus-kafka "cirrus-kafka.$1.svc.cluster.local"
    index=0
    while [ "$index" -lt "$count" ]; do
        printf '%s\n' "cirrus-kafka-$index.cirrus-kafka.$1.svc.cluster.local"
        index=$((index + 1))
    done
}

constraints() {  # constraints NAMESPACE: the CA's nameConstraints value
    # Two DNS subtrees; the pod name is inside the second. Mask 0 excludes every address of
    # each family, so no IP SAN verifies.
    printf '%s' "critical,permitted;DNS:cirrus-kafka,permitted;DNS:cirrus-kafka.$1.svc.cluster.local"
    printf '%s' ',excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:::/::'
}

make_ca() {  # make_ca CA_DIR NAMESPACE
    dir="$1" ns="$2"
    empty_dir "$dir"
    ca_days="$(days "${CIRRUS_CA_DAYS:-}" 30 90)"
    run="$(openssl rand -hex 4)"
    openssl req -x509 -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 -days "$ca_days" \
        -subj "/O=CIRRUS/CN=CIRRUS Kafka CA $run" \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
        -addext 'keyUsage=critical,keyCertSign,cRLSign' \
        -addext 'extendedKeyUsage=serverAuth' \
        -addext "nameConstraints=$(constraints "$ns")" \
        -keyout "$dir/ca.key" -out "$dir/ca.pem" 2>/dev/null
    chmod 700 "$dir"
    chmod 600 "$dir/ca.key"
    chmod 644 "$dir/ca.pem"
    echo "CA $dir/ca.pem, valid $ca_days days, for the Kafka broker in namespace $ns" >&2
}

issue() {  # issue CA_DIR OUT_DIR NAMESPACE
    ca="$1" out="$2" ns="$3"
    [ -f "$ca/ca.pem" ] && [ -f "$ca/ca.key" ] || fail "$ca has no ca.pem and ca.key (run: $0 ca $ca)"
    empty_dir "$out"
    cert_days="$(days "${CIRRUS_CERT_DAYS:-}" 7 30)"
    sans="$(names "$ns" | sed 's/^/DNS:/' | paste -sd, -)"
    # The broker key is written to work first: remove it on every exit, also after Ctrl-C (INT),
    # TERM or HUP. A POSIX sh runs no EXIT trap when a signal kills it, so each signal exits instead.
    work=""
    trap '[ -z "$work" ] || rm -rf "$work"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
    work="$(mktemp -d)"
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' \
        'extendedKeyUsage=serverAuth' "subjectAltName=$sans" \
        'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' > "$work/broker.ext"
    openssl req -new -noenc -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 \
        -subj '/O=CIRRUS/CN=CIRRUS Kafka broker' -keyout "$work/broker.key" -out "$work/broker.csr" 2>/dev/null
    openssl x509 -req -in "$work/broker.csr" -CA "$ca/ca.pem" -CAkey "$ca/ca.key" -sha256 -days "$cert_days" \
        -set_serial "0x$(openssl rand -hex 16)" -extfile "$work/broker.ext" -out "$work/broker.pem" 2>/dev/null
    # The CA's name constraints refuse a name it was not made for; verify says so here.
    if ! openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.pem" "$work/broker.pem" >/dev/null 2>&1; then
        detail="$(openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.pem" "$work/broker.pem" 2>&1 || true)"
        fail "the certificate does not verify against $ca/ca.pem (a CA for another namespace?): $detail"
    fi
    # One verify per name, judged by the exit status: no OpenSSL output text is parsed.
    for name in $(names "$ns"); do
        openssl verify -x509_strict -purpose sslserver -CAfile "$ca/ca.pem" -verify_hostname "$name" \
            "$work/broker.pem" >/dev/null 2>&1 || fail "the certificate does not match $name"
    done
    # PKCS#8, unencrypted ("BEGIN PRIVATE KEY"): the form Kafka's PEM keystore reads.
    openssl pkey -in "$work/broker.key" -out "$work/broker.p8" 2>/dev/null
    [ "$(openssl pkey -in "$work/broker.p8" -pubout 2>/dev/null)" = "$(openssl x509 -in "$work/broker.pem" -noout -pubkey)" ] \
        || fail "the broker key does not match its certificate"
    cat "$work/broker.p8" "$work/broker.pem" > "$out/keystore.pem"
    cp "$ca/ca.pem" "$out/ca.pem"
    chmod 700 "$out"
    chmod 600 "$out/keystore.pem"
    chmod 644 "$out/ca.pem"
    echo "keystore $out/keystore.pem and CA $out/ca.pem, valid $cert_days days, for: $(names "$ns" | paste -sd' ' -)" >&2
}

openssl version | grep -q '^OpenSSL 3' || { echo "OpenSSL 3 is required" >&2; exit 1; }
[ $# -ge 1 ] || usage
command="$1"; shift
brokers >/dev/null  # refuse a bad CIRRUS_KAFKA_BROKERS before anything is written
case "$command" in
    names) [ $# -le 1 ] || usage; ns="$(namespace "${1:-}")"; names "$ns" ;;
    ca) [ $# -ge 1 ] && [ $# -le 2 ] || usage; ns="$(namespace "${2:-}")"; make_ca "$1" "$ns" ;;
    issue) [ $# -ge 2 ] && [ $# -le 3 ] || usage; ns="$(namespace "${3:-}")"; issue "$1" "$2" "$ns" ;;
    *) usage ;;
esac
