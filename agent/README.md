# Pravah box agent

A small Python service that runs on each field box PC, as its own process beside the LSPIV app. It
keeps an MQTT connection open to AWS IoT Core and answers pings: when the platform publishes a
request on `pravah/boxes/{boxId}/ping/request`, the agent publishes `{requestId, status: 200, boxTime}`
on `pravah/boxes/{boxId}/ping/reply`. A request that is not valid JSON, or has no `requestId`, gets no
reply. It also answers snapshot requests: it fetches the camera's latest picture from the LSPIV app
on `127.0.0.1:5002` and uploads it to the platform (see the Snapshot section of the contract). It
also applies GCPs the platform sends (GCP apply) and reports each measurement the app produces,
resending it until the platform acknowledges it (Results). It reboots the box when the platform asks (Restart). The topics and payloads are defined in [`docs/MQTT_CONTRACT.md`](../docs/MQTT_CONTRACT.md).

Its one dependency is `paho-mqtt` ([`requirements.txt`](requirements.txt)). It needs Python 3.10 or
newer, which Ubuntu 22.04 and later ship. Restart from the platform needs Ubuntu 24.04 or later: the polkit
in 22.04 does not read `.rules` files.

## Settings

| Environment variable | Meaning |
|---|---|
| `PRAVAH_BOX_ID` | The box's IoT thing name: its registry UUID once registered, any valid thing name before that. Used as the MQTT client ID and in the topic names. |
| `PRAVAH_IOT_ENDPOINT` | The AWS IoT Core data endpoint. |
| `PRAVAH_IOT_CERTIFICATE_PATH` | Path to the box's X.509 certificate. |
| `PRAVAH_IOT_PRIVATE_KEY_PATH` | Path to the certificate's private key. |
| `PRAVAH_PHOTO_UPLOAD_BASE_URL` | Optional. Where the agent uploads each measured clip's velocity-vector picture, e.g. `https://bucket.s3.ap-south-1.amazonaws.com/arrow-photos`; the picture of each interval goes to `<address>/<box id>/<slot start epoch seconds>-<interval minutes>.png`. Without it pictures are not uploaded and reports carry no `arrowPhotoKey`. Blank in `deploy/agent.env.example`. |
| `PRAVAH_PLATFORM_BASE_URL` | Optional. The platform's web address, e.g. `https://platform.example.com`. Where the agent uploads snapshots. Without it, snapshot requests are not answered. |

The first four are required. If one is blank the agent refuses to start and names the variable.
An example file is in [`deploy/agent.env.example`](../deploy/agent.env.example), and the systemd unit
is [`deploy/pravah-agent.service`](../deploy/pravah-agent.service).

## Run it locally

From `agent/`:

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pravah_agent
```

The tests run with the rest of the repo's suite (`python -m pytest` from the repo root), or alone
with `python -m pytest agent/tests`.

## Install on a box

As root, from a checkout of this repo:

```
apt install python3-venv
useradd --system --no-create-home pravah
mkdir -p /opt/pravah/agent /etc/pravah/iot
cp -r agent/pravah_agent agent/requirements.txt /opt/pravah/agent/
python3 -m venv /opt/pravah/agent/.venv
/opt/pravah/agent/.venv/bin/pip install -r /opt/pravah/agent/requirements.txt
install -m 600 -o pravah -g pravah <certificate> /etc/pravah/iot/certificate.pem.crt
install -m 600 -o pravah -g pravah <private key> /etc/pravah/iot/private.pem.key
install -m 640 -o root -g pravah deploy/agent.env.example /etc/pravah/agent.env
cp deploy/pravah-agent.service /etc/systemd/system/
install -m 644 deploy/pravah-agent-reboot.rules /etc/polkit-1/rules.d/50-pravah-agent-reboot.rules
systemctl daemon-reload
systemctl enable --now pravah-agent
```

Then fill in `/etc/pravah/agent.env`, `systemctl restart pravah-agent`, and follow the log with
`journalctl -u pravah-agent -f`. The certificate and key come from the AWS setup in
[`deploy/iot/README.md`](../deploy/iot/README.md), and travel by `scp` or USB stick only.

## Design notes

The rationale for the agent's design lives in [`docs/CONTEXT.md`](../docs/CONTEXT.md), under the `agent/` files.
