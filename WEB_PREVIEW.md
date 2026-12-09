# Prism dashboard and lighting editor

From the repository root:

```bash
PYTHONPATH=src python3 -m prism.web \
  --layout layouts/voron-v0.toml --layout layouts/voron-v2.4.toml \
  --layout examples/layouts/disco-progress.toml
```

Open http://127.0.0.1:8765 on that computer. The server listens on loopback, and
the dashboard labels its simulated LED feed. This is the same dashboard and
lighting editor used on the printer host.

On the dashboard, choose a demo scene or let the automatic cycle run. Pause
the frame to inspect an effect. The light map groups each device by lighting
zone in wiring order, and **Pixel details** shows individual readings.

In **Lighting editor**, select a layout, scene and zone. Change the colour,
pattern, speed or brightness and preview before saving. Reset restores the
built-in effect for that zone and state. Changes are saved atomically to
`$XDG_CONFIG_HOME/prism/effects.json` (normally `~/.config/prism/effects.json`);
`--effects` selects an alternative file. Progress-bar zones use a fill gauge
rather than the selected pattern during printing. Different browser tabs share
the saved profiles. Unsaved edits are discarded when switching scene or zone.

## Use the dashboard on a printer

Install the [dashboard systemd service](deploy/README.md#run-the-dashboard-on-the-printer-host)
on each printer. From your workstation, use an authenticated SSH local forward
with both ends bound to loopback. Substitute your actual SSH host aliases.

```bash
ssh -N -L 127.0.0.1:8768:127.0.0.1:8765 pi@voron-v0
ssh -N -L 127.0.0.1:8769:127.0.0.1:8765 pi@voron-v24
```

Open `http://127.0.0.1:8768` for the V0 or `http://127.0.0.1:8769` for the
V2.4. Run the two SSH commands in separate terminals to use both dashboards.
The web service stays on the printer's loopback interface.

The editor defaults to **This printer** once the LED inventory is ready. Use
**Printer scene** to preview **Homing**, **Bed meshing**, **Purging**, or any
other state. The saved layout and per-zone effects are separate files.
For an unfamiliar printer, the service creates `custom.toml` with the reported
objects and pixel counts. Each device initially has one zone in wiring order.
Edit that file to split or name zones and supply verified RGBW order. Restart
the web service to reread the file. Discovery covers Klipper objects with
reported LED colour buffers. Supply an explicit layout for PWM lighting.

To reuse a custom file in workstation demo mode, supply it as another
`--layout /path/to/custom.toml` when launching the demo. Use `--effects` to
preview a copy of that host's saved effects.

### Run a foreground observer

After installing Prism's optional `moonraker` dependency, start the same web
command with `--observe ws://PRINTER_IP:7125/websocket --observed-layout voron-v2.4`.
Set `PRISM_MOONRAKER_API_KEY` in the server's environment only if needed; the
browser never receives it. The dashboard then shows reported RGBW/PWM values
instead of rendering an effect. Its RGB swatches approximate how RGB plus a
dedicated white channel looks; the tooltip reports the white level separately.
Unavailable or stale telemetry clears the pixels. The web server never sends
printer commands.

Start with an idle printer and compare these readings against lights changed
through the printer's existing controls. Verify loss of telemetry clears the
display. No hardware test is required to use the demo or editor.

Choose **Gantry levelling** in the lighting editor to preview the scanner
and customise it by zone. On a printer using the
[native QGL wrapper](deploy/klipper/README.md#state-detection-and-update-limits),
the observed dashboard shows **Gantry levelling** and the reported LED
colours while that command runs. The dashboard remains read-only.

## Optional controller integration

Native `[prism_led]` reads the same effects when its `layout` filename stem
matches the editor's profile and `effects` points to the dashboard's effects
file. Restart Klipper while idle after saving an effect. To use custom
hardware, verify the generated layout against the actual wiring before pointing
native Prism at it. See [native state and macro setup](deploy/klipper/README.md#state-detection-and-update-limits).

The existing `prism drive-leds` command can load saved effects with
`--effects ~/.config/prism/effects.json` alongside a matching `--layout`.
It loads them at launch and retains the existing read-only default, explicit
device selection and write guards. Restart the CLI to pick up edits.
`--animate` enables saved patterns; without it, overrides use steady colour.
The existing driver applies idle, printing, paused and job-error rules only;
other states in the editor are simulation-only for now. Complete and cancelled
still fall back to idle in the driver.

Do not use `--apply` until the read-only checks and a separate, supervised
timed lighting trial have been agreed. Nothing in the editor applies an effect
to hardware.
