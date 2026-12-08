# Native Klipper NeoPixel lighting

Prism uses Klipper's reactor to sample printer state, render effects, and
update stock NeoPixel objects. The custom API endpoint and timer run while
G-code commands yield to the reactor. A command or extension that monopolizes
the reactor can delay lighting.

## Compatibility

The locally available Ender printer backup contained Klipper
`v0.13.0-608-gf3db41c63`. Its Klipper log reported the same revision. The
live printer and its Klipper version have yet to be checked. The source
inspection and driver contract test used this backup.

Prism uses `PrinterNeoPixel.led_helper` and the helper's LED mutex, colour
buffer and update callback. It calls the stock driver's asynchronous-to-motion
path with `print_time=None`. That driver submits NeoPixel transfers at
background queue priority. The extension checks the LED object and helper
interfaces at ready time and exposes compatibility faults in `prism_led`
status. These are private Klipper interfaces. Re-run the contract test against
the target checkout after updating Klipper. [Inspected Klipper LED helper](https://github.com/Klipper3d/klipper/blob/f3db41c637a35c2f1f7da1fe2df7aa3aad2e304d/klippy/extras/led.py) · [Inspected NeoPixel driver](https://github.com/Klipper3d/klipper/blob/f3db41c637a35c2f1f7da1fe2df7aa3aad2e304d/klippy/extras/neopixel.py)

## Install while the printer is idle

First identify the actual Klipper checkout, Python environment and revision on
the printer host. The commands below use common paths.

```bash
git -C ~/klipper describe --always --tags --dirty
~/klippy-env/bin/python --version
~/klippy-env/bin/python -m pip install -e ~/prism
ln -s ~/prism/deploy/klipper/prism_led.py ~/klipper/klippy/extras/prism_led.py
```

Prism needs Python 3.11 or later in Klipper's environment. The symlink adds a
loadable extra alongside the stock modules. Disable continuous `drive-leds`,
LED templates, competing LED effects and macro writes for each chain you
assign to the extra. Keep those writers enabled on any chains they continue to
own.

Add the following section to `printer.cfg`, using the actual NeoPixel names.
Omit `layout` for a first trial with live requests only.

```ini
[prism_led]
devices: neopixel toolhead_light, neopixel disco
layout: /home/pi/.config/prism/voron-v2.4.toml
# effects: /home/pi/.config/prism/effects.json
# animate: True
# update_interval: 0.5
```

The layout's devices must match the allowlist. Pixel counts and any declared
colour order must match Klipper. If you configure an effects file, Prism reads
the profile keyed by the layout filename stem at startup. A Klipper restart
loads edits saved in the existing web editor. The web dashboard's existing
`--observe` mode shows the reported colours and native state when the extra is
healthy. After installing Prism into Klipper's virtual environment for the first
time, run `sudo systemctl restart klipper` while idle so Python loads the editable
install. Subsequent configuration edits can use Klipper's `RESTART` command.

## Live API

On Klipper's Unix API socket, send the following JSON followed by byte
`0x03`. Use the socket path configured in the Klipper service's `-a`
argument. [Klipper API protocol](https://www.klipper3d.org/API_Server.html#request-format)

```json
{"id":1,"method":"prism/led","params":{"device":"neopixel disco","pixels":{"1":[0.12,0.03,0,0]},"hold_seconds":5}}
```

Moonraker versions that publish custom Klipper endpoints expose the same
method as `printer.prism.led` over WebSocket. The Moonraker version in the
backup derives the route below from Klipper's endpoint list. Use your usual
Moonraker authorization.

```bash
curl --fail-with-body http://127.0.0.1:7125/printer/prism/led \
  -H 'Content-Type: application/json' \
  --data '{"device":"neopixel disco","pixels":{"1":[0.12,0.03,0,0]},"hold_seconds":5}'
```

Pixel keys are one-based and RGBW channels range from 0 to 1. The white
channel must be zero for RGB pixels. `hold_seconds` is an integer from 1 to
60 and defaults to 5. An accepted response means the patch is queued in
Prism's bounded buffer. Pending requests to a chain merge by pixel. A newer
value replaces the pending value at the same index. Untouched pixels keep
their current values. If a layout is configured, automatic effects resume
on that chain after the hold. Without a layout the applied colours stay in
place. Query `objects/query` for `prism_led` and the NeoPixel object's
`color_data` for host-side status.

## State detection and update limits

The reactor detects job state and progress from Klipper's print objects,
heating and cooling from heater targets and temperatures, and homing and
probing from Klipper events. A heater at least 2 °C below its target can show
the heating effect during `PRINT_START`. For an active print, Prism gives
printing priority once Klipper reports positive print duration or Prism
observes a fresh `PRISM_PRINT_START_DONE` signal. That priority persists
through pause and resume. Manual heating while idle still uses the heating
effect. Klipper's standard QGL
publishes whether adjustment has been applied. Its probe moves emit the
shared homing events, so Prism shows the homing effect during those moves.
The live endpoint works independently of the activity label. [Klipper status reference](https://www.klipper3d.org/Status_Reference.html)

Prism offers at most one changed-chain send per timer tick across all configured
chains, defaults to a 0.5-second interval, and uses at least one second during
homing, probing or buffered motion. It skips late ticks and chains whose
LED mutex is held. The native driver handles byte diffs and its usual MCU
retry behavior. Prism allows up to eight chains and at most 192 bytes per
chain. That is up to 64 RGB or 48 RGBW pixels per chain. Unchanged frames
are skipped. A Klipper shutdown or disconnect discards Prism's pending
frames. A native driver exception disables lighting output and records a
fault. Motion and safety remain under Klipper's normal control.

## Verify before hardware trials

From the Prism checkout, run the test suite with the path to the target
Klipper source. The contract test exercises Klipper's real G-code dispatch,
webhook request parser, LED helper and NeoPixel driver with mocked MCU
commands. The suite also uses loopback HTTP and WebSocket servers.

```bash
PRISM_TEST_KLIPPER="$HOME/klipper" PYTHONDONTWRITEBYTECODE=1 python -m pytest -q
```

After the software tests pass, try one dim LED update while idle. Then
repeat while `PRINT_START`, a heater wait, homing and QGL run under their
normal printer procedures. Confirm that the visible update occurs during
each operation. Check Klipper's logs and, for CAN setups, compare transport
errors and retransmits with the idle baseline before enabling animations.

### V0 bench results

On the V0's 20-pixel `neopixel daylight` chain, Klipper reported a dim single-pixel
update followed by exact restoration of all 20 saved RGBW values. With a
daylight-only layout, setting the bed target to 40 °C from the printer controls
changed native Prism's state from idle to heating and produced an orange frame.
Turning the heater off returned the state and colours to idle. These checks
used Klipper `v0.13.0-650-gca8230d50-dirty`. Native lighting during
`PRINT_START`, motion, homing and QGL still needs hardware verification.

To return to the G-code backend, remove or comment out `[prism_led]`,
restart Klipper while the printer is idle, and re-enable the existing Prism
service or run `drive-leds`. [G-code backend setup](../README.md)
