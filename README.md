# rgb-heat

Fades your case LEDs between colors based on CPU temperature, using
[OpenRGB](https://openrgb.org). Linux only, since it reads the temperature from hwmon in `/sys`.

Tested on one machine so far: Ryzen 7 7700, MSI PRO B650-A WIFI, OpenRGB 1.1, with a 12V RGB
strip on the JRGB2 header. Other hardware may need different options, or may not work.

## Setup

You need OpenRGB, [uv](https://docs.astral.sh/uv/) and Python 3.11+.

1. Start the OpenRGB SDK server, either with `openrgb --server` or from the **SDK Server** tab in
   the GUI. To have it start at login, add `--server` to **Custom Arguments** under
   Settings → General → Autostart.
2. Install and run:

   ```sh
   git clone https://github.com/Max-Pare/rgb-heat
   cd rgb-heat
   uv sync
   .venv/bin/python led_heat.py -v
   ```

## Options

By default the script controls every motherboard device and fades from blue at 45°C to red-orange
at 85°C, reading `k10temp`/`Tctl` (AMD CPUs).

| Option | Purpose |
|---|---|
| `--stop TEMP:RRGGBB` | Gradient stop, repeatable. Replaces the default gradient |
| `--brightness PERCENT` | Scale all colors to this brightness, 0-100, default 100 |
| `--device NAME` | Device name substring, repeatable |
| `--zone NAME` | Only color this zone, repeatable |
| `--zone-size ZONE=COUNT` | Set the LED count of an addressable zone, e.g. `JRAINBOW1=30` |
| `--chip`, `--sensor` | hwmon chip and label, e.g. `--chip coretemp --sensor "Package id 0"` for Intel |
| `--smoothing SECONDS` | Temperature smoothing time constant, default 5, 0 to disable |
| `--interval SECONDS` | Time between updates, default 0.5 |
| `--refresh SECONDS` | How often to resend the color and re-check the mode, default 30 |
| `--host`, `--port` | SDK server address, default `127.0.0.1:6742` |
| `-v` | Log every color change |

Run `sensors` to see your chip and sensor labels, and `openrgb -ld` to see device and zone names.

Colors blend through HSV the short way round the hue circle, so blue to red passes through
magenta. Add stops to choose a different path:

```sh
.venv/bin/python led_heat.py --stop 32:B2FF60 --stop 50:FFAA00 --stop 75:FF0505 --zone JRGB2
```

## Run at login

```sh
mkdir -p ~/.config/systemd/user
sed "s|/path/to/rgb-heat|$PWD|g" led-heat.service.example > ~/.config/systemd/user/led-heat.service
systemctl --user daemon-reload
systemctl --user enable --now led-heat
```

Add your options to the `ExecStart` line in the installed unit. Logs:
`journalctl --user -u led-heat -f`

A `No matching OpenRGB device` line right after login is normal if OpenRGB is still detecting
hardware. The service exits and systemd restarts it 5 seconds later.

## Troubleshooting

**The LEDs stay on a rainbow effect, but the log says `Static mode`.** On the tested MSI board,
some mode changes reset the controller's USB connection. Direct and Rainbow wave requests have
both triggered it. The board then falls back to its saved effect, while OpenRGB keeps writing to
the old device and still reports success. The script can't detect this. To check for it:

```sh
ls -l /proc/$(pgrep -x openrgb)/fd | grep hidraw
```

If the path ends in `(deleted)`, restart OpenRGB and the script will reconnect. Avoid switching
the board's mode while the script is running.
