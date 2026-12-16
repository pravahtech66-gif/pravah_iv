# AWS IoT Core setup for the ping test

Done once per AWS account (the policies), then once per box and once per platform
environment (a certificate each). Everything below uses the AWS console. Pick one
region and keep everything in it. The box and the platform must use the same region.

## 0. Values you will need

- **Region**, e.g. `ap-south-1` (Mumbai).
- **Account ID**: the 12-digit number in the console's top-right menu.
- **Data endpoint**: IoT Core → **Settings** → *Device data endpoint*. It looks like
  `xxxxxxxxxxxxxx-ats.iot.ap-south-1.amazonaws.com`. Both the platform and the box use it.
- **Thing name** for the box. For this test, pick any name, e.g. `pravah-test-box-01`.
  The box does not need to be registered with the platform. (A registered box uses its
  registry `boxId` UUID instead.) It is used as `<boxId>` below.

## 1. Create the two policies

IoT Core → **Security → Policies → Create policy** → *JSON* tab. Do this twice:

| Policy name | Paste the contents of |
|---|---|
| `pravah-box` | [`box-policy.json`](box-policy.json) |
| `pravah-platform` | [`platform-policy.json`](platform-policy.json) |

When a feature adds topics, the policy documents here change. An existing policy must be edited
in the console to match (IoT Core → Security → Policies → the policy → Create new version, set as
active); a box does not receive a new kind of message until it is.

In each, replace `REGION` and `ACCOUNT_ID` with your values before saving. Leave
`${iot:Connection.Thing.ThingName}` exactly as it is. IoT Core fills it in per
connection, which is what restricts each box to its own topics.

## 2. Create the box's thing and certificate

IoT Core → **Manage → All devices → Things → Create things** → *Create single thing*.

1. **Thing name**: the name from step 0. It must equal the box's MQTT client ID.
2. No device shadow.
3. Certificate: **Auto-generate a new certificate**.
4. Attach policy: **`pravah-box`**.
5. Download **the device certificate** (`…-certificate.pem.crt`) and **the private key**
   (`…-private.pem.key`). The private key can only be downloaded on this screen.

These two files go to the box, where the agent reads them from the paths in
[`../agent.env.example`](../agent.env.example).
Send them by `scp` or USB stick only, never by chat, email, or git.

## 3. Create the platform's certificate

The platform is not a thing. It only needs a certificate with the platform policy.

IoT Core → **Security → Certificates → Add certificate → Create certificate**.

1. Auto-generate, set status **Active**.
2. Download the certificate and private key.
3. Open the new certificate → **Policies → Attach policies** → **`pravah-platform`**.

Store the two files on the machine running `pravah-platform`, outside the repository.

## 4. Sanity check with the console's MQTT client

Before involving the platform, IoT Core → **Test → MQTT test client**:

1. Subscribe to `pravah/boxes/+/ping/reply`.
2. Once the box agent is running, publish to `pravah/boxes/<boxId>/ping/request`:
   ```json
   {"requestId": "6f1c2b1e-3a4d-4f7e-9b2a-1c0d5e6f7a8b", "sentAt": "2026-12-04T10:15:30.120Z"}
   ```
3. A reply with the same `requestId`, `"status": 200` and the box's time should appear
   within a second.

The console test client is allowed through by the console's own IAM session, not by
these policies, so a working console test proves the box side only.

## 5. Ping through the platform

Start `pravah-platform` with `IOT_ENDPOINT`, `IOT_CERTIFICATE_PATH` and
`IOT_PRIVATE_KEY_PATH` set (see its README). Its log shows `Connected to AWS IoT Core`.
Then:

```
curl -X POST -H "X-Internal-Token: <token>" http://localhost:8000/api/internal/boxes/<thing name>/ping
```

## If something fails

- **Connection keeps failing** in either log: check the endpoint and region, that the
  certificate is **Active**, and that the right policy is attached to it.
- **Connected but no reply**: the box's thing name, its `PRAVAH_BOX_ID` and the name
  in the URL must be exactly the same, including case. A mismatch connects but is not allowed
  to subscribe.
- IoT Core → **Monitor** and CloudWatch Logs (after enabling logging under
  **Settings → Logs**, level *Warning*) show policy denials.

## Rollout checklist for a new agent version

1. Update the `pravah-box` and `pravah-platform` policies in AWS from `box-policy.json` and
   `platform-policy.json` and make the new version the default. Without this, IoT Core silently
   refuses the new subscriptions and the box looks fine but never answers snapshot, GCP, camera replace, restart or results
   messages.
2. Set `PRAVAH_PLATFORM_BASE_URL` (an `https://` address) in `/etc/pravah/agent.env` on the box, and
   `PRAVAH_CAMERA_ADDRESS` in `/etc/pravah/app.env` (readable by root only: it holds the camera password).
3. Install the restart permission rule, once per box. Without it the box answers restart requests with 503:
   `sudo install -m 644 deploy/pravah-agent-reboot.rules /etc/polkit-1/rules.d/50-pravah-agent-reboot.rules`
   A box that booted less than 30 minutes ago refuses restart requests with 429 `restart_too_soon`, and
   one with `apt`, `dpkg` or unattended-upgrades running refuses with 409 `package_upgrade_running`, so
   after installing or rebooting a box leave it 30 minutes before testing a restart.
4. Deploy the agent and restart `pravah-agent`. When the box app or `pravah-app.service` changed, deploy those
   too, run `systemctl daemon-reload` and restart `pravah-app`.
5. In the IoT Core **MQTT test client**, subscribe to `pravah/boxes/<thing name>/#` and confirm the
   box answers a ping before testing the other messages.
5. Keep the box clock synced all the time. The 15-second request check and every result's
   `measuredAt` depend on it, and a PC clock drifts a few seconds a day (a dead backup battery or a
   long power cut can reset it entirely). Install and enable chrony, which corrects drift gradually,
   without jumps that could disturb clip timing, and catches up right after a reboot:
   ```
   sudo apt install chrony && sudo systemctl enable --now chrony
   ```
   Or, if chrony is not wanted, confirm that `systemd-timesyncd` is active
   (`systemctl is-active systemd-timesyncd`). Do not add a periodic "reset the time" job instead.
6. Check that the clock is synced: `chronyc tracking` shows `Leap status : Normal` and a `System time`
   offset well under a second, or `timedatectl show -p NTPSynchronized` prints `NTPSynchronized=yes`.
   The agent runs the same check every hour and logs a warning when the clock is not synced or is
   more than 5 seconds off (`journalctl -u pravah-agent | grep clock`).
