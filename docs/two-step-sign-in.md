# Two-step sign-in

With two-step sign-in on, a stolen password is not enough: RecallSpring also asks for something only you have. That is
a **passkey**, a code from an **authenticator app**, or one of ten **recovery codes** (2026-12-18).

- On RecallSpring Cloud and any other server with `RS_DEPLOYMENT=cloud`, **the operator needs it**. Until it is on,
  Settings › Server and the backup settings stay closed for them. Studying and their own settings work as usual.
- Learners, and everyone on their own server, choose it themselves. For the operator of any server that others can
  reach it is a good idea.

A passkey alone still signs you in with one tap. It already checks both the device and you, so it counts as two steps.

## Turn it on

1. Open **Settings › Account & system › Sign-in › Two-step sign-in** and choose **Turn on**.
2. Choose a passkey you already have, or **Set up an app** and scan the code (or type the key) in an authenticator app
   or password manager.
3. Save the ten recovery codes: in a password manager, or printed. Keep them where you can reach them without this
   device. They are shown only once.
4. **Turn on two-step sign-in.** Every other browser is signed out. RecallSpring then lists the passkeys and
   assistants' tokens that also open your account, so you can remove what you do not know.

Assistants that are connected keep working. They have their own access and are never asked for a code.

It is best to have two ways besides the recovery codes, for example a passkey on the laptop and one on the phone.

## What asks for the second step

- Signing in with your password.
- A link for a new password, from a message or from the operator. Whoever reads your mailbox cannot open your account.
- *Confirm it is you* with your password: before changing the password, passkeys, the address or two-step sign-in
  itself, and before deleting the account.

Each code works once. After five wrong codes the sign-in starts again with the password, and you get a message,
because whoever types codes there already knows your password. After ten wrong app codes in 15 minutes they have to
wait; after 50 in a row app codes stop until you use a passkey or a recovery code.

## When you lose something

| Lost | What to do |
| --- | --- |
| The phone with the app | Sign in with a passkey or a recovery code, then **Replace the app** |
| A device with a passkey | Sign in another way and remove that passkey under Passkeys |
| The recovery codes | **Make new codes**; the old ones stop working |
| Everything, as a learner | Write to the operator (below) |
| Everything, as the operator | `recallspring remove-second-step` on the server (below) |

### A learner who lost everything

**Settings › Server › Accounts › Lost second step…** First make sure that it is them: call back, or write to a contact
you had before the request. Then confirm it is you. **It happens after 72 hours**, and nothing in the app makes it
faster, because this is what someone who only pretends to be the learner would ask for.

The learner gets a message and a notice on Today at once. Anyone who is signed in to the account, or reads its
mailbox, stops it with one click. Your phone gets an alert when it starts and when it is stopped. You can take it back
with **Keep second step**, for example when they found a recovery code. Suspending the account ends it too.

After 72 hours two-step sign-in is off and everyone is signed out. The learner signs in with the password alone (or
replaces it: a link by email, or one from you) and sees what else opens the account.

### The operator who lost everything

On the server:

```sh
recallspring remove-second-step --username <name>
```

With the Docker install: `recallspring admin remove-second-step --username <name>`. It turns two-step sign-in off at
once, signs out every browser and tells the account's address. The password does not change;
`recallspring reset-password` sets a new one and leaves two-step sign-in on. The command refuses learners: they have
the 72 hours above. Whoever can run commands on the server already controls its data, so keep that access safe.

## Save the server's key

Codes from authenticator apps are checked with a secret that RecallSpring encrypts with the server's own key,
`secrets/server.agekey` in the data folder (or `RS_SECRETS_KEY`). The key is in **no backup**, so a stolen backup does
not give anyone codes. It also means that after a restore on another disk nobody's app works until it is set up again,
unless you kept a copy of the key. Recovery codes work without it.

Put a copy in your password manager, apart from the backups and their recovery key. From another computer it can go
straight to the clipboard without being shown (PowerShell, with the Docker install in `/opt/recallspring`):

```powershell
ssh <server> "docker exec recallspring-api-1 cat /data/secrets/server.agekey" | Set-Clipboard
```

Then check the copy you saved. Copy it from the password manager and run:

```powershell
Get-Clipboard | ssh <server> "docker exec -i recallspring-api-1 recallspring server-key --check -"
```

It says whether the copy is the key this server uses, and never prints it. `recallspring server-key` alone says where
the key is and shows its public part, which is safe to write down. Afterwards clear the clipboard and its history
(Windows key + V).

## After a restore from a backup

When the [whole server is restored](restore-from-backup.md), two-step sign-in stays on as it was in the backup:

- **Recovery codes work.** Codes used after the backup would work again, so RecallSpring asks everyone to make new
  ones.
- **The authenticator app works** if the server's key is the same (put the saved `server.agekey` back before the
  first start). Without it, app codes are refused and the app is set up again after a recovery code.
- **Passkeys have to be added again.** A whole-server restore removes them, so someone who used only a passkey needs a
  recovery code first.
- A removal that was waiting ends; start it again if it is still needed.

## Going back to a version without it

Migration 0079 adds two-step sign-in. Its downgrade **turns it off for everyone**: passwords alone open the accounts
again, the operator's too. Passwords, passkeys, addresses and sessions stay. Do it only on purpose, tell your
learners, and turn it on again after the next update:

```sh
alembic downgrade 0078
```

Restoring the backup from before the update has the same effect.
