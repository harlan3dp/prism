# Run Prism on the printer host

Use a Linux host with systemd, Python 3.11 or later, and Python's `venv` module. The examples assume the printer account is `pi`, the checkout is at `/home/pi/prism`, and Moonraker serves its primary WebSocket on loopback port 7125. Adjust the account, paths, and URL for your host.

For stock NeoPixels, the [native Klipper extra](klipper/README.md) is an
opt-in alternative to the G-code service below. Assign each LED chain to one
writer.

## Install and preview

From an authenticated Prism checkout, run these commands as the printer account.

```bash
cd ~/prism
bash deploy/install.sh
mkdir -p ~/.config/prism
cp -n layouts/voron-v2.4.toml ~/.config/prism/voron-v2.4.toml
~/.local/share/prism/venv/bin/prism drive-leds \
  --url ws://127.0.0.1:7125/websocket \
  --layout ~/.config/prism/voron-v2.4.toml --device 'neopixel disco' --once
```

The last command previews the current frame using live printer status. Keep your layout and saved effects outside the checkout so updates preserve them. Keep the layout's filename stem the same if it has matching web-editor profiles. The installer can also take a virtual environment path, and `PYTHON` selects the interpreter when creating one.

If Moonraker requires an API key, set `PRISM_MOONRAKER_API_KEY` in the foreground command's environment. For the service, put the same assignment in `~/.config/prism/moonraker.env` and set the file's permissions to `0600`.

## Install the system service

Copy [prism.service](prism.service) to `/etc/systemd/system/prism.service`. Edit `User`, the paths, and the explicitly selected `--device` to match the preview. The example service starts in read-only mode.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now prism.service
sudo journalctl -u prism.service -f
```

After a successful timed trial on that host, add `--apply` to the installed unit to enable continuous lighting. Add `--animate` to play pause and print-error effects. Add `--effects /absolute/path/to/effects.json` to use saved editor profiles. Reload systemd and restart Prism after editing the service. Continuous lighting leaves the current LED colour in place when stopped.

For a host with a configured Klipper LED Effect profile, use `--klipper-pause-effect NAME` in place of `--animate`. Add `--wait-for-print-start` after wiring the completion signal into `PRINT_START`. [Klipper effect and print-start setup](../README.md#render-a-pause-effect-in-klipper)

## Run the dashboard on the printer host

Install [prism-web.service](prism-web.service) as `/etc/systemd/system/prism-web.service`
on each printer host. Adjust `User`, `WorkingDirectory`, and the home-directory
paths to match the installation. The service works alongside native `[prism_led]`
or the separate `prism.service`. It connects to the host's Moonraker and reads
LED and printer status. The browser can save effect profiles on the host.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now prism-web.service
```

The first ready Moonraker connection compares the reported LED names and pixel
counts with the two supplied layouts. A match selects that profile. Otherwise
the service creates `~/.config/prism/custom.toml` with one zone per detected
LED device. This file belongs to the printer account, so each printer can have
its own `custom.toml`. Existing files are preserved. If you later change the
wiring, update that file or point `--auto-layout` at a new filename.

For an explicit layout, supply its path with `--layout` and replace
`--auto-layout …` with `--observed-layout FILE_STEM` in the unit's `ExecStart`.
This is useful for PWM devices, selected subsets of lights, and an existing
hand-tuned layout. You can use a systemd drop-in to override `ExecStart` per
host. See [web access and profile setup](../WEB_PREVIEW.md#use-the-dashboard-on-a-printer).

## Update Prism

Update while the printer is idle. From the checkout, run the updater as the printer account.

```bash
cd ~/prism
bash deploy/update.sh
```

The updater fetches `main` from your local `main` branch's configured remote, which defaults to `origin` when no tracking remote is set. It fast-forwards your checkout and refreshes Prism's virtual environment. Nonconflicting local edits are preserved. It leaves the installed service unit and printer configuration alone. After a successful update, restart `prism.service` if you use it. A service with `--apply` will resume live lighting. Use `--venv DIRECTORY` if your service uses a custom virtual environment. If the dependency install fails after the fast-forward, rerun the updater to complete the install before restarting the service. If your checkout predates the updater, first run `git pull --ff-only` from `main` with its GitHub upstream configured.

If you use the web service, restart `prism-web.service` after an update. A new
checkout or an update still needs the one-time web service setup above.

### Update from a bundle

If the printer host cannot authenticate to GitHub, create a Git bundle from a trusted computer with access to Prism.

```bash
git switch main
git pull --ff-only
git bundle create prism-main.bundle main
```

Copy the bundle to the printer account's home directory and update from it.

```bash
cd ~/prism
bash deploy/update.sh --bundle ~/prism-main.bundle
```

If the printer checkout predates the updater, bootstrap it with `git fetch ~/prism-main.bundle refs/heads/main && git merge --ff-only FETCH_HEAD` before running the command above. The bundle retains the original commit IDs and Git history, and the printer's GitHub remote stays configured.

### Use Moonraker Update Manager

To offer updates through Moonraker, add the [update section](moonraker-update.conf) to your Moonraker configuration and add `prism` to the `moonraker.asvc` file in Moonraker's data directory. Match the sample's `path` and `origin` to your checkout. The repository is private, so verify that the account running Moonraker can fetch the repository without a prompt before enabling this integration. Apply Moonraker configuration changes when the printer is idle. [Moonraker Git update configuration](https://moonraker.readthedocs.io/en/stable/configuration/#git-repo-configuration) · [Allowed services](https://moonraker.readthedocs.io/en/stable/configuration/#allowed-services)

The editable install picks up source changes on service restart. The example tracks the development branch. Until Prism has a version tag, some Moonraker frontends may disable their update controls. Use the manual update procedure in that case or if an update changes Python dependencies or package entry points.

## Remove the service

Disable and stop `prism.service`, remove the installed unit, and run `sudo systemctl daemon-reload`. Remove the Prism update section and the `prism` entry in `moonraker.asvc` if configured. The checkout, Prism virtual environment, and your layout and effects files are separate and can be retained for later use.

If installed, disable and stop `prism-web.service` and remove its unit too.
