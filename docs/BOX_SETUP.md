# Setting up a new box and camera pair

One-time steps for each new pair. Written from the test box (Intel N150, Ubuntu 24.04) and the files in
`deploy/`. Nobody has run this list from a blank box yet; correct it on the first one.

Never write a password, private key or full camera address into this file or git.

## Decide once: the same camera network on every box

Give every camera the same fixed address on the direct cable, on a range that site routers do not
normally use. Then the box's network settings are identical on every unit and only the camera password
can differ.

| Item | Proposed value |
|---|---|
| Camera address | `192.168.50.10`, netmask `255.255.255.0`, no gateway |
| Box camera port | `192.168.50.1/24` |
| Router port | DHCP |

**Not tested on hardware.** The test box differs: its camera is at `192.168.1.126`, in the same range as
its router, so its camera port has `192.168.1.250/32` and a route to that one address.

## Once per AWS account and product (not per pair)

- [ ] Create the `pravah-box` and `pravah-platform` IoT policies, and update them when `deploy/iot/`
      changes. See `deploy/iot/README.md`.

## Once per box

### Before leaving the bench

- [ ] BIOS: power on automatically when mains power returns.
- [ ] Install Ubuntu 24.04, a desktop edition (it includes NetworkManager), with a normal user `pravah` (the app runs from `/home/pravah`).
- [ ] Give the box its own hostname.
- [ ] Set up SSH with a key.
- [ ] Turn sleep off:

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

- [ ] Check the clock is synchronised. The test box needed `chrony` instead of `systemd-timesyncd`.

```bash
timedatectl show -p NTPSynchronized --value
```

- [ ] Note which physical socket is which port name (`ip -br link`). On the test box the camera is on
      `enp1s0` and the router on `enp3s0`. Label the sockets.
- [ ] Set up the camera port (change `enp1s0` if this hardware names it differently):

```bash
sudo nmcli connection add type ethernet ifname enp1s0 con-name pravah-camera connection.autoconnect-priority 10 ipv4.method manual ipv4.addresses 192.168.50.1/24 ipv4.never-default yes ipv6.method disabled
```

- [ ] Only if the box needs its own screen: the N150's graphics do not work on kernel 6.8. The
      `linux-generic-hwe-24.04` kernel is the likely fix, not tested.

### App

- [ ] Install `ffmpeg` and `python3-venv`.
- [ ] Create `/home/pravah/venv-pravah` and install `requirements.txt` into it.
- [ ] Assemble the app on the development machine and copy it to `/home/pravah/Pravah/UI_sequential`:

```bash
.venv/bin/python deploy/assemble_box_app.py <empty folder>
```

- [ ] Install `deploy/pravah-app.service` and enable it.

### Hide the camera password from other users

ffmpeg takes the camera address, password included, on its command line, so any user on the box can read it with `ps`. The app and the agent already mask it in their logs. Hide other users' processes instead of changing the recorder: `hidepid` makes `/proc/<pid>` unreadable to users who are not the process's owner or members of a group you name. `root` always sees every process.

polkit decides whether `pravah` may reboot or power off the box, and its daemon runs as its own user. If it cannot see the `pravah` processes, a platform restart and the three-tap shutdown can start failing. So create a group that is allowed to see, and put the polkit user and `pravah` in it:

```bash
sudo groupadd --system procview
sudo usermod -aG procview polkitd
sudo usermod -aG procview pravah
```

Add this line to `/etc/fstab`, replacing any existing `proc` line, then reboot (a plain remount may leave running services with the old view):

```text
proc /proc proc defaults,hidepid=invisible,gid=procview 0 0
```

- [ ] After the reboot, a user other than `pravah` and `root` sees no `pravah` process: `sudo -u nobody ps -u pravah` prints only the header.
- [ ] `pravah` still may reboot and power off: `sudo -u pravah busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanReboot` answers `s "yes"`, and the same with `CanPowerOff`.
- [ ] `systemctl is-active pravah-app pravah-agent` still says `active` twice.

This protects against other local users only. Anyone with `root` or the `procview` group still sees the password, and the camera address is still stored in `station_state.json`. Not yet tried on a real box.

### Agent and cloud identity

- [ ] Register the box on the platform and create its IoT thing and certificate. One per box; never
      reuse or copy between boxes. See `deploy/iot/README.md`.
- [ ] Install the agent as in `agent/README.md`, "Install on a box". Skip its `useradd` line, since
      `pravah` already exists.
- [ ] Install the restart permission rule, from a copy of the repo on the box. It is installed once and
      never sent with a restart request. Without it the box refuses to restart from the platform.

```bash
sudo install -m 644 deploy/pravah-agent-reboot.rules /etc/polkit-1/rules.d/50-pravah-agent-reboot.rules
```

- [ ] Check it, as `pravah`. The answer must be `s "yes"`:

```bash
busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanReboot
```

- [ ] Fill in `/etc/pravah/agent.env`:

| Setting | Value |
|---|---|
| `PRAVAH_BOX_ID` | This box's thing name, exactly |
| `PRAVAH_IOT_ENDPOINT` | The AWS IoT data endpoint |
| `PRAVAH_IOT_CERTIFICATE_PATH`, `PRAVAH_IOT_PRIVATE_KEY_PATH` | Where this box's certificate and key were put |
| `PRAVAH_PLATFORM_BASE_URL` | The platform's `https://` address |
| `PRAVAH_PHOTO_UPLOAD_BASE_URL` | The photo store's address. The example value is a placeholder |

### On-site camera view

Lets a person at the station aim the camera from a phone. Tried on the test box: the page on a phone, one
tap for Wi-Fi and three taps to shut down.

Every box has the same page address, `http://pravah.lan/camera/calibrate`; a phone reaches only the box whose
Wi-Fi it has joined. **The Wi-Fi name and password are what differ:** name the boxes `pravah_1`, `pravah_2`,
`pravah_3` and so on, never reusing a number, and keep a list of which number is at which station.

- [ ] The app on the box must include the live view (`/api/camera/live_view`). Assemble and copy the current
      app as under "App", then restart `pravah-app`.
- [ ] If the box runs a graphical desktop, set its power button action to "nothing" for every user and the
      login screen. A desktop can act on a press by itself. Check with `systemd-inhibit --list` for another
      `handle-power-key` holder.
- [ ] Check that `acpid` is not installed (`dpkg -l acpid`); it could shut the box down on a button press.
- [ ] Install `nftables`.
- [ ] Keep `ufw` and `nftables.service` disabled. `ufw` drops what arrives on `wlo1` by default, which would
      block the phone's DHCP, DNS and port 80. `nftables.service` starts with `flush ruleset`, which removes
      this firewall's table, and with it the drop of all forwarding, until `pravah-onsite-view` restarts.
      Both must answer `disabled` (or not be found):

```bash
systemctl is-enabled ufw nftables
```

- [ ] Keep the Wi-Fi interface (`wlo1`) for this only. The firewall drops everything else arriving on it, so
      the box cannot use it to join another network.
- [ ] Create the box's Wi-Fi network with this box's number and its own password of at least 8
      characters. Do not use a common password:

```bash
sudo nmcli connection add type wifi ifname wlo1 con-name pravah-onsite autoconnect no ssid "pravah_<box number>" wifi.mode ap wifi.band bg wifi-sec.key-mgmt wpa-psk wifi-sec.psk "<password>" ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled
```

- [ ] From a copy of the repo on the box, install the service, firewall and permissions:

```bash
sudo mkdir -p /opt/pravah/onsite_view /etc/pravah /etc/systemd/logind.conf.d /etc/NetworkManager/dnsmasq-shared.d && sudo cp -r onsite_view/pravah_onsite_view /opt/pravah/onsite_view/
```

```bash
sudo install -m 644 deploy/pravah-onsite-view.nft /etc/pravah/onsite-view.nft && sudo install -m 644 deploy/pravah-onsite-view.rules /etc/polkit-1/rules.d/50-pravah-onsite-view.rules && sudo install -m 644 deploy/pravah-power-key.conf /etc/systemd/logind.conf.d/pravah-power-key.conf && sudo install -m 644 deploy/pravah-onsite-view.service /etc/systemd/system/ && sudo install -m 644 deploy/pravah-onsite-view.dnsmasq.conf /etc/NetworkManager/dnsmasq-shared.d/pravah-onsite-view.conf
```

```bash
sudo systemctl kill -s HUP systemd-logind && sudo systemctl daemon-reload && sudo systemctl enable pravah-onsite-view && sudo systemctl restart pravah-onsite-view
```

  The `HUP` makes `systemd-logind` reread `logind.conf.d` (systemd 255 and later). Do not restart
  `systemd-logind` instead: a restart can end the desktop sessions.

- [ ] Label the cabinet with this box's network name and password, `http://pravah.lan/camera/calibrate`
      (and `http://10.42.0.1/camera/calibrate` in case the name does not open), and "tap the power button,
      don't hold it", and "Wi-Fi takes up to 30 seconds to appear. Do not tap again while you wait.", and
      "3 quick taps to shut down".
- [ ] Check that the box may shut itself down. As `pravah`, the answer must be `s "yes"`:

```bash
busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanPowerOff
```

- [ ] Tap the button once: the box must stay on, even after 2 minutes, and the network must appear.

## Once per camera (and again when a camera is replaced)

On the camera's own settings page:

- [ ] Change the default password. Store it in the team's password manager against the box's name.
- [ ] Set the fixed address from the table above, and turn DHCP off.
- [ ] Set the keyframe interval to 1 to 2 seconds (for H.264 or H.265).
- [ ] Record the model, codec, resolution, frame rate and stream path. The test camera gave MJPEG
      1920x1080 at 30 fps on `/unicaststream/4`; other models use other paths.
- [ ] Fix zoom and focus. Changing them afterwards means new ground control points.

On the box:

- [ ] Put the camera address in `/etc/pravah/app.env`, readable by root only, then restart
      `pravah-app`. Write `@` in a password as `%40`.

```
PRAVAH_CAMERA_ADDRESS=rtsp://<user>:<password>@192.168.50.10:554/<stream path>
```

This value is used only until the box has saved a session. After that, a new camera address goes
through the platform's camera replace message (the platform side is not built yet).

## Once per site

- [ ] Mount the camera rigidly and aim it at the water.
- [ ] Connect the camera to the camera socket and the router to the router socket.
- [ ] Send the ground control points, area of interest and water level from the platform.

## Instructions for the person at the station

| To do this | Do this |
|---|---|
| Turn the camera Wi-Fi on | Tap the power button once. Wi-Fi takes up to 30 seconds to appear. Do not tap again while you wait. |
| See the camera | Join `pravah_<box number>`, open `http://pravah.lan/camera/calibrate` |
| Finish and turn the Wi-Fi off | Tap **Done** on the page |
| Shut the box down | Tap the power button three times quickly |
| Start a box that is shut down | Press the button once |
| If the button cannot be reached | Switch the mains power off, wait 10 seconds, switch it on |

**Do not hold the power button.** It cuts the power without shutting down.

The Wi-Fi also comes on by itself whenever the box starts, including after a restart from the platform, and
turns off by itself after 10 minutes without the page being open, or 30 minutes in all.

## Aiming the camera while standing at the station

Needs only a phone. No platform access or internet.

1. Turn the box's Wi-Fi on:
   - **Button reachable:** tap the box's power button once. Do not hold it; holding cuts the power. Wi-Fi takes up to 30 seconds to appear. Do not tap again while you wait.
   - **Button not reachable:** switch the box's mains power off, wait 10 seconds, and switch it on. The Wi-Fi
     comes on by itself within about 2 minutes. This works only if the BIOS setting "power on when mains
     returns" is on; without it the box stays off.
2. On the phone, join this box's network (`pravah_<box number>`) with the password on the cabinet label. If
   the phone says there is no internet, stay connected.
3. Open `http://pravah.lan/camera/calibrate`. If it does not open, turn mobile data off, or use
   `http://10.42.0.1/camera/calibrate`.
4. Move the camera until the picture shows:
   - the stretch of water to be measured, and
   - the places on the banks where the ground control points are (at least 4).
5. Tighten the mount, and check that the picture did not shift while tightening.
6. Tap **Done**. The Wi-Fi turns off and measurement resumes.
7. If the camera was moved on a station that was already measuring, ask for new ground control points to be
   marked on the platform. The old ones no longer match.

Measurement is paused while the picture is shown. The Wi-Fi also turns itself off after 10 minutes without
the page being open, and after 30 minutes in all; turn it on again the same way.

## Shutting the box down at the station

- **Press the power button three times quickly** (within 3 seconds). The box shuts down cleanly. The Wi-Fi may
  come on for a moment first.
- Do not hold the button: that cuts the power without shutting down.
- A box that is shut down stays off. Press the button once to start it, or switch its mains power off and on.
- The platform cannot shut a box down, only restart it.

## Replacing a camera

Not tested with a real swap.

### Prepare the new camera

- [ ] Before connecting it to the box, give it the same fixed address, username, password and stream path
      as the old one. A camera with its factory settings is not reachable by the box.
- [ ] Mount it, fix zoom and focus, and connect its cable to the box's camera socket.

With all four the same, nothing needs changing on the box. If any differs, the platform must send the new
camera address.

### Then, on the platform

The "Replace camera" action should do these in order:

1. Send `camera/replace` with the camera address, **even when it has not changed**. It is the only way the
   box learns that the camera is a different one, so that a failed measurement asks for new ground control
   points.
2. Take a new snapshot.
3. Require the user to mark new ground control points and the area of interest on it, and send them.

New points are required every time. A camera with a similar view but a different lens passes the box's
camera-moved check and would report wrong measurements with no warning.

Until the new points are applied, the box keeps measuring with the old ones. Do not trust results from
between the swap and the new points.

This is the platform's work (`pravah-platform`); the messages are in `docs/MQTT_CONTRACT.md`, under
"Camera replace" and "GCP apply".

## Check before handing over

- [ ] `pravah-app` and `pravah-agent` are active: `systemctl is-active pravah-app pravah-agent`
- [ ] The camera port answers:

```bash
timeout 5 bash -c '</dev/tcp/192.168.50.10/554' && echo open
```

- [ ] Other users cannot see the camera password in `ps` (see "Hide the camera password from other users").
- [ ] The platform can ping the box and get a snapshot.
- [ ] One clip is measured with the site's ground control points.
- [ ] Reboot, then repeat the checks above.

## To make this shorter later

- One install script, or a disk image of a finished box. With a fixed camera network, only the hostname,
  `agent.env`, the certificate, the key and the camera password would differ. An image must not carry
  another box's certificate, saved state (`/var/lib/pravah`) or SSH host keys.
