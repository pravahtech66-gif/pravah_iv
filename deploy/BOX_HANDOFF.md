# Handoff: install the box agent on the box PC

For whoever is at the box (or their Claude Code). The agent's code is already written
and tested. This is install and verify only. **Do not change the code or the contract.**
If a step fails in a way these notes don't cover, stop and report back the exact command
and output instead of working around it.

## What this sets up

A `pravah-agent` systemd service that connects out to AWS IoT Core and answers pings
from the platform with `status: 200` and the box's current UTC time. It opens no ports.
Contract: [`docs/MQTT_CONTRACT.md`](../docs/MQTT_CONTRACT.md).

## You will receive (from the laptop side)

1. **boxId**: a lowercase UUID. It is this box's identity everywhere.
2. **IoT endpoint**, like `xxxxxxxxxxxxxx-ats.iot.ap-south-1.amazonaws.com`.
3. **Two files**, by `scp` or USB stick only: `…-certificate.pem.crt` and
   `…-private.pem.key`. The private key is this box's password. Never paste it into a
   chat, an email, a git commit, or a Claude Code prompt.

## 1. Check the box is ready

```bash
timedatectl
```
`System clock synchronized: yes` is required, because TLS fails with a wrong clock. If it
says `no`: `sudo timedatectl set-ntp true`, wait a minute, and check again.

```bash
openssl s_client -connect <endpoint>:8883 -brief </dev/null
```
It should print `CONNECTION ESTABLISHED`. If it hangs or is refused, the network blocks
outbound port 8883. Report that back rather than changing the code.

## 2. Install Java and build the agent

```bash
sudo apt-get update
sudo apt-get install -y openjdk-17-jdk-headless git
git clone https://github.com/pravahtech66-gif/pravah_iv.git
cd pravah_iv
git checkout feat/box-agent-ping
cd agent
./mvnw -q verify
./mvnw -q package -DskipTests
ls -l target/pravah-agent.jar
```
`verify` runs the agent's tests and must pass. If the branch has been merged by the time
you do this, use `main` instead.

## 3. Install it

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin pravah
sudo mkdir -p /opt/pravah/agent /etc/pravah/iot
sudo cp target/pravah-agent.jar /opt/pravah/agent/
sudo cp ../deploy/pravah-agent.service /etc/systemd/system/

sudo cp <path>/…-certificate.pem.crt /etc/pravah/iot/certificate.pem.crt
sudo cp <path>/…-private.pem.key     /etc/pravah/iot/private.pem.key
sudo chown -R pravah:pravah /etc/pravah/iot
sudo chmod 600 /etc/pravah/iot/private.pem.key

sudo cp ../deploy/agent.env.example /etc/pravah/agent.env
sudo nano /etc/pravah/agent.env
```
In `agent.env`, set `PRAVAH_BOX_ID` and `PRAVAH_IOT_ENDPOINT`. The two certificate paths
already match the copies above. Then:

```bash
sudo chmod 600 /etc/pravah/agent.env
sudo shred -u <path>/…-private.pem.key
sudo systemctl daemon-reload
sudo systemctl enable --now pravah-agent
```

## 4. Verify

```bash
journalctl -u pravah-agent -f
```
Within a few seconds you should see `Connected to AWS IoT Core`. Leave it running and
ask the laptop side to send a ping. Each one logs `Answered ping <requestId>`.

Then check that it recovers on its own:

1. **Network drop**: unplug the network for about 30 seconds and plug it back in. The log
   shows `Disconnected…`, then `Connected to AWS IoT Core` again, with no restart.
2. **Crash**: `sudo systemctl kill -s KILL pravah-agent`. systemd restarts it within about 5 s.
3. **Reboot**: `sudo reboot`. After boot, `systemctl status pravah-agent` is `active (running)`
   and the log shows it connected.

## Report back

- Output of `timedatectl` and the `openssl s_client` line.
- The first ~20 lines of `journalctl -u pravah-agent` after it starts.
- Pass or fail for each of the three recovery checks.
- `systemctl status pravah-agent` memory line (`Memory: …`).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `Missing setting: environment variable … must be set` | That line in `/etc/pravah/agent.env` is empty |
| `Invalid file path` at startup | Wrong certificate path, or the `pravah` user can't read the files |
| `Connecting to AWS IoT Core failed … retrying`, forever | Wrong endpoint, a certificate that is not active, or port 8883 blocked |
| Connected, but pings get no reply | `PRAVAH_BOX_ID` differs from the thing name in AWS. They must be the same UUID, lowercase |
| `OutOfMemoryError` in the log | Raise `-Xmx128m` to `-Xmx256m` in the service file, `daemon-reload`, restart, and report it |
