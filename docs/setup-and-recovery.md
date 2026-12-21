# Setup and recovery

How to start Parlor Room, give a browser access, change site settings and recover a configuration that no longer
loads. The [README](../README.md) has the short version.

## Start the room

Keep your configuration and credential state outside this checkout. Use the example configuration as a starting point. Create the parent directory of `access_file` with mode `0700`. Start the preview with `./parlor-room serve /path/to/local-config.json`. The Python package also installs the `parlor-room` command.

## Browser access

From an operator terminal, run `./parlor-room key /path/to/local-config.json http://127.0.0.1:8447` to reset access. This revokes old links and cookies. Use `enroll-device` to add a phone or desktop without revoking other devices. The command prints the new link once. Keep the link out of logs. For a remote operator, set `enrollment_uid` to the dedicated account UID. The command then requires that account, including when stdout is not a terminal. System permissions control who can run as that account.

The room checks the device cookie before it waits for a session lock or the access lock. It reads the access file again whenever the file changes on disk, so a reset takes effect on the next request.

The room closes a connection whose request has not fully arrived within 10 seconds, and it accepts at most 12 connections at once from one client address, so a slow client cannot lock out the others.

## First setup and recovery

Run `./parlor-room setup /path/to/local-config.json` from the operator terminal to create a site with no sessions. It writes a loopback configuration on port 8447 and creates the `access_file` folder with mode `0700`. Use `--name`, `--time-zone`, `--text-size`, `--density` and `--theme` for the site fields, and `--port` or `--access-file` for a new file. A browser with no sessions shows the site name and **Add an agent**.

Run `setup` again on an existing file to change site fields only. Sessions, labels, grants and listeners stay as they are. A file that `serve` would refuse is never replaced: setup stops and names the check.

Every save passes the same validation as `serve`. A refused change writes nothing. A save writes a private temporary file and renames it over the configuration. Before that rename, the file it replaces is kept as `<name>.last-good`, but only if that file is still valid.

Run `./parlor-room check /path/to/local-config.json` to validate a file. The check reports the site, the access folder and the status of each session. If the file is refused, `check --restore` puts the last good copy back and keeps the refused file as `<name>.failed`.

## Install gate

Deploy to enabled private LAN and WireGuard addresses only after the approved service account, filtered provider grants, and exact client ranges exist. Configure separate explicit addresses with `binds` in one process. Use a dedicated internal hostname for Parlor Room, distinct from other services on the box. Browser cookies span ports on one hostname. Use an internal HTTPS certificate for real conversations. The `allow_private_http_trial` flag permits an approved private trial with synthetic data. Provider processes, health checks, and sign-ins stay under their existing owners.

The repository contains no live unit, provider addresses, credentials, or transcript data. Before deployment, prove the owner-side boundaries, all required live actions, and the idle memory target on the installed runtime.

Keep local service wrappers and relay integration outside this directory. The key-reset command uses the local configuration.
