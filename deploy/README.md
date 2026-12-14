# Run Prism on the printer host

Use a Linux host with systemd, Python 3.11 or later, and Python's `venv` module. The examples assume the checkout is at `~/prism` and Moonraker serves its primary WebSocket on loopback port 7125.

For stock NeoPixels, the [managed native Klipper extra](klipper/README.md#managed-install-while-the-printer-is-idle) is an
opt-in alternative to the G-code service below. Assign each LED chain to one
writer.

## Install and preview

From an authenticated Prism checkout, run these commands as the printer account.

```bash
cd ~/prism
bash deploy/install.sh --render-services
mkdir -p ~/.config/prism
cp -n layouts/voron-v2.4.toml ~/.config/prism/voron-v2.4.toml
~/.local/share/prism/venv/bin/prism drive-leds \
  --url ws://127.0.0.1:7125/websocket \
  --layout ~/.config/prism/voron-v2.4.toml --device 'neopixel disco' --once
```

The last command previews the current frame using live printer status. Keep your layout and saved effects outside the checkout so updates preserve them. Keep the layout's filename stem the same if it has matching web-editor profiles. The installer can also take a virtual environment path, and `PYTHON` selects the interpreter when creating one.

Run `--render-services` as the printer account. It fills in that account's
username, config directory, actual checkout and virtual environment paths in
both systemd templates. The generated files go under `~/.config/prism/systemd/`
or `$XDG_CONFIG_HOME/prism/systemd/`. It preserves any files already there.
For an existing virtual environment, append its path after `--render-services`.

To generate a G-code unit for the V0, pass its layout and the verified lighting
device. Repeat `--device` for each chain that service should own.

```bash
bash deploy/install.sh --render-services \
  --layout layouts/voron-v0.toml --device 'neopixel daylight'
```

To keep the layout in your printer config directory, copy it there first and
pass that path instead. The installer checks the supplied devices against the
layout. It does not need a printer connection to generate the units.

Use `--install-services` in place of `--render-services` to have the installer
offer to copy the generated units into `/etc/systemd/system/`. It asks for
confirmation separately for each unit, including when replacing an installed
file. Enter or a negative answer skips that unit. An interactive terminal is
required. Units that differ from existing generated files are left for manual
review. After confirmed copies, the installer reloads systemd. Enable or
start the services you want using the commands below.

If Moonraker requires an API key, set `PRISM_MOONRAKER_API_KEY` in the foreground command's environment. For the service, put the same assignment in `~/.config/prism/moonraker.env` and set the file's permissions to `0600`.

## Install the system service

Review the generated `prism.service` before installing it. The default command
uses the V2.4 layout and `neopixel disco` in read-only mode. For another
printer, set `--layout` and `--device` to the values verified in your preview.

```bash
sudo install -m 0644 ~/.config/prism/systemd/prism.service /etc/systemd/system/prism.service
sudo systemctl daemon-reload
sudo systemctl enable --now prism.service
sudo journalctl -u prism.service -f
```

After a successful timed trial on that host, add `--apply` to the installed unit to enable continuous lighting. Add `--animate` to play pause and print-error effects. Add `--effects /absolute/path/to/effects.json` to use saved editor profiles. Reload systemd and restart Prism after editing the service. Continuous lighting leaves the current LED colour in place when stopped.

For a host with a configured Klipper LED Effect profile, use `--klipper-pause-effect NAME` in place of `--animate`. Add `--wait-for-print-start` after wiring the completion signal into `PRINT_START`. [Klipper effect and print-start setup](../README.md#render-a-pause-effect-in-klipper)

## Run the dashboard on the printer host

Install the generated `prism-web.service` on each printer host. The service
works alongside native `[prism_led]`
or the separate `prism.service`. It connects to the host's Moonraker and reads
LED and printer status. The browser can save effect profiles on the host.

```bash
sudo install -m 0644 ~/.config/prism/systemd/prism-web.service /etc/systemd/system/prism-web.service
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
The updater leaves generated and installed units alone. To keep changes made
in `/etc/systemd/system`, apply any new template settings to that unit by hand.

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

For a managed native install, use the [fetch-only native entry](moonraker-native-update.conf)
in place of the standalone sample. Match its `path` and `origin` to the
clean checkout used by the native manager. The empty `managed_services` list
lets Mainsail update that checkout without restarting a printer service.
The installed native snapshot stays pinned until you run
`python3 deploy/klipper/manage.py update` while idle.
See [Moonraker's Git update configuration](https://moonraker.readthedocs.io/en/latest/configuration/#git-repo-configuration).

On hosts where Moonraker manages Klipper, put `--restart-via-moonraker`
before the manager's install or preflight subcommand to restart Klipper
through its local service API. The manager remembers this option for updates,
rollbacks, and uninstall. Taking ownership from an enabled standalone Prism
service still uses systemd to disable that service at boot.

## Remove the service

Disable and stop `prism.service`, remove the installed unit, and run `sudo systemctl daemon-reload`. Remove the Prism update section and the `prism` entry in `moonraker.asvc` if configured. The checkout, Prism virtual environment, and your layout and effects files are separate and can be retained for later use.

If installed, disable and stop `prism-web.service` and remove its unit too.
