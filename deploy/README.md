# Local demo and tunnel

The research walkthrough runs on this machine at `http://127.0.0.1:8767`.
Cloudflare Tunnel forwards `https://test.matusha.xyz` to that loopback address.
Use `test.matusha.xyz` for tunnel demonstrations in this project.
The previous content at that hostname was explicitly retired by Matt.
This setup does not host the website on ChatGPT Sites.

Install the two user services from this directory:

```sh
cp deploy/environmentexpander-demo.service deploy/environmentexpander-demo-tunnel.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now environmentexpander-demo environmentexpander-demo-tunnel
```

The tunnel credentials and ingress configuration stay outside Git under `~/.config/environmentexpander/cloudflared/`.
The current tunnel ID is `cd4b2be5-5806-4ff6-9bc5-74f6f5983a1b`.
Its ingress configuration maps `test.matusha.xyz` to `http://127.0.0.1:8767` and ends with an HTTP 404 catch-all.
No account certificate, API key, tunnel secret or token belongs in this repository.
The credentials file is owner-readable only.
The existing workbench on port 8766 and unrelated services are separate from this demo.

```sh
systemctl --user status environmentexpander-demo environmentexpander-demo-tunnel
journalctl --user -u environmentexpander-demo -n 50
journalctl --user -u environmentexpander-demo-tunnel -n 50
```

User lingering is enabled on the current host, so these services persist after the SSH session ends.
The demo service binds only loopback, restarts on failure, and has a read-only view of the repository and home directory.
The browser can run only the fixed demo checks and read allowlisted artifacts.
It cannot submit arbitrary Python, call a model, launch a container, approve datasets or change source artifacts.

After editing server code, restart `environmentexpander-demo`.
Static assets and completed data artifacts are read from disk without a build step.
The application polls generation progress and switches from the labeled initial pilot to each completed larger domain automatically.
