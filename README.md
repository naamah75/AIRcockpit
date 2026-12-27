# AIRcockpit

**AIRcockpit actively requests telemetry from ZWO ASIAIR and listens for live events.** You can monitor a session with the official app closed. Connect your computer to ASIAIR Wi-Fi or use the device's reachable LAN address. Direct monitoring, available previews and local planning work without a Raspberry Pi.

The interface follows the browser’s preferred language. Italian locales use Italian. All other locales use English. Dates and numbers follow the browser locale. Each visitor can use a different language on the same server.

[AIRbridge](https://github.com/naamah75/AIRbridge) is an optional gateway for network routing and additional passive telemetry. The Python package in this repository is named `airbridge` for compatibility. Everything needed for direct monitoring is included here.

## How AIRcockpit gets its readings

**Read-only describes what AIRcockpit can change.** The dashboard in this repository sends its own queries to the device. It leaves equipment settings and running exposures untouched.

| Source | What happens in the public dashboard |
| --- | --- |
| **Active polling · TCP 4400** | AIRcockpit asks for mount status and coordinates, guide camera gain, binning, exposure, sensor details, guiding state and settings. It also queries the EAF where supported. After a successful cycle it waits 45 seconds before starting the next one. No phone or tablet is needed. |
| **Live events · TCP 4700 and 4400** | ASIAIR pushes events such as exposure progress, saved frames, temperature and cooler updates on 4700, and guide steps on 4400. These arrive as the device emits them, independently of the polling cycle. |
| **Optional passive telemetry · AIRbridge** | The Raspberry Pi observes selected replies crossing the gateway. AIRcockpit checks the relay every two seconds. This can add voltage, current, focuser and camera readings when the official app requests them. [See the setup and field test](#optional-passive-telemetry). |

**What if I close the ZWO app?** Direct queries and event streams continue. For example, the guide camera gain can refresh while a voltage reading ages. Check the timestamp on each value. After a minute, protected fields turn grey and retain their last sample. A connection light alone cannot tell you whether a particular measurement is current.

**Field check on an ASIAIR Mini** · On 20 December 2026, during one minute in Station Mode through AIRbridge (firmware 3.1, build 15.71), we recorded two direct mount and guide read cycles, 13 camera temperature updates and six cooler updates. The relay saw the guide gain and binning replies from those same queries. Voltage, current and EAF timestamps stayed unchanged. The tablet screen was unknown. Seeing a reply at the gateway does not identify which client requested it.

### Experimental direct polling on TCP 4700

Open **Settings → Direct TCP 4700 reader** to see the reader state at page load. Refresh the page to check again. **Disabled** means the reader is off. **Partial readings** means at least one group of measurements was received. **Authentication required** means this reader stopped before polling. The public dashboard has no RSA key import. The Telescopius API key is for catalogue searches only.

The [public collector](airbridge/camera_collector.py) can request camera temperature, cooler power, EAF position and temperature, input voltage and current, and free and total storage. Watts are estimated from volts × amps. This optional reader is off by default. It requires a device that accepts the public client's normal access checks.

To try it, set `AIRCOCKPIT_DIRECT_4700=1` in the Compose environment or start the dashboard from PowerShell with a reachable ASIAIR address.

```powershell
$env:AIRCOCKPIT_DIRECT_4700 = "1"
python -m airbridge.dashboard --events ASIAIR_IP --web-port 3002
```

The reader waits ten seconds between successful cycles. The event log labels its samples **ASIAIR · TCP 4700**. Check `direct_4700` in `/api/status` for the reader state. Unsupported measurements may yield `partial`. If all readings are unavailable, it stops with `no_data`. Network failures trigger a two-minute retry delay. Remove the variable and restart the dashboard to disable it.

**Firmware compatibility.** If the device requires challenge authentication, this reader stops with `authentication_required` and the dashboard displays a notice. Independent event monitoring and TCP 4400 polling continue. No authentication key or challenge-response implementation is included. The authenticated session observed on a Mini with firmware 3.1 (15.71) on 26 December 2026 used a separate development build. Expect this public reader to stop at the authentication check on that firmware.

The public reader has been tested with the loopback simulator, including partial responses and authentication refusal. Physical-device compatibility remains unverified.

### Device control in the public dashboard

The official app authenticates its own connection. Use it to manage plans on the device, shut down or restart ASIAIR. You can import **Plan → Share** text into a local AIRcockpit draft.

## Quick start

Use Python 3.11 or later. The dashboard uses the Python standard library. Run these commands on the computer where you will open the browser.

```sh
git clone https://github.com/naamah75/AIRcockpit.git
cd AIRcockpit
python -m airbridge.dashboard --web-port 3002
```

Open [the local simulator](http://127.0.0.1:3002/). Simulation uses synthetic data and runs on loopback. Shutdown and restart are simulation controls only. Physical ASIAIR monitoring is read-only.

## Live monitoring directly from ASIAIR

For a local browser, replace ASIAIR_IP with the device address shown in the ASIAIR app or your router. The computer running AIRcockpit must be able to reach it. Run the following command instead of the simulator.

```sh
python -m airbridge.dashboard --events ASIAIR_IP --web-port 3002 --timeout 20
```

Open [AIRcockpit](http://127.0.0.1:3002/). **Settings** shows the configured connection. **Session** offers Classic and Acquisition layouts. Select a device icon to focus on its readings and select it again for the full overview. **Info** explains the age badges and refresh behavior. Preview availability depends on the frame service and connection quality.

**EAF → Autofocus curve** reads ASIAIR text logs or the stepNN.json files of one air-control sweep locally in the browser. The preview HFD estimate and guide chart use separate sources. Optional native previews on TCP 4800 and guide previews on TCP 4500 are experimental and off by default. Enable them individually with `AIRCOCKPIT_NATIVE_PREVIEW=1` or `AIRCOCKPIT_GUIDE_PREVIEW=1` in the process environment or Compose .env file. Guide previews require active guiding and access to TCP 4500.

## Docker Compose on Linux

Use a trusted private network. The dashboard uses host networking and serves HTTP to the configured LAN subnet. Keep it off the public Internet. Install Docker with Compose, then run these commands from your checkout on the Linux host.

```sh
mkdir -p captures
sudo install -d -m 0700 -o 65532 -g 65532 settings
docker pull python:3.13-slim
```

Create a local `.env` in the project root. In this direct example the ASIAIR address is 192.168.50.20 and the dashboard computer is 192.168.50.30. Replace both with your own addresses and subnet prefix.

```dotenv
AIRCOCKPIT_HOST=192.168.50.20
AIRBRIDGE_LAN_ADDRESS=192.168.50.30/24
AIRBRIDGE_WEB_PORT=3002
```

```sh
docker compose --env-file .env -f deploy/compose.dashboard.yml up -d
docker compose --env-file .env -f deploy/compose.dashboard.yml ps
```

Open the dashboard using the server LAN IP and port 3002. The Compose service expects the image to be present locally. The Python package and container retain their original AIRbridge names for compatibility.

## Optional passive telemetry

Skip this section for a direct connection. For a gateway connection, set `AIRCOCKPIT_HOST` to the gateway address and `AIRCOCKPIT_ASIAIR_ADDRESS` to the distinct ASIAIR address behind it. Compose then checks the gateway feed on port 8091. Set `AIRCOCKPIT_AUTO_RELAY=0` for routing alone. Existing installations can keep `AIRBRIDGE_EVENT_HOST` as a fallback for `AIRCOCKPIT_HOST`.

On the Raspberry Pi running AIRbridge, install tcpdump and clone this repository. From the AIRcockpit checkout run the following command using the gateway LAN address, the dashboard host LAN address and the ASIAIR hotspot address, in that order.

```sh
sudo bash deploy/enable-live-telemetry.sh GATEWAY_IP DASHBOARD_IP ASIAIR_IP
```

The service extracts selected readings from replies crossing the gateway and serves them to the designated dashboard host on port 8091. Your phone or tablet must reach ASIAIR through the gateway for the relay to see its replies. For a Python deployment use the following command.

```sh
python -m airbridge.dashboard --events GATEWAY_IP --asiair-address ASIAIR_IP --relay-telemetry-port 8091 --web-port 3002
```

### External client indicator

The optional Pi service uses `ss` (iproute2) to check established IPv4 connections to the gateway on TCP 4400 and 4700. It excludes the dashboard host and reports only a status. No tablet address is required, even when DHCP assigns a new one.

| Indicator | Meaning |
| --- | --- |
| Green | At least one external client is connected. A background app can keep a connection open. |
| Red | No external connection was observed on these ports. |
| Grey | Detection is unavailable, the relay is outdated or the last check expired after eight seconds. |

This cannot identify the app, prove that a reading is fresh or detect a direct connection to ASIAIR Wi-Fi. The indicator is hidden when passive telemetry is disabled. The detection logic has been tested with simulated connections. Verification with a physical tablet is pending.

New installations include the indicator. To update an existing active telemetry service from Windows, run the following command from the project root with OpenSSH, tar and sudo access to the Pi.

```powershell
.\deploy\install-android-indicator.ps1 -Raspberry USER@GATEWAY
```

The helper backs up the old relay and address list, clears the list for automatic detection and restarts the telemetry service. If you have reserved an address, you can optionally pass `-AndroidIP TABLET_IP` to label connections from that address as Android.

### When passive readings refresh

With passive telemetry enabled, the Raspberry Pi can read selected measurements from ASIAIR replies passing through the gateway. The official app requests different measurements depending on the screen in use. The green connection indicator in AIRcockpit shows that the controller is responding. Check the age badge on each value to see when that measurement last arrived.

We tested an ASIAIR Mini running firmware 3.1 (15.71) in Station Mode through AIRbridge with the ZWO app on an Android tablet.

| Tablet screen | What AIRcockpit received |
| --- | --- |
| App in the background | No new voltage or current samples for two minutes. Two cooler power events still arrived. |
| App back in the foreground on another screen | Camera, focuser, storage and dithering settings refreshed. Two electrical readings arrived, then stopped. |
| Power panel showing volts and amps | The gateway observed 51 distinct electrical samples in 52 seconds. The focuser reading kept its earlier timestamp. |

For continuous voltage and current readings on this setup, keep the Power panel visible. AIRcockpit polls the gateway every two seconds and estimates watts from voltage × current. The event log groups repeated values. Individual readings may refresh at different rates on other app versions and devices.

These results describe the passive setup. The tablet authenticated its own session. The public dashboard continued its independent TCP 4400 queries.

## Planning and settings

- Import Telescopius CSV files, use the **Send to → Custom URL** template from Pianificazione, or paste text from **Plan → Share** in the ASIAIR app. Check the coordinate epoch and RA units before adding targets.
- Add exposures, frame counts, filters, gain and binning. Download your draft as JSON and reopen it later. The dashboard keeps drafts local. Upload to a physical Mini and Telescope Network access remain pending supported authentication.
- For optional Telescopius searches, set `TELESCOPIUS_API_KEY` in the server's local environment before starting the dashboard. With Compose, you can also use the Windows settings helper below. It requires Python, OpenSSH, a trusted SSH host key and an account authorized for Docker on the server.

```powershell
.\deploy\open-aircockpit-settings.ps1 -ServerName SERVER_NAME -SshUser SSH_USER
```

Use the local settings page on the Windows PC to save the key. It is passed to the container through SSH and stored in the mounted settings directory. Keep keys, captures and personal configuration outside version control.

## Verification

Run the loopback and simulator tests from the project root. Node.js is only needed for the browser logic tests.

```sh
python -m unittest discover -s tests -v
node tests/locale.js
node tests/stars.js
node tests/focus.js
```

## Credits and access

The development work on authenticated ASIAIR communication drew on [cpius/air-control](https://github.com/cpius/air-control) by Mads Dørup (MIT). Credit for the reference implementation belongs to that project. This distribution uses the public AIRcockpit client and includes neither the reference challenge handler nor a device credential. For questions about access to your device, contact ZWO directly. Do not post keys, private configuration or packet captures in issues.

## License

[MIT](LICENSE)
