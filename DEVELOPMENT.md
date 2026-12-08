# Developing Prism

## First milestone

Prism can replay scripted printer telemetry and preview LED frames using a built-in demo layout or a custom TOML layout. The terminal shows the selected state, every active condition, and the rendered pixels in zone or device order. The simulator uses solid colours, a time-based pulse and a purple scanner for gantry levelling. Startup and completion use pulses for now, and heating and cooling use fixed colours in place of temperature gradients. The read-only Moonraker observer reports available states on the terminal. [README](README.md)

## Architecture

The data flow is **printer source → normalized snapshot → active conditions → lighting policy → zone effect → frame → output**.

- **Printer input.** The simulator and async Moonraker adapter both supply immutable `PrinterSnapshot` values. The adapter owns JSON-RPC, connection lifecycle, discovery and subscription data. It normalizes Moonraker's status before it reaches the resolver.
- **Detection and priority.** `active_conditions` retains simultaneous facts such as printing and heating. `primary_state` picks the first match in the documented code order. Unavailable lifecycle states suppress stale job data. A ready printer's job error wins over routine activity and thermal conditions. Terminal job results are kept visible in the preview. Timed result holds and post-print cooldown transitions belong in future lighting policy.
- **Theme, zones and effects.** Themes choose effects per zone. The layout validates user-configured panels and chains, then flattens each zone's segments into an ordered list of one-based LED addresses. Rendering produces one immutable RGB frame per zone. Routing makes a sparse pixel map per device so unassigned pixels can be preserved by a future backend. Live rendering should use local monotonic time, which is separate from Klipper's event clock.
- **Outputs.** The terminal backend consumes rendered pixels. The Moonraker inspector discovers configured LED objects and validates layout chain counts. The one-shot NeoPixel test verifies the write path on an idle printer and restores the saved RGBW value. The automatic controller compares the requested frame with Klipper, rechecks job and lifecycle status before paced batches, and targets only explicitly selected lighting devices. It uses one WebSocket for subscriptions and reuses a separate writer connection during an animation. Steady-state updates open a writer only when needed. The NeoPixel backend maps neutral RGB colours to dedicated white on opted-in pixels with a verified RGBW channel order. In timed trials, Prism records exact colour values immediately before each attempted batch and verifies restoration when the trial ends. It skips pixels changed by another writer. The PWM backend maps a logical pixel to a duty cycle and validates the configured PWM scale. PWM and live animation scheduling have been tested against a fake Moonraker peer. Both still need physical bench testing.
- **Configuration and web.** Layouts load from TOML and validate before playback. New layout examples can describe other toolheads and light bars without device-specific logic. Put the future web API over the same state, configuration and preview logic used by the service.

```text
pyproject.toml          Package, development dependencies, pytest and Ruff
src/prism/
  cli.py                Command-line entry point
  moonraker.py          Read-only WebSocket observer
  simulator.py          Printer scenes, playback and terminal output
  layout.py             TOML validation and zone-to-device pixel routing
  state.py              Snapshot, conditions and priority
  theme.py              Built-in palette and per-zone effect selection
  effects.py            Pure RGB frame rendering
tests/                  State, scanner, simulator and fake Moonraker tests
```

## Moonraker integration

1. Connect to Moonraker's primary `/websocket` via JSON-RPC. Use configured authorization if the host requires it. Query `server.info` for the initial lifecycle. React to Klippy ready, shutdown and disconnect notifications. During startup or recovery, use bounded readiness checks when needed. [Moonraker setup](https://moonraker.readthedocs.io/en/latest/external_api/introduction/) · [Server info](https://moonraker.readthedocs.io/en/latest/external_api/server/#query-server-info) · [Notifications](https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/) · [Authorization](https://moonraker.readthedocs.io/en/latest/external_api/authorization/)
2. Once ready, use `printer.objects.list` to discover capabilities. Subscribe with `printer.objects.subscribe` to the supported fields used by Prism, currently job state and heater telemetry. Use the returned status as the initial cache, then merge each `notify_status_update` at object-field level. Use `heaters.available_heaters` to discover optional heaters and seed subscriptions for their temperature and target fields. [Moonraker printer status](https://moonraker.readthedocs.io/en/stable/external_api/printer/#printer-status-requests) · [Klipper status reference](https://www.klipper3d.org/Status_Reference.html)
3. When the socket or Klippy goes away, invalidate cached data and wait for fresh status before writing to Klipper. Retry connection with capped backoff and jitter, then rediscover and resubscribe. Keep missing telemetry unknown and report unavailable capabilities. The fake Moonraker peer covers reconnects, partial updates and omitted objects. Progress zones subscribe to `virtual_sdcard.progress` when selected and request an LED update only when the leading pixel crosses a brightness step. [Moonraker lifecycle guidance](https://moonraker.readthedocs.io/en/latest/external_api/introduction/#websocket-setup) · [Klipper virtual SD status](https://www.klipper3d.org/Status_Reference.html#virtual_sdcard)

The observer currently infers heating at 2 °C below a nonzero target and cooling at 45 °C or above with a zero target. These are provisional lighting rules. Add hysteresis and target history when thermal settings become configurable.

### Detection coverage

| State | Coverage | Evidence or proposed policy |
| --- | --- | --- |
| Disconnected | Reliable availability signal | Socket loss or Klippy disconnect. Keep the reason for diagnostics. [Notifications](https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/) |
| Startup | Best effort | `server.info.klippy_state` can report startup, which may pass before a client sees it. [Moonraker printer objects](https://moonraker.readthedocs.io/en/latest/printer_objects/#webhooks) |
| Idle | Derived | Ready with a known inactive job and no applicable lighting conditions. `idle_timeout` describes Klipper activity and can also reflect manual G-code. [Klipper idle timeout](https://www.klipper3d.org/Status_Reference.html#idle_timeout) |
| Heating | Inferred | A configured heater is below a nonzero target by a tolerance. Use hysteresis to prevent flicker and keep this independent of print state. [Heater telemetry](https://www.klipper3d.org/Status_Reference.html#heater) |
| Homing | Optional integration | `toolhead.homed_axes` records axes considered homed. Detecting active homing needs an explicit event source. [Toolhead status](https://www.klipper3d.org/Status_Reference.html#toolhead) |
| Gantry levelling | Optional integration | `quad_gantry_level.applied` and `z_tilt.applied` indicate successful application. Active levelling needs an explicit event source. [Klipper status reference](https://www.klipper3d.org/Status_Reference.html) |
| Bed meshing | Optional integration | `bed_mesh` exposes active mesh data and profiles. An event source is needed for the probing interval. [Bed mesh status](https://www.klipper3d.org/Status_Reference.html#bed_mesh) |
| Z calibration | Workflow-specific | `manual_probe.is_active` can indicate a manual probe session. The broader activity depends on the installed probe and calibration workflow. [Manual probe status](https://www.klipper3d.org/Status_Reference.html#manual_probe) |
| Printing, paused | Reliable for virtual SD jobs | `print_stats.state` describes the print. `pause_resume.is_paused`, when configured, can add pause context. [Moonraker print status](https://moonraker.readthedocs.io/en/latest/external_api/introduction/#basic-print-status) · [Pause status](https://www.klipper3d.org/Status_Reference.html#pause_resume) |
| Filament change | Optional integration | A paused job or a runout signal alone does not identify a filament-change workflow. Use an explicit event when available. [Klipper status reference](https://www.klipper3d.org/Status_Reference.html) |
| Cooling | Inferred | A monitored heater with a lowered or zero target remains above a chosen temperature threshold. Track target transitions and use hysteresis. [Heater telemetry](https://www.klipper3d.org/Status_Reference.html#heater) |
| Complete, cancelled | Reliable for reported virtual SD job results | Klipper reports `complete` or `cancelled`. A result already present on connection is historical context and should not retrigger a celebration. [Klipper print status implementation](https://github.com/Klipper3d/klipper/blob/master/klippy/extras/print_stats.py) |
| Error | Reliable for reported lifecycle or virtual SD job errors | Startup errors come from `server.info`. Job errors come from `print_stats.state`. [Server info](https://moonraker.readthedocs.io/en/latest/external_api/server/#query-server-info) · [Klipper print status implementation](https://github.com/Klipper3d/klipper/blob/master/klippy/extras/print_stats.py) |
| Shutdown | Reliable when observed | Klippy can report shutdown before disconnecting. Host or MCU power loss can surface only as loss of availability. [Lifecycle notifications](https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/) |

Evaluate optional integration for active calibration and filament-change workflows after validating basic detection. Keep ordinary setup free of required edits to print macros. Klipper and Moonraker document G-code response streams, which do not provide a portable activity feed for commands nested in macros. [Klipper API](https://www.klipper3d.org/API_Server.html#gcodesubscribe_output) · [Moonraker notifications](https://moonraker.readthedocs.io/en/latest/external_api/jsonrpc_notifications/)

## Rendering and hardware decision

| Path | Capability and maintenance | Performance hypothesis |
| --- | --- | --- |
| **Prism rendering with native Klipper LED writes** | Use the same portable renderer for preview and hardware. No Klipper extension to install. Ownership, batching and rate limits are Prism's responsibility. [Klipper LED commands](https://www.klipper3d.org/G-Codes.html#led) | Sparse or uniform changes should be cheap at modest rates. Per-pixel animations across long chains can generate many commands. |
| **Optional Klipper LED Effect adapter** | Trigger configured effects over Moonraker on state changes. The extension supports layers, LED ranges and fades, and requires installation and printer configuration. The documented `run_on_error` option is unsupported. [Extension setup](https://github.com/julianschill/klipper-led_effect) · [Effect reference](https://github.com/julianschill/klipper-led_effect/blob/master/docs/LED_Effect.md) | Moves per-frame work into Klippy and reduces RPC traffic. Measure host and MCU impact at the same frame rates and chain lengths. |
| **Optional external WLED adapter** | Map zones to WLED segments and call presets or direct state updates. Moonraker's configured WLED component exposes high-level management. The WLED JSON API exposes finer control. [Moonraker WLED endpoints](https://moonraker.readthedocs.io/en/latest/external_api/devices/#wled-endpoints) · [WLED JSON API](https://kno.wled.ge/interfaces/json-api/) | Controller-local effects can keep animation traffic off Klipper and may remain available through a Klipper shutdown if separately powered and reachable. |

Start with Prism's Python renderer, then trial native Klipper output at modest rates. Consider the LED Effect adapter for supported installations when measurements justify it. Avoid two writers controlling the same pixels. The LED Effect repository ships GPLv3 text, and WLED declares EUPL-1.2-or-later. This scaffold uses original implementation code and public documentation. Review compatibility before incorporating third-party code, and agree on Prism's license before public distribution. [LED Effect license](https://github.com/julianschill/klipper-led_effect/blob/master/LICENSE) · [WLED license](https://github.com/wled/WLED/blob/main/LICENSE)

### Hardware constraints

- Use loaded LED objects and `color_data` to help discover configured devices and chain lengths. Verify channel capabilities separately, because reported colours have four components even on devices with fewer channels. CAN toolhead LEDs can appear as ordinary Klipper LED objects. Physical zone names and intended use still need user input. Only explicitly designated lighting pins should be eligible for PWM output. [Klipper LED status](https://www.klipper3d.org/Status_Reference.html#led) · [Klipper configuration](https://www.klipper3d.org/Config_Reference.html)
- For native LED control while ready, use an allowlist of configured lighting targets and commands. Coalesce updates, skip unchanged frames, cap both frame rate and command rate, and keep at most the latest pending frame per device. `SET_LED` supports one-based indices and batching with `TRANSMIT=0` before the final transmission. Use `SYNC=0` for unsynchronized lighting updates to avoid resetting idle timeout. Batch submission reduces RPC overhead while Klipper still processes the individual commands. [Klipper LED commands](https://www.klipper3d.org/G-Codes.html#led) · [Moonraker G-code API](https://moonraker.readthedocs.io/en/stable/external_api/printer/#run-a-gcode-command)
- When Klipper is unavailable, stop Klipper output. PWM output pins can have an MCU `shutdown_value`. An addressable chain can retain its last colour if powered and no new frame reaches it, so an off or error effect is best effort on MCU-connected hardware. Exercise reconnect and shutdown on a bench, and compare host load, RPC rates and print behaviour with lighting enabled and disabled. [Klipper PWM configuration](https://www.klipper3d.org/Config_Reference.html#output_pin) · [LED Effect shutdown limitation](https://github.com/julianschill/klipper-led_effect/blob/master/docs/LED_Effect.md)

## Roadmap

| Phase | Deliverable | Exit check |
| --- | --- | --- |
| 1. Foundation | Terminal simulator, read-only async Moonraker input and normalized state | Replay a full simulated sequence and pass fixture tests for live-adapter startup, deltas, disconnect and resubscription |
| 2. Lighting engine | Zone mapping, RGBW model, effects, transitions, priority rules and validated configuration | Render repeatable frames for mapped zones and verify invalid configuration is rejected before applying it |
| 3. Hardware | Rate-limited Klipper RGB/RGBW and PWM, then evaluate LED Effect and WLED adapters | Test toolhead and chamber output on the Voron 2.4 and check a second configuration on the V0. Record printer-load and shutdown observations |
| 4. Web | Live status, mapping editor, preview, brightness and overrides, theme exchange and diagnostics | Complete the setup and preview flow on mobile and desktop |
| 5. Release | License, systemd service, Moonraker Update Manager, install and uninstall, CI, docs and example themes | Verify clean install, update and removal on supported hosts, including the Python version available on the CB1 |

## Collaboration

Prism development is agent-led. The current theme includes your warm idle colour and solid orange logo during heating.

The scanner calculates how many whole steps have elapsed, reflects that count at the end of the strip, and returns an immutable frame. It reuses your zero- and one-pixel cases and your idea of building the frame with tuple repetition. The regular pytest suite covers the scanner contract and verifies it through the levelling preview.
