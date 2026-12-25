#!/usr/bin/env python3
"""Fade OpenRGB-controlled LEDs from a cool to a warm color as CPU temperature rises.

Talks to a running OpenRGB instance through its SDK server (start OpenRGB with --server).
"""

import argparse
import colorsys
import logging
import math
import time
import warnings
from pathlib import Path

from openrgb import OpenRGBClient
from openrgb.utils import DeviceType, OpenRGBDisconnected, RGBColor

log = logging.getLogger("led-heat")

# Static first: MSI Mystic Light lists Direct but refuses it, and mode changes can reset its USB connection
PER_LED_MODES = ("static", "direct")


def find_sensor(chip, label):
    """Locate a hwmon temp input by chip name and label; hwmonN numbering is not stable across boots."""
    for hwmon in sorted(Path("/sys/class/hwmon").iterdir()):
        if (hwmon / "name").read_text().strip() != chip:
            continue
        for lbl in sorted(hwmon.glob("temp*_label")):
            if lbl.read_text().strip() == label:
                return lbl.with_name(lbl.name.replace("_label", "_input"))
    raise SystemExit(f"No hwmon sensor {label!r} on chip {chip!r}; check `sensors` output")


def read_temp(path):
    return int(path.read_text()) / 1000


def parse_stop(text):
    """'45:0050ff' -> (45.0, (0, 80, 255))"""
    temp, _, hexcolor = text.partition(":")
    hexcolor = hexcolor.lstrip("#")
    try:
        return float(temp), tuple(int(hexcolor[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected TEMP:RRGGBB, got {text!r}") from None


def parse_zone_size(text):
    """'JRAINBOW1=30' -> ('JRAINBOW1', 30)"""
    name, _, size = text.partition("=")
    try:
        return name, int(size)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected ZONE=COUNT, got {text!r}") from None


def parse_brightness(text):
    """'40' or '40%' -> 0.4"""
    try:
        percent = float(text.removesuffix("%"))
    except ValueError:
        percent = -1
    if not 0 <= percent <= 100:
        raise argparse.ArgumentTypeError(f"expected a percentage from 0 to 100, got {text!r}")
    return percent / 100


def dim(color, brightness):
    return tuple(round(c * brightness) for c in color)


def mix_hsv(a, b, f):
    """Blend two RGB colors in HSV, the short way round the hue circle, so the fade stays saturated."""
    h0, s0, v0 = colorsys.rgb_to_hsv(*(c / 255 for c in a))
    h1, s1, v1 = colorsys.rgb_to_hsv(*(c / 255 for c in b))
    dh = (h1 - h0 + 0.5) % 1 - 0.5
    rgb = colorsys.hsv_to_rgb((h0 + dh * f) % 1, s0 + (s1 - s0) * f, v0 + (v1 - v0) * f)
    return tuple(round(c * 255) for c in rgb)


def gradient(stops, temp):
    if temp <= stops[0][0]:
        return stops[0][1]
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if temp <= t1:
            return mix_hsv(c0, c1, (temp - t0) / (t1 - t0))
    return stops[-1][1]


def connect(args):
    while True:
        try:
            return OpenRGBClient(args.host, args.port, name="led-heat")
        except OSError as e:
            log.warning("OpenRGB SDK server not reachable at %s:%d (%s), retrying in 5s", args.host, args.port, e)
            time.sleep(5)


def in_per_led_mode(dev):
    return dev.modes[dev.active_mode].name.lower() in PER_LED_MODES


def set_per_led_mode(dev):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for mode in PER_LED_MODES:
            if any(m.name.lower() == mode for m in dev.modes):
                dev.set_mode(mode)
                # set_mode() marks a refused mode as active locally, so ask the device what it really did
                dev.update()
                if dev.modes[dev.active_mode].name.lower() == mode:
                    return


def setup_targets(client, args):
    """Put matching devices in a per-LED mode, resize zones, and return the devices and the objects to color."""
    if args.device:
        devices = [d for d in client.devices if any(n.lower() in d.name.lower() for n in args.device)]
    else:
        devices = client.get_devices_by_type(DeviceType.MOTHERBOARD)
    if not devices:
        raise SystemExit("No matching OpenRGB device. Available: " + ", ".join(d.name for d in client.devices))

    sizes = dict(args.zone_size)
    targets = []
    for dev in devices:
        set_per_led_mode(dev)
        for zone in dev.zones:
            if zone.name in sizes and len(zone.leds) != sizes[zone.name]:
                zone.resize(sizes[zone.name])
        # resize() only refreshes the zone, so re-read the device for current LED counts
        dev.update()
        zones = [z for z in dev.zones if (not args.zone or z.name in args.zone) and z.leds]
        log.info("Controlling %s in %s mode: %s", dev.name, dev.modes[dev.active_mode].name,
                 ", ".join(f"{z.name} ({len(z.leds)} LEDs)" for z in zones))
        # One packet for the whole device unless a subset of zones was asked for
        targets.extend(zones if args.zone else [dev])
    return devices, targets


def run(args, sensor):
    client = connect(args)
    devices, targets = setup_targets(client, args)
    temp = read_temp(sensor)
    last_color, last_sent = None, 0.0
    prev = last_mode_check = time.monotonic()
    while True:
        now = time.monotonic()
        # Exponential moving average: Tctl jumps several degrees on short bursts of load
        alpha = 1 - math.exp(-(now - prev) / args.smoothing) if args.smoothing > 0 else 1
        temp += alpha * (read_temp(sensor) - temp)
        prev = now
        color = gradient(args.stop, temp)
        # Suspend or another app can switch the board to an effect, which ignores color writes
        if now - last_mode_check >= args.refresh:
            last_mode_check = now
            for dev in devices:
                dev.update()
                if not in_per_led_mode(dev):
                    log.info("%s left per-LED mode (now %s), switching back", dev.name, dev.modes[dev.active_mode].name)
                    set_per_led_mode(dev)
                    last_color = None
        # Periodic resend restores the color after suspend or another app touching the LEDs
        if color != last_color or now - last_sent >= args.refresh:
            for target in targets:
                target.set_color(RGBColor(*color), fast=True)
            log.debug("%.1f°C -> #%02x%02x%02x", temp, *color)
            last_color, last_sent = color, now
        time.sleep(args.interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1", help="OpenRGB SDK server host (default: %(default)s)")
    parser.add_argument("--port", type=int, default=6742, help="OpenRGB SDK server port (default: %(default)s)")
    parser.add_argument("--chip", default="k10temp", help="hwmon chip name (default: %(default)s)")
    parser.add_argument("--sensor", default="Tctl", help="hwmon temperature label (default: %(default)s)")
    parser.add_argument("--stop", type=parse_stop, action="append",
                        help="gradient stop TEMP:RRGGBB, repeatable (default: 45:0050ff 85:ff2000)")
    parser.add_argument("--brightness", type=parse_brightness, default="100", metavar="PERCENT",
                        help="scale all colors to this brightness, 0-100 (default: %(default)s)")
    parser.add_argument("--device", action="append",
                        help="device name substring, repeatable (default: all motherboards)")
    parser.add_argument("--zone", action="append", help="zone name to color, repeatable (default: all zones)")
    parser.add_argument("--zone-size", type=parse_zone_size, action="append", default=[], metavar="ZONE=COUNT",
                        help="LED count for an addressable zone, e.g. JRAINBOW1=30, repeatable")
    parser.add_argument("--smoothing", type=float, default=5.0,
                        help="temperature smoothing time constant in seconds, 0 to disable (default: %(default)s)")
    parser.add_argument("--interval", type=float, default=0.5, help="seconds between updates (default: %(default)s)")
    parser.add_argument("--refresh", type=float, default=30.0,
                        help="resend the color at least this often, in seconds (default: %(default)s)")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every color change")
    args = parser.parse_args()
    args.stop = sorted(args.stop or [parse_stop("45:0050ff"), parse_stop("85:ff2000")])
    # Dimming the stops dims the whole gradient, since the HSV blend is linear in value
    args.stop = [(temp, dim(color, args.brightness)) for temp, color in args.stop]

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    sensor = find_sensor(args.chip, args.sensor)
    log.info("Reading %s (%s/%s), currently %.1f°C", sensor, args.chip, args.sensor, read_temp(sensor))

    while True:
        try:
            run(args, sensor)
        except (OSError, OpenRGBDisconnected) as e:
            log.warning("Lost connection to OpenRGB (%s), reconnecting", e)
            time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
