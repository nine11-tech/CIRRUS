"""S03-22: boot the TLS fixture's pinned PostgreSQL on empty tmpfs, without a cluster.

The installer and entrypoint run sequentially as the pod user. Helm checks the volume
wiring separately. All keys, data and credentials are disposable and stay in the container.
"""
import subprocess

import k8s_render as chart

PROBE = r'''
set -eu
umask 077
mkdir -p /run/postgresql /run/cirrus/secrets /run/cirrus/secret-sources/postgres_tls_cert \
    /run/cirrus/secret-sources/postgres_tls_key /etc/cirrus/postgres-hba /etc/cirrus/postgres-ca
printf '%s\n' "$1" > /etc/cirrus/postgres-hba/pg_hba.conf
for name in cirrus-postgres unrelated; do
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 \
        -subj "/CN=$name" -addext "subjectAltName=DNS:$name" \
        -keyout "/tmp/$name.key" -out "/tmp/$name.crt"
done
cp /tmp/cirrus-postgres.crt /etc/cirrus/postgres-ca/ca.crt
cp /tmp/cirrus-postgres.crt /run/cirrus/secret-sources/postgres_tls_cert/value
cp /tmp/cirrus-postgres.key /run/cirrus/secret-sources/postgres_tls_key/value
sh -c "$2"
shift 2
for file in /run/cirrus/secrets/postgres_tls_key /run/cirrus/secrets/postgres_tls_cert; do
    test "$(stat -c %u:%a "$file")" = "$(id -u):400"
done
test ! -e "$PGDATA/PG_VERSION"
bootstrap=$(openssl rand -hex 24)
export POSTGRES_PASSWORD="$bootstrap"
docker-entrypoint.sh "$@" > /tmp/boot.log 2>&1 &
server=$!
trap 'kill -INT "$server" 2>/dev/null || true; wait "$server" || true' EXIT
# The entrypoint's temporary socket-only server must finish before the TCP check.
until pg_isready -q -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"; do
    kill -0 "$server" 2>/dev/null || { tail -25 /tmp/boot.log; exit 1; }
    sleep 0.2
done
export PGHOSTADDR=127.0.0.1 PGUSER="$POSTGRES_USER" PGDATABASE="$POSTGRES_DB" PGPASSWORD="$POSTGRES_PASSWORD"
export PGHOST=cirrus-postgres PGSSLMODE=verify-full PGSSLROOTCERT=/etc/cirrus/postgres-ca/ca.crt PGGSSENCMODE=disable
psql -XAtw -c 'SELECT ssl, version FROM pg_stat_ssl WHERE pid = pg_backend_pid()' > /tmp/result
grep -Ex 't[|]TLSv1[.][23]' /tmp/result
refuse() {
    if env "$1" psql -XAtw -c 'SELECT 1' > /tmp/result 2>&1 || ! grep -Fq "$2" /tmp/result; then
        echo "Unexpected result for ${1%%=*}" >&2
        cat /tmp/result >&2
        exit 1
    fi
}
refuse PGSSLMODE=disable 'no encryption'
refuse PGHOST=wrong.invalid 'does not match host name'
refuse PGSSLROOTCERT=/tmp/unrelated.crt 'certificate verify failed'
echo 'PASS: empty data directory, owner-only key, verified TLS, plaintext/wrong host/wrong CA refused'
'''


def main():
    override = (chart.ROOT / chart.POSTGRES_TLS_FIXTURE).read_text(encoding='utf-8')
    code, out, err = chart.helm(chart.ROOT, override=override)
    if code:
        raise SystemExit(err[-1000:])
    docs = chart.parse_converted(out)
    problems = chart.check_manifests(chart.ROOT, docs)
    hba = chart.postgres_hba(docs)
    if problems or not hba:
        raise SystemExit('\n'.join(problems) or 'PostgreSQL TLS fixture did not enable TLS')
    pod = next(spec for _, name, spec in chart.workloads(docs) if name == 'cirrus-postgres')
    server = pod['containers'][0]
    uid = pod['securityContext']['runAsUser']
    command = ['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', f'{uid}:{uid}']
    for path, size in (('/run', 16), ('/tmp', 16), ('/etc/cirrus', 1), ('/var/lib/postgresql', 256)):
        command += ['--tmpfs', f'{path}:rw,size={size}m,uid={uid},gid={uid},mode=0700']
    for entry in server['env']:
        if 'value' in entry:
            command += ['--env', f"{entry['name']}={entry['value']}"]
    command += ['--entrypoint', 'timeout', server['image'], '90', 'sh', '-c', PROBE, 'probe',
                hba['data']['pg_hba.conf'], pod['initContainers'][0]['command'][2], *server['args']]
    return subprocess.run(command, check=False).returncode


if __name__ == '__main__':
    raise SystemExit(main())
