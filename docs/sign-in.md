# Sign-in with passkeys

A passkey is a key that your phone or computer keeps for this one site. You use it with your finger, your face or the
PIN of the device. No password exists, and nothing of your finger or face leaves the device.

**In 0.4.0 this is new:** it is tested in a browser with made-up devices, and not yet with a real phone. A site that is
updated from 0.3 stays with links until you turn passkeys on.

A new site is set up for passkeys where it can have them. Parlor Room knows two ways to sign in, and one counts at a
time: **passkeys**, or **links** as before (`parlor-room passkeys on` and `off` at the terminal of the computer of
Parlor Room).

## The first passkey

1. Run `parlor-room setup` in your own terminal. Agree to start the server when asked. Use
   `parlor-room setup --yes` to take the defaults without the questions. On a new site, setup offers a one-time
   link. If you are connected over SSH, run the printed forwarding command on the computer with the browser.
   Do this before pressing Enter if setup waits. If the passkey checks fail on a new site, setup explains why
   and prints an ordinary sign-in link. If setup cannot issue a link, follow its terminal instructions.
2. Open the link in the browser. An ordinary link signs you in directly. For a passkey link, press **Make a passkey**.
   First make the passkey, then use it to sign in. Only then are passkeys on. Right after that, Parlor Room asks
   what you call this device, with suggestions you can press; save a name or close the prompt to keep the name the
   server chose.

Keep the link private. It works once for up to ten minutes. A new link for the same account replaces the old one.
Five failed passkey attempts end the link. Canceling a prompt does not count.

With an explicit configuration path, `parlor-room setup CONFIG` only saves the configuration. Start
`parlor-room serve CONFIG`. In another terminal, if the site has no owner yet, run `parlor-room key CONFIG` once
to create one. Then run `parlor-room passkeys on CONFIG` and open its link. On an existing site that uses the
default configuration path, run `parlor-room passkeys on` while the server is running. If more than one owner
is enabled, add `--account ID`. Use the same configuration path with the other terminal commands on this page.

If the checks fail, the site stays in link mode. **Settings** > **Devices** and `parlor-room doctor` check the
site name and OpenSSL. Read the command's error for problems with the owner, access file or running server.

## A second device

There are four ways. Use the first that works.

**By number**, with a device that is signed in already, an owner, and both screens in sight:

1. On the new computer open the site and press **Connect from another device**. It shows a number and waits three
   minutes.
2. On the phone of an owner, the card **New device wants to connect** appears above the chat lists and in
   **Settings** > **Devices**. When a chat is open on the phone, a button with the same words appears above the chat:
   press it, and the chat lists open with the card. Tap the number on the screen in front of you. If it is not you,
   tap **Not me**.
3. Your touch. The server makes a one-time link for the account that the card names.
4. On the computer press **Make a passkey**, prove once with your finger, your face or your PIN, and name the device.

The card holds one rule, and the page says it this way: "Tap the number on the screen in front of you. If you did not
just press Connect, tap Not me."

Only an owner sees the card, and only while the site uses passkeys; an operator, a viewer and an owner in link mode
see none and are asked nothing. The one-time link stays where it was: **Settings** > **Devices**, under
**Or make a one-time link instead**. A number that is not the one on the screen ends the request, and the computer
starts again. An approval makes a one-time link, and a new link for the same account replaces the old one, so a
computer whose passkey was not yet made presses **Connect from another device** again. When more than one enabled
account has room for a passkey, the card lets an owner choose which one gets it.

The other three ways:

- **Your passkey is on the new device already**, because your devices share it (one keychain or password manager):
  open the site and press **Sign in with a passkey**.
- **Your phone has the passkey and the computer does not:** press **Sign in with a passkey** on the computer. The
  browser may offer to use a phone. The browser decides this; not every device offers it.
- **The new device shares nothing:** on a signed-in device open **Settings**, **Devices**, open **Or make a one-time
  link instead**, press **Add a device**, and touch. On a wide page the link opens in a window. Scan the code if shown,
  or copy the link and open it on the new device. Press **Make a passkey**, then name the device.

## A new person

A new site starts with one owner. The page cannot add a person in this version. It can manage existing accounts
(up to 16 per site). In **Settings** > **People**, an owner can see each person's role, mailboxes and access.

For an enabled account, press **Make a sign-in link** when passkeys are on. Give the link privately to that person
to make a passkey. For links from **People** or **Add a device**, finish within ten minutes, keep the browser that
made the link signed in, and keep the passkey that approved the link.

**People** holds no command for a link. With passkeys on, the row of an enabled person has **Make a sign-in link**. With
passkeys off, the terminal is the only way, so the row gives the account ID and says to make the link on the host
computer, where you run

    parlor-room enroll-device CONFIG ORIGIN --account ID

Put the path of your configuration in place of `CONFIG` and the address of the site in place of `ORIGIN`. The command
prints one link that works once: with passkeys on it makes a passkey, and with passkeys off it signs the person in
with an ordinary link. `--account ID` names the person who signs in; include it when more than one account is enabled.

## When Parlor Room asks for a touch

When passkeys are on, Parlor Room asks for your passkey again for each of these actions.

- **Allow** for an agent that wants to join (one touch for **Allow all**), and a switch that you turn on.
- In **People**, changing a role, giving a mailbox, turning access on or making a sign-in link.
- **Add a device**, removing a passkey, reporting one as lost and removing what it allowed.
- Approving a computer by number, on its card **New device wants to connect**.
- Signing out the device of another person.

It never asks for: reading, a message, **Stop**, an answer to a prompt, rooms, a switch that you turn off, a mailbox
taken away, access turned off, signing out your own device, or **Not me** on a card of the number way.

## How long a sign-in lasts

A sign-in lasts 30 days, and each person can be signed in in four browsers at a time. A private window counts as one,
also after it is closed. When you sign in with your passkey in a fifth, or make a new passkey there with a link, you are
signed in, and your sign-in with the oldest day of last use ends. If two were last used on the same day, the one that
was made first ends. The passkeys stay, and so do the sign-ins of other people.

An ordinary link cannot sign you in at the four-session limit. Sign out a device in **Settings** > **Devices** first.
Each account can have eight passkeys. At that limit, remove an unused passkey before making another.

A new passkey is named after the device that made it: Windows PC, Mac, Linux computer, Android phone, Android tablet,
iPhone or iPad. A name that you give it yourself (right after **Make a passkey**, or later with **Rename** in
**Settings** > **Devices**) replaces that. A new sign-in keeps the same kind of name for the device that signed in.
Parlor Room takes the name from what the browser says and keeps only that word, with no model and no version; an iPad
that asks for desktop pages says that it is a Mac. A browser that it does not know gets no name, and a passkey from it
is called "Passkey". Passkeys and sign-ins from before this version stay as they were.

In **Settings** > **Devices**, each device is shown as one box. The device you are using comes first and is labeled
**You are here** (with **Sign out** only). **Sign out** ends the browser sign-in and keeps the passkey so you can sign
in again with your passkey. **Remove** signs the device out and removes its passkey so it stops working; to use that
device again, add it as a new device. If a passkey also signed in another kind of device, that sign-in appears as its
own box ("Signs in with the passkey of …") with **Sign out** only, and **Remove** on the passkey names every other box
it signs out too.

## A lost phone

**If the site uses links**, open **Settings** > **Devices** on another signed-in device and press **Sign out**
for the lost device. If you cannot sign in, ask an owner to sign out the lost device and issue a fresh link.
At the host terminal, `parlor-room key` in link mode ends all sign-ins and replaces all outstanding links on
the site. Only an enabled owner can be selected for the replacement link.

**If the site uses passkeys**, sign in with a different passkey from the lost one. **Remove** is hidden for the
device in use (**You are here**) and for your only passkey. If the lost phone shares the passkey in use here,
use **Add a device** to make a separate passkey on a safe device, then remove the shared one from there.
If you cannot do this, use the recovery steps below.

```text
Settings  >  Devices
On the lost device:  [Remove]  ->  [I lost it: remove, and show what it did]  ->  your touch
The passkey and all its sign-ins end now.

Review the last 30 days, including actions by passkeys made through the lost one.
Check the ticks carefully. The passkey in use here and sole passkeys start unticked.
Untick what you want to keep, then:  [Remove what is ticked]  ->  your touch
```

The list cannot remove a person's only passkey. An owner can turn off another person's access in **People**.

The list keeps 100 acts of each person. At the limit only an act with nothing left to take back falls out; when there
is none, a new gift, such as a new link, is refused until you take back a right that you gave, remove a passkey that
you no longer use, or older entries run out, which can take up to about 60 days. Taking a right away always happens,
even when it cannot be written down. The site keeps up to 16 reports per person for up to 30 days each.

**No other passkey is available.** An owner can run `parlor-room key` at the host terminal, adding
`--account ID` if multiple owners are enabled. Confirm to remove that owner's passkeys and sign them out
everywhere. Open the printed link and press **Make a passkey**. If the command reports a missing sign-in name
or a problem with OpenSSL, restore the required configuration or program first. To recover with ordinary
links instead, confirm `parlor-room passkeys off`, then run `parlor-room key`. If every enabled owner is at
the passkey limit and you need link sign-in now, confirm `parlor-room passkeys off --emergency` before running
`parlor-room key`.

**Someone else lost their device.** An owner makes a new sign-in link in **People**. With it the person makes a new
passkey, and then reports the old one as lost under **Devices**. Or the owner turns the person's access off, which ends
their sign-ins at once; the old passkey works again when access is turned on again.

## Every other case

| Case | The way |
|---|---|
| A new phone, planned | Add the new device first, then remove the old passkey |
| A device is lost and another is signed in | Follow the steps above for the way you signed in |
| The passkey is shared between devices | It is one passkey on many devices. Removing it ends every copy; one copy cannot be ended alone |
| A device is lost and no other is signed in | An owner: `parlor-room key`. Another person: an owner makes a new link |
| Your last passkey | The page does not remove it. An owner can use `parlor-room key` to replace their own. For another account, an owner can make a link in **People**, or use `parlor-room enroll-device --account ID` at the terminal to add a passkey; then remove the old one |
| The site's name changes | Changing the display name has no effect. If `sign_in.name` changes, the old passkeys cannot sign in under the new name. Before changing it, make room for a replacement on any non-owner account with eight passkeys. Configure the matching entry in `hosts`, then run `parlor-room key` for each owner and make new links for other accounts |
| Nobody can reach the terminal | Use a working passkey or ask a signed-in owner for a link. If nobody can sign in or make a link, recovery needs the terminal |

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
its role with no touch. The passkeys are kept, and so are the sign-ins that they made.

Turning them on again requires a new passkey, and an account holds at most eight. The normal switch to links
requires at least one enabled owner with a free slot. Remove an unused passkey under **Settings**, **Devices**
while passkeys are on. If another enabled owner already has room, use `parlor-room passkeys on --account ID`
with that owner's ID when you switch back. The command checks that owner's capacity before issuing the link.

If the site is already in link mode and every enabled owner is full, run
`parlor-room passkeys on --reset-passkeys` at the host terminal. Add `--account ID` if multiple owners are
enabled. Confirm to remove all passkeys for that owner and end the sign-ins those passkeys made. Other accounts
keep their passkeys. Declining leaves access intact. Open the printed link, make a new passkey, and use it to
sign in. Link sign-in stays available until that proof switches the site back to passkeys.

To turn them on again, run `parlor-room passkeys on`, open the link and make a new passkey. The same device can make it,
also when it has a passkey for this site already. The device may then replace its old passkey with the new one. The old
one stays in the list under **Settings**, **Devices** until you remove it there. Turning passkeys back on ends every sign-in
without a passkey across all accounts. A user whose sign-in ends can use an existing passkey or ask an owner for a link.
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

- `http://parlor.localhost:8447` is the default for a new site. Setup takes the first free port from 8447 through
  8457. To choose the port of a new site, run `parlor-room setup --yes --port 8450` with your number. Use the
  address setup prints, on the computer of Parlor Room or through `ssh -L` with the same port on both ends. If the
  browser cannot find the name, setup says which line to add to the hosts file. A configured name of `localhost`
  or a name ending in `.localhost` requires loopback addresses in `binds` and `clients`.
- A real name with HTTPS and a certificate that the browser trusts. Set `sign_in.name` to the lowercase domain
  name and include it as the host of an entry in `hosts`. Use that address to sign in.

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

A bare IP address or plain HTTP under a name outside `localhost` cannot use passkeys. The server checks that it
can reach the page before turning passkeys on. Each browser must also trust the HTTPS certificate. The server
needs OpenSSL 1.1.1 or newer at the program that `sign_in.openssl` names in the configuration,
`/usr/bin/openssl` by default. `parlor-room doctor` checks the site's readiness.
