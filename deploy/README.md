# Run Prism on the printer host

Use a Linux host with systemd, Python 3.11 or later, and Python's `venv` module. The examples assume the printer account is `pi`, the checkout is at `/home/pi/prism`, and Moonraker serves its primary WebSocket on loopback port 7125. Adjust the account, paths, and URL for your host.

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

## Update Prism

For a manual update, stop `prism.service`, run these commands as the checkout owner, then start the service again.

```bash
cd ~/prism
git pull --ff-only
bash deploy/install.sh
```

To offer updates through Moonraker, add the [update section](moonraker-update.conf) to your Moonraker configuration and add `prism` to the `moonraker.asvc` file in Moonraker's data directory. Match the sample's `path` and `origin` to your checkout. The repository is private, so verify that the account running Moonraker can fetch the repository without a prompt before enabling this integration. Apply Moonraker configuration changes when the printer is idle. [Moonraker Git update configuration](https://moonraker.readthedocs.io/en/stable/configuration/#git-repo-configuration) · [Allowed services](https://moonraker.readthedocs.io/en/stable/configuration/#allowed-services)

The editable install picks up source changes on service restart. The example tracks the development branch. Until Prism has a version tag, some Moonraker frontends may disable their update controls. Use the manual update procedure in that case or if an update changes Python dependencies or package entry points.

## Remove the service

Disable and stop `prism.service`, remove the installed unit, and run `sudo systemctl daemon-reload`. Remove the Prism update section and the `prism` entry in `moonraker.asvc` if configured. The checkout, Prism virtual environment, and your layout and effects files are separate and can be retained for later use.
