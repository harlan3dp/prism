"""Command-line entry point for the offline Prism demo."""

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path

from prism.klipper_led import plan_led_commands
from prism.layout import Layout, LayoutError, load_layout
from prism.simulator import DEFAULT_LAYOUT, DEMO, SCENES, TerminalLEDs, render_zones, simulate
from prism.state import PrinterSnapshot, State, active_conditions, primary_state
from prism.theme import job_zone_effect, zone_effect


def _progress_fraction(value: str) -> float:
    try:
        percent = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("progress must be a percentage from 0 to 100") from error
    if not 0 <= percent <= 100:
        raise argparse.ArgumentTypeError("progress must be a percentage from 0 to 100")
    return percent / 100


def _preview_snapshot(scene: str, progress: float | None) -> PrinterSnapshot:
    snapshot = SCENES[scene]
    return (
        replace(snapshot, progress=progress)
        if scene == "printing" and progress is not None
        else snapshot
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Preview Klipper lighting with Prism.")
    commands = parser.add_subparsers(dest="command", required=True)
    simulator = commands.add_parser("simulate", help="render a printer-free LED demo")
    simulator.add_argument(
        "--scene",
        action="append",
        choices=SCENES,
        help="select a scene and repeat the option to build a sequence",
    )
    simulator.add_argument("--play", action="store_true", help="pace the preview in real time")
    simulator.add_argument("--no-colour", action="store_true", help="print hex RGB values")
    simulator.add_argument("--layout", type=Path, help="use an LED layout from a TOML file")
    simulator.add_argument(
        "--view", choices=("zones", "devices"), default="zones", help="preview zones or LED chains"
    )
    planner = commands.add_parser(
        "plan-leds", help="print the Klipper commands for one simulated lighting frame"
    )
    planner.add_argument("--layout", type=Path, required=True, help="load this LED layout")
    planner.add_argument(
        "--scene", choices=SCENES, required=True, help="sample this printer scene"
    )
    for preview in (simulator, planner):
        preview.add_argument(
            "--animate", action="store_true", help="preview configured pause and error effects"
        )
        preview.add_argument(
            "--progress",
            type=_progress_fraction,
            metavar="PERCENT",
            help="simulated print progress from 0 to 100",
        )
    watcher = commands.add_parser(
        "watch", help="observe Moonraker without sending printer commands"
    )
    inspector = commands.add_parser(
        "inspect-leds", help="list Klipper LED objects and optionally check a layout"
    )
    inspector.add_argument(
        "--layout", type=Path, help="check device names and counts in this layout"
    )
    tester = commands.add_parser("test-led", help="briefly test and restore one NeoPixel")
    tester.add_argument("--url", required=True, help="Moonraker WebSocket URL")
    tester.add_argument("--device", required=True, help="full NeoPixel object name")
    tester.add_argument("--index", required=True, type=int, help="one-based pixel index")
    driver = commands.add_parser("drive-leds", help="preview or apply job-state lighting")
    driver.add_argument("--url", required=True, help="Moonraker WebSocket URL")
    driver.add_argument("--layout", type=Path, required=True, help="LED layout TOML file")
    driver.add_argument(
        "--device", action="append", required=True, help="full lighting object name, repeatable"
    )
    driver.add_argument(
        "--apply", action="store_true", help="send the planned commands to Klipper"
    )
    driver.add_argument(
        "--effects", type=Path, help="load saved web effects for the selected layout"
    )
    driver.add_argument("--once", action="store_true", help="process the current state and exit")
    driver.add_argument("--animate", action="store_true", help="play configured job effects")
    driver.add_argument(
        "--klipper-pause-effect",
        metavar="NAME",
        help="use a configured Klipper LED Effect on pause",
    )
    driver.add_argument(
        "--trial-seconds", type=float, help="apply for a limited time, then restore saved colours"
    )
    driver.add_argument(
        "--wait-for-print-start",
        action="store_true",
        help="wait for the PRISM_PRINT_START_DONE macro before applying print lighting",
    )
    for command in (watcher, inspector):
        command.add_argument(
            "--url", default="ws://127.0.0.1:7125/websocket", help="Moonraker WebSocket URL"
        )
    args = parser.parse_args(argv)

    if args.command in {"watch", "inspect-leds", "test-led", "drive-leds"}:
        try:
            from prism.moonraker import MoonrakerError
        except ModuleNotFoundError as error:
            if error.name != "websockets":
                raise
            parser.error(f"install Prism with the moonraker extra to use {args.command}")
        try:
            if args.command == "watch":
                asyncio.run(watch(args.url))
            elif args.command == "inspect-leds":
                layout = load_layout(args.layout) if args.layout else None
                if not asyncio.run(inspect_leds(args.url, layout)):
                    parser.exit(1)
            elif args.command == "test-led":
                from prism.led_test import Pixel, led_test

                pixel = Pixel(args.device, args.index)
                api_key = os.environ.get("PRISM_MOONRAKER_API_KEY")
                trial, saved = asyncio.run(led_test(args.url, pixel, api_key))
                print(f"{pixel.object_name}: verified pixel {pixel.index} at RGBW {trial}")
                print(f"Restored and verified saved RGBW {saved}.")
            else:
                from prism.automatic import AutomaticOutput, drive_leds, selected_layout
                from prism.klipper_effect import PauseEffect
                from prism.print_start import PrintStartHandoff

                logging.basicConfig(level=logging.WARNING, format="%(message)s")
                layout = selected_layout(load_layout(args.layout), args.device)
                overrides = None
                if args.effects:
                    from prism.profiles import read_profiles

                    overrides = read_profiles(args.effects).get(args.layout.stem, {})
                    if not overrides:
                        raise LayoutError(f"No saved effects found for {args.layout.stem!r}")
                output = AutomaticOutput(
                    layout,
                    args.url,
                    args.apply,
                    report=lambda message: print(message, flush=True),
                    api_key=os.environ.get("PRISM_MOONRAKER_API_KEY"),
                    overrides=overrides,
                    pause_effect=(
                        PauseEffect.for_layout(args.klipper_pause_effect, layout)
                        if args.klipper_pause_effect is not None
                        else None
                    ),
                    print_start=PrintStartHandoff() if args.wait_for_print_start else None,
                )
                asyncio.run(
                    drive_leds(
                        output,
                        once=args.once,
                        trial_seconds=args.trial_seconds,
                        animate=args.animate,
                    )
                )
        except (ValueError, OSError, MoonrakerError) as error:
            parser.exit(1, f"{error}\n")
        except KeyboardInterrupt:
            if args.command == "test-led":
                parser.exit(130, "LED test interrupted.\n")
        return

    if args.command == "plan-leds":
        try:
            layout = load_layout(args.layout)
            snapshot = _preview_snapshot(args.scene, args.progress)
            state = primary_state(active_conditions(snapshot))
            effects = {
                zone.name: job_zone_effect(state, zone)
                if args.animate
                else zone_effect(state, zone.name)
                for zone in layout.zones
            }
            frames = render_zones(
                layout,
                effects,
                elapsed=0,
                progress=snapshot.progress if state is State.PRINTING else None,
            )
            for line in plan_led_commands(layout, frames):
                print(line)
        except LayoutError as error:
            planner.error(str(error))
        return

    output = TerminalLEDs(sys.stdout, colour=sys.stdout.isatty() and not args.no_colour)
    try:
        layout = load_layout(args.layout) if args.layout else DEFAULT_LAYOUT
    except LayoutError as error:
        simulator.error(str(error))
    asyncio.run(
        simulate(
            (_preview_snapshot(scene, args.progress) for scene in args.scene or DEMO),
            output,
            play=args.play,
            layout=layout,
            show_devices=args.view == "devices",
            animate=args.animate,
        )
    )


async def watch(url: str) -> None:
    from prism.moonraker import watch_printer

    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    async with aclosing(
        watch_printer(url, api_key=os.environ.get("PRISM_MOONRAKER_API_KEY"))
    ) as updates:
        async for snapshot in updates:
            conditions = active_conditions(snapshot)
            labels = ", ".join(sorted(conditions))
            print(f"{primary_state(conditions)} (conditions: {labels})", flush=True)


async def inspect_leds(url: str, layout: Layout | None) -> bool:
    from prism.moonraker import discover_leds, layout_issues

    leds = await discover_leds(url, api_key=os.environ.get("PRISM_MOONRAKER_API_KEY"))
    if not leds:
        print("No supported Klipper LED objects found.")
    for led in leds:
        if led.pixel_count is None:
            description = "unknown pixel count"
        else:
            unit = "pixel" if led.pixel_count == 1 else "pixels"
            description = f"{led.pixel_count} {unit}"
        print(f"{led.object_name}: {description}")

    if layout is None:
        return True
    issues = layout_issues(layout, leds)
    if not issues:
        print("Layout matches the discovered LED objects.")
        return True
    for issue in issues:
        print(f"Layout: {issue}", file=sys.stderr)
    return False
