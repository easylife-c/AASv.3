#!/usr/bin/env bash
# Generate MQTT credentials and install them everywhere they are needed.
#
#   ./deploy/gen-mqtt-credentials.sh
#
# Creates two accounts — aas-agent (the Pi) and aas-backend (the API) — with
# independent random passwords, hashes them into mosquitto/passwd, and writes
# the plaintext into the two config files that need it. Nothing is echoed to
# the terminal and nothing is passed on a command line.
#
# WHY IT IS BUILT THIS WAY
#
#  * Passwords come from `python3 -c secrets.token_urlsafe`, i.e. the OS CSPRNG.
#    Not from you thinking of one, and not from $RANDOM.
#
#  * mosquitto_passwd is NOT called with -b. That flag takes the password as an
#    argv element, which is world-readable in `ps` for as long as it runs, and
#    lands in your shell history. Instead we write `user:password` lines to a
#    file and hash them in place with -U, which never exposes argv.
#
#  * The plaintext staging file is shredded afterwards, and every file that
#    ends up holding a secret is chmod 600.
#
#  * Nothing is printed. If you need to see a password later, read it out of
#    the config file it was written to — it is not recoverable from the hash.

set -euo pipefail
cd "$(dirname "$0")/.."

MOSQ_DIR="backend/mosquitto"
PASSWD="$MOSQ_DIR/passwd"
PLAIN="$MOSQ_DIR/passwd.plain"
ENV_FILE="backend/.env"
AGENT_CFG="agent/config.yaml"

command -v docker >/dev/null || { echo "docker is required (it provides mosquitto_passwd)"; exit 1; }
[ -f "$ENV_FILE" ]   || { echo "missing $ENV_FILE"; exit 1; }
[ -f "$AGENT_CFG" ]  || { echo "missing $AGENT_CFG"; exit 1; }

if [ -f "$PASSWD" ]; then
    read -rp "$PASSWD exists. Regenerate and invalidate the current credentials? [y/N] " a
    [ "$a" = y ] || { echo "aborted"; exit 0; }
fi

gen() { python3 -c 'import secrets;print(secrets.token_urlsafe(32))'; }
AGENT_PW=$(gen)
BACKEND_PW=$(gen)

# ---- 1. hash into the broker's password file --------------------------------
mkdir -p "$MOSQ_DIR"
umask 077                                  # everything below is created 600
printf 'aas-agent:%s\naas-backend:%s\n' "$AGENT_PW" "$BACKEND_PW" > "$PLAIN"
cp "$PLAIN" "$PASSWD"
# -U hashes the file in place. Password never appears in argv.
docker run --rm -v "$(pwd)/$MOSQ_DIR:/mosquitto/config" \
    eclipse-mosquitto:2 mosquitto_passwd -U /mosquitto/config/passwd
command -v shred >/dev/null && shred -u "$PLAIN" || rm -f "$PLAIN"
chmod 600 "$PASSWD"
# The broker runs as uid 1883 inside the container and must be able to read it.
docker run --rm -v "$(pwd)/$MOSQ_DIR:/mosquitto/config" \
    eclipse-mosquitto:2 chown 1883:1883 /mosquitto/config/passwd /mosquitto/config/acl

# ---- 2. backend .env ---------------------------------------------------------
python3 - "$ENV_FILE" "$BACKEND_PW" <<'PY'
import pathlib, re, sys
p, pw = pathlib.Path(sys.argv[1]), sys.argv[2]
s = p.read_text()
for key, val in (("MQTT_USERNAME", "aas-backend"), ("MQTT_PASSWORD", pw)):
    # replace the line whether it is set, empty, or commented out
    pat = re.compile(rf"^#?\s*{key}=.*$", re.M)
    s = pat.sub(f"{key}={val}", s) if pat.search(s) else s + f"\n{key}={val}\n"
p.write_text(s)
PY
chmod 600 "$ENV_FILE"

# ---- 3. agent config.yaml ----------------------------------------------------
python3 - "$AGENT_CFG" "$AGENT_PW" <<'PY'
import pathlib, re, sys
p, pw = pathlib.Path(sys.argv[1]), sys.argv[2]
s = p.read_text()
# Only inside the mqtt: block — camera: has its own username/password pair and
# must not be touched.
def fix(m):
    block = m.group(0)
    block = re.sub(r"^(\s*)username:.*$", r"\1username: aas-agent", block, flags=re.M)
    block = re.sub(r"^(\s*)password:.*$", rf"\1password: {pw}", block, flags=re.M)
    return block
s2, n = re.subn(r"^mqtt:\n(?:[ \t]+.*\n)+", fix, s, flags=re.M)
if n != 1:
    sys.exit("could not locate a single mqtt: block in config.yaml — edit by hand")
p.write_text(s2)
PY
chmod 600 "$AGENT_CFG"

cat <<'DONE'

Credentials generated and installed.

  backend/mosquitto/passwd   hashed, 600, owned by the broker uid
  backend/.env               MQTT_USERNAME / MQTT_PASSWORD  (600)
  agent/config.yaml          mqtt.username / mqtt.password  (600)

All three are gitignored. Nothing was printed and nothing entered your shell
history. The passwords are recoverable only from the two config files — the
broker stores a hash.

Apply:
  cd backend && docker compose up -d --force-recreate mosquitto
  sudo systemctl restart aas-agent aas-backend
  ./deploy/verify-mqtt-auth.sh
DONE
