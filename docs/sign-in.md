# Sign-in with passkeys

A passkey is a key that your phone or computer keeps for this one site. You use it with your finger, your face or the
PIN of the device. No password exists, and nothing of your finger or face leaves the device.

**In 0.4.0 this is new:** it is tested in a browser with made-up devices, and not yet with a real phone. A site that is
updated from 0.3 stays with links until you turn passkeys on.

A new site is set up for passkeys where it can have them. Parlor Room knows two ways to sign in, and one counts at a
time: **passkeys**, or **links** as before (`parlor-room passkeys on` and `off` at the terminal of the computer of
Parlor Room).

## The first passkey

1. `parlor-room setup` prints a link such as `http://parlor.localhost:8447/#passkey=…`. On a site that runs already,
   `parlor-room passkeys on` prints it.
2. Open it in the browser, and press **Make a passkey**. The device asks twice: once to make the passkey, and once to
   try it. Passkeys are on from that moment.

The link works once, for ten minutes. If setup could not offer a passkey, it prints a link as before and says why.

## A second device

There are three ways. Use the first that works.

- **Your passkey is on the new device already**, because your devices share it (one keychain or password manager):
  open the site and press **Sign in with a passkey**.
- **Your phone has the passkey and the computer does not:** press **Sign in with a passkey** on the computer. The
  browser may offer to use a phone. The browser decides this; not every device offers it.
- **The new device shares nothing:** on a signed-in device open **Settings**, **Devices**, **Add a device**, and touch.
  On a wide page the link opens in a window. Copy it and open it on the new device, then press **Make a passkey**.
  It works once, for ten minutes.

## A new person

Version 0.4 has one person, the owner, on as many as four signed-in browsers. It cannot add a person: more people come
in a later version. What this page says about another person is for a site that has more than one.

## When Parlor Room asks for a touch

It asks for your passkey again, for this one act, when something is given or a way in changes:

- **Allow** for an agent that wants to join (one touch for **Allow all**), and a switch that you turn on.
- In **People**: a change of role, a mailbox given, access turned on, a sign-in link.
- **Add a device**, removing a passkey, reporting one as lost and removing what it allowed.
- Signing out the device of another person.

It never asks for: reading, a message, **Stop**, an answer to a prompt, rooms, a switch that you turn off, a mailbox
taken away, access turned off, or signing out your own device.

## How long a sign-in lasts

A sign-in lasts 30 days, and each person can be signed in in four browsers at a time. A private window counts as one,
also after it is closed. When you sign in with your passkey in a fifth, or make a new passkey there with a link, you are
signed in, and your sign-in with the oldest day of last use ends. If two were last used on the same day, the one that
was made first ends. The passkeys stay, and so do the sign-ins of other people.

## A lost phone

**Another of your devices is signed in.** Do this at once:

```text
Settings  >  Devices  >  Your passkeys
On the lost passkey:  [This device is lost]  ->  [Report as lost]  ->  your touch
The passkey and all its sign-ins end now.

The page lists what that passkey allowed in its last 30 days, each with a tick.
Untick what you want to keep, then:  [Remove what is ticked]  ->  your touch
```

The list cannot remove the only passkey of a person: to stop it, turn that person's access off in **People**.

The list keeps 100 acts of each person. At the limit only an act with nothing left to take back falls out; when there
is none, a new gift is refused until you take back a right that you gave, remove a passkey that you no longer use, or
older entries run out after 30 days. Taking a right away always happens, even when it cannot be written down. Of the
reports of each person the last 16 stay.

**No other device is signed in.** Go to the terminal of the computer of Parlor Room. `parlor-room key` is for owners
(with `--account ID` when there is more than one).

```text
$ parlor-room key
This removes Robin's 1 passkey and signs Robin out everywhere. Go on? [y/N] y
```

```text
http://parlor.localhost:8447/#passkey=…
```

```text
Open the link on the new device:   [Make a passkey]
```

**Someone else lost their device.** An owner makes a new sign-in link in **People**. With it the person makes a new
passkey, and then reports the old one as lost under **Devices**. Or the owner turns the person's access off, which ends
their sign-ins at once; the old passkey works again when access is turned on again.

## Every other case

| Case | The way |
|---|---|
| A new phone, planned | Add the new device first, then remove the old passkey |
| A device is lost and another is signed in | **This device is lost**, as above |
| The passkey is shared between devices | It is one passkey on many devices. Removing it ends every copy; one copy cannot be ended alone |
| A device is lost and no other is signed in | An owner: `parlor-room key`. Another person: an owner makes a new link |
| Your last passkey | The page does not remove it. `parlor-room key` replaces it |
| The site's name changes | Every passkey belongs to the old name and ends. After the change, run `parlor-room key` for each owner; an owner makes a new link for everybody else |
| Nobody can reach the terminal | There is no way in when nobody can reach the terminal of the computer of Parlor Room |

## Coming from 0.3

The update keeps each browser signed in. The new version converts the access file of 0.3.1 when it reads it: each
sign-in that has not expired becomes a device of the one owner, and the cookie of that browser goes on working. The
open link of 0.3 lived ten minutes and does not carry over.

1. For passkeys, first give the site a name, if it has none: see
   [A site without a name or a certificate](#a-site-without-a-name-or-a-certificate).
2. Start the server of the new version. Each browser that was signed in stays signed in. A browser that was signed
   out needs a link: run `parlor-room enroll-device` at the computer of Parlor Room and open the link it prints
   there. The link works once, for ten minutes. `parlor-room key` prints a link too, but it ends every sign-in, so
   use it when no browser is signed in.
3. The site signs in with links until you turn passkeys on. To do that, run `parlor-room passkeys on` at the terminal
   while the server runs. It first checks that passkeys can work here, and changes nothing when they cannot.
4. Open the link it prints and make your passkey. This ends your sign-ins in other browsers: sign in there with the
   passkey, or use **Add a device**.

`parlor-room passkeys off` goes back to links. It asks first. Then whoever holds a signed-in browser does every act of
its role with no touch. The passkeys are kept, and they sign in again once passkeys are on again.

To turn them on again, run `parlor-room passkeys on`, open the link and make a new passkey. The same device can make it,
also when it has a passkey for this site already. The device may then replace its old passkey with the new one. The old
one stays in the list under **Settings**, **Devices** until you remove it there.

## A site without a name or a certificate

A browser gives a passkey only for a name on a secure page. These can have one:

- `http://parlor.localhost:8447`, on the computer of Parlor Room or through `ssh -L`. This is what a new site uses. If
  the browser does not find the name, setup says which line to add to the hosts file.
- A real name with HTTPS and a certificate that the browser trusts, named as `sign_in.name` in the configuration.

An update does not change the configuration, so a site from 0.3 has no name for passkeys yet. For a site on this
computer without a certificate, add two things to the configuration (`~/.config/parlor-room/site.json`, unless you
chose another file): the block `sign_in`, and the host with the port of your site. Keep the hosts that are there. With
port 8447:

```json
"hosts": ["127.0.0.1:8447", "parlor.localhost:8447"],
"sign_in": {"name": "parlor.localhost"},
```

The name must be in `hosts` exactly once, and `binds` and `clients` may hold only loopback addresses; else the site does
not start. Run `parlor-room check`: it prints `Address: http://parlor.localhost:8447`. Then restart the server. From now
on `parlor-room key` prints links with this name. A browser that is signed in at `127.0.0.1` is not signed in at the
new name.

A bare IP address, a certificate that the browser does not trust, or plain HTTP under another name cannot. Such a site
stays with links. It also needs OpenSSL 1.1.1 or newer at `/usr/bin/openssl`. `parlor-room doctor` says what is missing.
