# Optional local workbench service

The CLI and Python interfaces need no server.
For a persistent local recipe editor, adapt `environmentexpander.service` to the checkout and Python environment on your machine.
The template binds loopback on port 8765.

```sh
mkdir -p ~/.config/systemd/user
cp deploy/environmentexpander.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now environmentexpander
```

The editor is available at `http://127.0.0.1:8765`.
Gateway settings can come from the repository-local `.env`; protect its permissions and keep it out of Git.
The application has no user login and should not be exposed publicly with operator credentials.
Host and origin checks are enabled, but they are not authentication.
Use SSH port forwarding when accessing the editor from another machine.
Presentation-site and tunnel configuration are intentionally local and are not part of this source distribution.
