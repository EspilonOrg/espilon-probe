# Security policy

## Supported versions

`probe` is pre-1.0; security fixes land on the latest released version and `main`.

## Reporting a vulnerability

Please report suspected vulnerabilities privately. Do not open a public issue for a security
problem.

- Use GitHub's private vulnerability reporting on this repository
  (**Security -> Report a vulnerability**), or
- Open a minimal private channel with the maintainers as described on the repository's
  Security tab.

Please include:

- a description of the issue and its impact,
- the exact steps or a minimal proof of concept to reproduce it,
- the affected version(s) and environment.

We aim to acknowledge a report within a few business days and to coordinate a fix and
disclosure timeline with you. Please give us reasonable time to release a fix before any
public disclosure.

## Scope

`probe` is a client that parses backend and capture input, some of which may be
attacker-influenced (a remote target server, a crafted pcap). Parsing or capability-gating
issues that let malformed input crash with a traceback, bypass a verb gate, or otherwise
cause unsafe behavior are in scope. Use of the tool against systems you do not own or are not
authorized to test is out of scope and not condoned.

## Local limitations

Known limits of 1.0 on a machine shared with accounts you do not trust. Each one fails closed
(probe refuses, it never serves the wrong user) and is not treated as a vulnerability:

- **The device-lock directory can be squatted.** Every serial bridge locks its device in
  `/tmp/espilon-probe-<uid>-locks`, one fixed path per account. Another local account can create
  that directory before your first bridge does; probe then refuses to start any serial bridge of
  yours, naming the owner and the `sudo rm -rf` an administrator runs to clear it. The other
  account gains nothing else: it cannot use your device, read your locks or take your session.
  The path is in `/tmp` on purpose. The lock must be the same for every session of one account,
  and the per-user runtime directory is not: a desktop session, a cron job, an ssh login and `su`
  to the same user see different `XDG_RUNTIME_DIR` values, or none, so two bridges started from two
  of them would each lock in their own directory and both open the line. The systemd unit
  (`contrib/systemd/probe-bridge@.service`) is not exposed to this: its instances lock in a
  directory of their own, `/run/probe-bridge` bound on their `/tmp`, which systemd creates as root
  and no other account can create or enter, so no local account can keep the service from
  starting that way.
- **Bridges without a token serve every local account.** The bridge `probe` starts serves only
  you (a session token in a file only you can read). A `probe-bridge` you run by hand, the systemd
  unit and the local end of an `ssh -L` tunnel carry no token: any local account that reaches the
  port drives the device. Run them where you trust every account.
- **The wire has no authentication and no encryption.** Keep bridges on loopback and reach them
  through an SSH or WireGuard tunnel; `--allow-remote` is for a network you control end to end.
