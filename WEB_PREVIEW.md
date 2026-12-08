# Prism dashboard and lighting editor

From the repository root:

```bash
PYTHONPATH=src python3 -m prism.web \
  --layout layouts/voron-v0.toml --layout layouts/voron-v2.4.toml \
  --layout examples/layouts/disco-progress.toml
```

Open http://127.0.0.1:8765 on that computer. The server listens only on loopback;
do not proxy or tunnel this development interface. The dashboard clearly labels
its simulated LED feed. No printer is connected by default.

In **Lighting editor**, select a layout, scene and zone. Change the colour,
pattern, speed or brightness and preview before saving. Reset restores the
built-in effect for that zone and state. Changes are saved atomically to
`$XDG_CONFIG_HOME/prism/effects.json` (normally `~/.config/prism/effects.json`);
`--effects` selects an alternative file. Progress-bar zones use a fill gauge
rather than the selected pattern during printing. Different browser tabs share
the saved profiles. Unsaved edits are discarded when switching scene or zone.

## First real-printer check: observation only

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

## Optional controller integration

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
