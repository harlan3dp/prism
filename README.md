# Prism

Prism is an early prototype for automatic lighting on Klipper-based 3D printers. It includes an offline simulator with configurable LED zones and a read-only Moonraker observer.

## Run the simulator

Use Python 3.11 or later. The simulator uses the standard library.

```bash
PYTHONPATH=src python3 -m prism simulate --play
PYTHONPATH=src python3 -m prism simulate --scene gantry-levelling --play
PYTHONPATH=src python3 -m prism simulate --scene printing --scene error --no-colour
```

The first command plays a sample print sequence. The second previews the purple levelling scanner. The third prints deterministic frame samples. Use `simulate --help` to list available scenes. Interactive terminals display RGB swatches. Redirected output uses hex colours.

## Configure LED layouts

```bash
PYTHONPATH=src python3 -m prism simulate --layout examples/layouts/stealthburner.toml \
  --scene printing --view devices --no-colour
```

Choose a starting layout and adjust the device names, pixel counts, and assignments to match your wiring.

| Example | Layout |
| --- | --- |
| [Stealthburner](examples/layouts/stealthburner.toml) | One chain with logo on pixel 1 and nozzle lights on pixels 2 and 3. [Voron Stealthburner LED config](https://github.com/VoronDesign/Voron-Stealthburner/blob/main/Firmware/stealthburner_leds.cfg) |
| [Disco corner bars](examples/layouts/disco-corners.toml) | Two separate 18-pixel bars in a shared chamber zone. The second runs in reverse so layouts can account for mounting direction. [Voron Disco on a Stick](https://github.com/VoronDesign/Voron-Hardware/tree/master/Daylight/Disco_on_a_stick) |
| [Disco front bar](examples/layouts/disco-front.toml) | One 18-pixel bar across the front of the bed. Change the count and range for a different board, such as the 25-pixel XXL version. [Voron Disco on a Stick XXL](https://github.com/VoronDesign/Voron-Hardware/tree/master/Daylight/Disco_on_a_stick_XXL) |

Each device declares a `pixel_count`. Each zone lists one or more segments with a device name and a list of one-based indices or inclusive ranges. The list sets the animation's pixel order, so `[1, "6-3"]` visits pixels 1, 6, 5, 4, 3. A zone can span multiple devices, and a device can host several zones as long as each pixel belongs to at most one zone.

For two daisy-chained standard Disco bars, use one 36-pixel device with ranges such as `["1-18", "36-19"]`. Give the bars separate zones if you want each to run its own animation. `--view devices` shows physical chain order and marks unassigned pixels with `--`. The default `--view zones` shows each effect in animation order.

For dedicated white on a NeoPixel zone, set `prefer_white = true` in the zone table and add the device's `color_order`. Use a single order such as `"GRBW"` or an array with one order per pixel for a mixed chain. Neutral greys and whites on RGBW pixels use the dedicated white channel. RGB-only pixels and coloured effects use RGB. The [V2.4 nozzle zone](layouts/voron-v2.4.toml) shows this setup. [Klipper NeoPixel configuration](https://www.klipper3d.org/Config_Reference.html#neopixel)

### Print progress bar

Set `progress_bar = true` on any zone to fill it in the configured pixel order during printing. At 45% on a ten-pixel bar, four pixels use the full theme brightness and the fifth uses half brightness. Prism adjusts the leading pixel in 5-percentage-point brightness steps and skips writes between steps. The bar starts dark while progress is unavailable. Pause and error colours still apply to the zone. Klipper estimates progress from G-code file position. [Klipper virtual SD status](https://www.klipper3d.org/Status_Reference.html#virtual_sdcard)

```bash
prism simulate --layout examples/layouts/disco-progress.toml \
  --scene printing --progress 40 --no-colour
```

## Native Klipper lighting

Prism can run NeoPixel lighting as a Klipper extra. Its reactor timer updates
the configured LEDs during G-code waits and motion, and its `prism/led`
endpoint accepts live pixel updates. The web editor and Moonraker dashboard
use the same layout and effects files. [Native backend setup and compatibility](deploy/klipper/README.md)

The existing `drive-leds` command remains the G-code backend, including for
PWM lighting.

## Observe a printer

Install the optional WebSocket dependency and pass the URL of Moonraker's primary WebSocket. On the printer host, the command defaults to `ws://127.0.0.1:7125/websocket`.

```bash
python -m pip install -e '.[moonraker]'
prism watch --url ws://127.0.0.1:7125/websocket
```

Use your configured `wss://` URL for TLS. If Moonraker requires an API key, supply it through the `PRISM_MOONRAKER_API_KEY` environment variable. The observer prints state changes and reconnects after an interruption. It only requests printer status. [Moonraker authorization](https://moonraker.readthedocs.io/en/latest/external_api/authorization/)

## Discover printer LEDs

```bash
prism inspect-leds --url ws://127.0.0.1:7125/websocket
prism inspect-leds --layout examples/layouts/stealthburner.toml
```

The inspector makes a one-time status query while Klipper is ready. It reports configured LED objects and their pixel counts. With `--layout`, it checks device names and counts for a NeoPixel layout. Use the full name, such as `"neopixel sb_leds"`, when multiple object types share a short name. For a PWM layout, use the read-only `drive-leds` preview to check the explicitly selected lighting output. [Klipper LED status](https://www.klipper3d.org/Status_Reference.html#led)

## Preview a NeoPixel command plan

```bash
prism plan-leds --layout layouts/voron-v2.4.toml --scene printing
```

The planner prints the Klipper commands for one frame and runs offline. If a NeoPixel frame covers an entire chain with a single colour, Prism plans one `SET_LED` command for the chain. Otherwise it plans indexed updates and transmits after the last pixel on each device. [Klipper LED commands](https://www.klipper3d.org/G-Codes.html#led)

### Simulate a PWM chamber light

```bash
prism simulate --layout examples/layouts/pwm-chamber.toml --scene idle --view devices
prism plan-leds --layout examples/layouts/pwm-chamber.toml --scene idle
```

A PWM device uses `kind = "pwm"`, a full `output_pin` name, and one logical pixel. Its brightness is the brightest RGB channel. The simulator shows it in greyscale, and the planner scales the duty cycle to Klipper's configured range. The sample has `scale = 100`, so 24% duty generates `SET_PIN PIN=chamber_light VALUE=24`.

Use only a pin explicitly configured for lighting. Automatic output checks that Klipper reports `pwm: true`, that the reported scale matches the layout, and that `SET_PIN` is native before writing. It verifies the reported duty cycle after changes. PWM has been tested against a fake Moonraker server. Physical PWM testing is still pending. [Klipper output pin configuration](https://www.klipper3d.org/Config_Reference.html#output_pin) · [SET_PIN reference](https://www.klipper3d.org/G-Codes.html#output_pin)

## Test a single pixel

```bash
prism test-led --url ws://PRINTER_IP:7125/websocket --device 'neopixel daylight' --index 1
```

Use this on an idle printer. Prism reads and saves the selected pixel's RGBW colour, applies a dim test colour for three seconds, then restores the saved value. It verifies both colours through Klipper status and retries restoration once if the connection drops. If restoration cannot be verified, the command exits with an error that includes the saved value. The LED test requires Klipper's native `SET_LED` command. [Klipper LED status](https://www.klipper3d.org/Status_Reference.html#led) · [Moonraker G-code API](https://moonraker.readthedocs.io/en/stable/external_api/printer/#run-a-gcode-command)

## Preview automatic job lighting

```bash
prism drive-leds --url ws://PRINTER_IP:7125/websocket \
  --layout layouts/voron-v0.toml --device 'neopixel daylight' --once
```

The default is a read-only preview using the current job and pixel colours. Omit `--once` to follow state changes. Add `--apply` to send updates to the explicitly selected devices. Use full NeoPixel object names and reserve those chains for Prism while applying automatic output.

Automatic lighting uses steady colours by default. Add `--animate` in continuous or timed trial mode to play pause and print-error effects. Each zone defaults to a four-second pulse in both states. Idle, printing and progress zones keep their normal behaviour. Prism samples animation frames every half second using monotonic time and skips missed samples when output is slow. [Klipper LED commands](https://www.klipper3d.org/G-Codes.html#led)

### Choose effects for each zone

Add optional tables to your layout. Replace `chamber` with the name of an existing zone.

```toml
[zones.chamber.animations.paused]
pattern = "scanner"
speed = 2.0
brightness = 0.5

[zones.chamber.animations.error]
pattern = "solid"
brightness = 0.75
```

- `pattern` accepts `pulse`, `solid`, or `scanner`. The scanner sweeps in the zone's configured pixel order and stays lit on a one-pixel zone.
- `speed` is a multiplier from `0.25` to `2.0`, defaulting to `1.0`. At normal speed, a pulse takes four seconds and the scanner moves one pixel per second. A solid effect holds steady.
- `brightness` scales the state's colour from `0.0` (off) to `1.0` (full theme brightness, the default).

Use `prism simulate --layout path/to/layout.toml --scene paused --scene error --animate --no-colour` to preview these settings at the same frame interval as automatic lighting. Use `plan-leds --animate` to inspect the first frame's commands offline.

### Render a pause effect in Klipper

For printers with the [Klipper LED Effect extension](https://github.com/julianschill/klipper-led_effect), use `--klipper-pause-effect NAME` on a continuous or timed `drive-leds` run. Choose one complete NeoPixel chain and a loaded effect that targets only that chain. Reserve the chain for Prism while the controller runs. Disable `autostart` and `run_on_error`, and remove any overlapping effect profiles from that chain before using this mode. Set `frame_rate: 30` in Klipper for the cadence verified on the V0's daylight strip during an idle bench trial.

```ini
[led_effect prism_daylight_trial]
autostart: false
frame_rate: 30
leds:
    neopixel:daylight
layers:
    breathing 4 0 top (1.0, 0.62, 0.12)
```

```bash
prism drive-leds --url ws://127.0.0.1:7125/websocket \
  --layout layouts/voron-v0.toml --device 'neopixel daylight' \
  --klipper-pause-effect prism_daylight_trial --apply --trial-seconds 60
```

Omit `--apply` and `--trial-seconds` for a read-only preview. The Klipper effect option is used independently of `--animate` and `--once`. Prism starts the profile on pause, verifies that it has stopped before resuming job lighting, and restores the saved colours after a timed trial. If the connection drops while the effect is active, Klipper can keep rendering it until Prism reconnects. An unconfirmed stop is reported as a cleanup error.

### Hand off lighting after PRINT_START

When a long `PRINT_START` holds Klipper's G-code queue, let the macro handle startup lighting and add `PRISM_PRINT_START_DONE` as its last command, after any waits, calibration and startup lighting commands. Use the same signal for every print-start path that Prism monitors. Define the signal in a loaded Klipper config file. [Klipper macro variables](https://www.klipper3d.org/Command_Templates.html#variables)

```ini
[gcode_macro PRISM_PRINT_START_DONE]
description: Hand off lighting to Prism after print startup
variable_sequence: 0
gcode:
    {% set sequence = printer["gcode_macro PRISM_PRINT_START_DONE"].sequence + 1 %}
    SET_GCODE_VARIABLE MACRO=PRISM_PRINT_START_DONE VARIABLE=sequence VALUE={sequence}
```

Start `drive-leds` with `--wait-for-print-start` while idle, then start the print. This flag also works with `--klipper-pause-effect`. Prism logs `LED output waiting for PRISM_PRINT_START_DONE` and waits for a fresh increment before it submits lighting for the active job. If Prism connects during an active job and cannot establish that startup completed, it waits for a fresh signal or for the job to end. A timed trial that ends while startup is still blocking writes reports any restoration it could not safely submit.

### Apply automatic lighting

Finished and cancelled jobs return to the idle colour. Before using dedicated white, Prism checks the layout's colour order against Klipper's active configuration and checks it again after reconnecting. Prism checks for fresh ready and job status before each write, skips unchanged pixels and sends at most four commands in each batch, with at least half a second between batches. If a job or Klipper availability changes mid-frame, Prism drops the remaining commands. A failed write stops the controller. In continuous mode, Ctrl+C stops further updates and leaves the current LED colour in place.

For a temporary live trial, use `--apply --trial-seconds` in place of `--once`:

```bash
prism drive-leds --url ws://PRINTER_IP:7125/websocket \
  --layout layouts/voron-v0.toml --device 'neopixel daylight' --apply --trial-seconds 120
```

When the timer expires or you press Ctrl+C, Prism stops submitting lighting updates and waits for any in-flight LED batch to finish before restoring the saved RGBW values. Moonraker can hold a G-code request behind a running print-start macro, so Prism allows up to 120 seconds per batch for acknowledgement. Prism preserves colours that were changed elsewhere. If an unacknowledged update may still be queued or Klipper is unavailable, Prism reports which restoration could not be verified. [Moonraker G-code API](https://moonraker.readthedocs.io/en/stable/external_api/printer/#run-a-gcode-command)

## Install on the printer host

The [deployment guide](deploy/README.md) covers the Raspberry Pi virtual environment, a read-only systemd service, and optional Moonraker updates.

## Develop

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,moonraker]'
python -m pytest
ruff check .
ruff format --check .
```

The WebSocket test uses a fake Moonraker server on loopback. See [DEVELOPMENT.md](DEVELOPMENT.md) for the architecture, research, and roadmap.
