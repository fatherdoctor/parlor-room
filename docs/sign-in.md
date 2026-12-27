# Sign-in with passkeys

A passkey is a key that your phone or computer keeps for this one site. You use it with your finger, your face or the
PIN of the device. No password exists, and nothing of your finger or face leaves the device.

A new site is set up for passkeys where it can have them. Parlor Room knows two ways to sign in, and one counts at a
time: **passkeys**, or **links** as before (`parlor-room passkeys on` and `off` at the terminal of the computer of
Parlor Room).

## The first passkey

1. `parlor-room setup` writes the site and prints its address, such as `http://parlor.localhost:8447`, and the line
   for the hosts file when a browser needs it. It prints no link. Start the server (`parlor-room serve`), and run
   `parlor-room passkeys on` at its terminal. On a new site it says that there is no owner yet: run `parlor-room key`
   first, and it makes the owner. Then `parlor-room passkeys on` prints a link such as
   `http://parlor.localhost:8447/#passkey=…`.
2. Open the link in the browser, and press **Make a passkey**. The device asks twice: once to make the passkey, and once
   to try it. Passkeys are on from that moment.

The link works once, for ten minutes. `parlor-room passkeys on` first proves that passkeys can work here, and when they
cannot it says why and changes nothing: the site stays with links, and **Settings** and `parlor-room doctor` say what
is missing.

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

This version keeps one person on a site: the owner that `parlor-room key` made. The page has no way to add another
person yet. **Settings**, **People** shows the account of the site — its role, its mailboxes and its access. In its
row, when passkeys are on, **Make a sign-in link** makes a link that works once, for ten minutes, and makes a passkey
for that account. When passkeys are off, the row shows **New link** with the `parlor-room enroll-device` command for
an ordinary sign-in link.

## When Parlor Room asks for a touch

It asks for your passkey again, for this one act, when something is given or a way in changes:

- **Allow** for an agent that wants to join (one touch for **Allow all**), and a switch that you turn on.
- In **People**: a new person, a change of role, a mailbox given, access turned on, a sign-in link.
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
This removes Rivet's 1 passkey and signs Rivet out everywhere. Go on? [y/N] y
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

The update changes no sign-in: links work as before until you turn passkeys on.

1. Start the server, and run `parlor-room passkeys on` at its terminal. It first checks that passkeys can work here, and
   changes nothing when they cannot.
2. Open the link it prints and make your passkey.
3. Every other browser signs in again once: that one write ends every sign-in that has no passkey, of every person.
   Each of them makes a passkey with a link: **Add a device** on a signed-in device, **Make a sign-in link** in
   **People**, or `parlor-room enroll-device` at the terminal of the computer of Parlor Room.

`parlor-room passkeys off` goes back to links. It asks first. Then whoever holds a signed-in browser does every act of
its role with no touch. The passkeys are kept, and so are the sign-ins that they made.

To turn them on again, run `parlor-room passkeys on`, open the link and make a new passkey. The same device can make it,
also when it has a passkey for this site already. The device may then replace its old passkey with the new one. The old
one stays in the list under **Settings**, **Devices** until you remove it there. That write ends every sign-in that has
no passkey, across all accounts. A user whose sign-in ends can use an existing passkey or ask an owner for a link.
Passkey-backed sign-ins on other accounts stay active. For the account making the new passkey, the new sign-in replaces
that account's existing sign-in in the same browser and counts toward the usual four-browser limit.

## Sharing with another site

Sharing is not on the page yet, so a user sees no change today. The rule for it stands: only a user who signed in with a
passkey can share, and only while passkeys are on.

| What a user has | What it means for sharing |
|---|---|
| A sign-in from a link, from before passkeys were on | That sign-in ends in the write that turns passkeys on. Sign in with a passkey, then share |
| A site that signs in with links, or where the first passkey is not finished | Nobody can share. An owner runs `parlor-room passkeys on` and finishes the first passkey |
| A passkey that was removed or reported as lost | Its sign-ins have ended. Sign in with another passkey, or ask an owner for a new link |
| Passkeys turned off with `parlor-room passkeys off` | Sharing stops for everybody until passkeys are on again. Signing in with links works |
| An owner who ran `parlor-room key` | That owner makes the new passkey with the printed link. When no other owner has a passkey, sharing stops for the whole site until then |

The way back at the terminal needs no sharing and stays as it is: `parlor-room key` and `parlor-room passkeys off`.

## A site without a name or a certificate

A browser gives a passkey only for a name on a secure page. These can have one:

- `http://parlor.localhost:8447`, on the computer of Parlor Room or through `ssh -L`. This is what a new site uses. If
  the browser does not find the name, setup says which line to add to the hosts file.
- A real name with HTTPS and a certificate that the browser trusts, named as `sign_in.name` in the configuration.

A bare IP address, a certificate that the browser does not trust, or plain HTTP under another name cannot. Such a site
stays with links. A site that can have passkeys also needs OpenSSL 1.1.1 or newer at the program that `sign_in.openssl`
names in the configuration, `/usr/bin/openssl` by default. `parlor-room doctor` says what is missing.
