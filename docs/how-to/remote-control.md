# Approve from your phone

Remote control lets a phone on the same network sign in to a running
`clauz3 ui` by scanning a QR code, then review and decide approval requests.
It is off by default.

```bash
clauz3 ui --remote          # start it with the workspace
clauz3 ui --remote --no-qr  # ... without drawing the QR code in this terminal
```

Or start it later: in the workspace sidebar choose **Remote control**, then
**Start remote control**, and scan the code with the phone's camera.

![The Remote control sheet](../assets/remote-control/sheet.png)

## What it does

- **Start** binds a second listener on this computer's current private LAN
  address (for example `192.168.1.23`) at the same port as the workspace. It
  refuses anything but a private (RFC 1918 or IPv6 unique-local) address:
  public, shared (CGNAT), loopback, link-local, multicast and wildcard
  addresses are all refused. The
  workspace's own `127.0.0.1` listener never stops.
- Each start mints a fresh **remote credential** (256 random bits), separate
  from the local approver key. **Stop** revokes it, signs out every phone and
  closes only the LAN listener; this computer stays signed in. Starting again
  makes a new code, so an old screenshot or link no longer works. If the
  computer changes networks, stop and start again to pick up the new address.
- The share URL carries the credential in its fragment,
  `http://192.168.1.23:8765/#key=…`. Browsers never send a fragment to the
  server, so it never appears in a request or a log. The sign-in page removes
  it from the address bar at once, then trades it for an HttpOnly,
  `SameSite=Strict` session cookie with one `POST`.

On the phone the workspace works as it does on the computer, at phone width:

![An approval card on a phone](../assets/remote-control/phone-approval.png)

## Who may decide

**A phone that has scanned the code can do what you can at the computer**:
approve and reject actions, prompt the agent, browse the workspace's files,
and switch workspaces and libraries, until you stop remote control. The sheet says so.
Treat the code and the link like a password.

What a phone cannot do:

- Start, stop or rotate remote control: only a page on this computer
  (loopback) can.
- Use the local approver key, as a header or a `/ui/login?key=` link: on the
  LAN listener only a remote session counts.
- Submit programs as the runner does.
- Reach anything but the sign-in page and its assets without a remote session.

Failed sign-ins are logged with the phone's address (never what it sent),
counted in the sheet, and limited: after 5 failures in a minute an address is
refused for the rest of that minute.

The LAN listener refuses any connection from an address this computer owns,
on any interface, so a program here that reads the terminal QR code or the
copied link cannot sign in with it. A container, VM or network namespace with
addresses of its own looks like another device, so don't run untrusted agents
in one while remote control is on. Each phone session also works only from the address that redeemed it.

## The credential and your terminal

clauz3 never prints the remote credential as text. With `--remote` it draws the
QR code on the terminal only when that is an interactive terminal wide enough
to scan it; redirected output, `TERM=dumb` and narrow terminals get a pointer
to the sheet instead. `--no-qr` turns the terminal copy off. A QR code is the
credential in another form: anything that can read the terminal, such as
scrollback, a screen share or another agent with `orca terminal read`, can
decode it. Use `--no-qr` and the sheet when other agents share the terminal.

## Plain HTTP on your network

The LAN listener serves plain HTTP. **Anyone who can watch traffic on the same
Wi-Fi could capture the session cookie, or the link as it is exchanged, and
approve actions as you.** For an approver this matters more than for a
read-only dashboard. Use remote control only on a network you trust (your home
network, not a café or conference Wi-Fi), and stop it when you are done.

### Encrypted access with Tailscale

For an untrusted network, use [Tailscale](https://tailscale.com/kb/1312/serve)
instead of remote control:

```bash
clauz3 ui --port 8765 --allowed-host mymac.tail1234.ts.net
tailscale serve --bg 8765
```

Then open `https://mymac.tail1234.ts.net` on a phone on your tailnet and sign
in with the local link from `clauz3 login-url --print` (run it on the
computer). This route bypasses remote control: the Remote control sheet treats
such a browser as remote (the proxy reports the tailnet address), so start
and stop remote control from the computer itself. `tailscale serve` terminates TLS with a real certificate and
forwards to the loopback listener, so traffic is encrypted end to end inside
your tailnet and only your devices can reach it.

clauz3 documents this route rather than shipping its own TLS. A self-signed
certificate would show a warning that people learn to click through, the
fingerprint is impractical to compare on a phone, and iOS Safari refuses
WebSocket connections to a certificate it does not trust even after you accept
the warning, which would break the live conversation. Tailscale needs no
certificate handling in clauz3 and keeps the default simple.

## Loopback still needs the approver key

Unlike tatr, clauz3 does not let `127.0.0.1` in without a key. Other programs
running as you, such as agents with a shell, can reach loopback, and the
approver key is what stops them approving their own programs.
