# Email (optional)

RecallSpring works without email. With a mail server it can:

- send an invitation straight to the person, so only they ever see the link;
- confirm each account's email address with a six-digit code;
- tell a learner when their password, a passkey or their address changes, when you make a sign-in link for them
  (they can cancel it from the message), and when you suspend or resume their account (with your
  reason), plan to delete it, take that back or delete it;
- send a link to someone who forgot their password;
- send the code of [open sign-up](open-sign-up.md), if you open it.

It sends nothing else: no news, no study reminders, no course names or anything a learner wrote. Messages are plain
text, without pictures or tracking.

## What you need

- A mail server that accepts messages over SMTP: your provider's, or a service for sending messages from an app.
- `RS_REMOTE_URL`: the address your learners open. Links in the messages lead there.
- An address to send from, on a domain the mail server may send for. Add the DNS records your provider gives you (SPF
  and DKIM, and preferably DMARC); without them messages land in spam or are refused. A subdomain used only for this,
  such as `mail.example.org`, keeps your other email apart.

## Set it up

Add these lines to `.env` in the install folder, then run `recallspring start`:

```
RS_SMTP_HOST=smtp.example.org
RS_SMTP_PORT=587
RS_SMTP_USERNAME=your-user-name
RS_SMTP_PASSWORD=your-password
RS_MAIL_FROM=account@mail.example.org
```

| Setting | Meaning | Default |
|---|---|---|
| `RS_SMTP_HOST`, `RS_SMTP_PORT` | The mail server | none, 587 |
| `RS_SMTP_SECURITY` | `starttls` (usually port 587), `tls` (usually port 465) or `none` (only a mail server on the same computer; refused when there is a password) | `starttls` |
| `RS_SMTP_USERNAME`, `RS_SMTP_PASSWORD` | How RecallSpring signs in to it | none |
| `RS_MAIL_FROM` | The address messages come from, without a name | none |
| `RS_MAIL_DAILY_LIMIT` | The most messages in 24 hours, so a fault or misuse cannot empty your quota | 300 |

Replies go to `RS_OPERATOR_CONTACT` when it is an email address.

Then add your own address in **Settings › Account & system › Sign-in › Email** and press **Send me a test** in **Settings › Server ›
Email**. If it fails, the page says what to check.

The connection is always encrypted and the server's certificate is checked. If the mail server offers no encryption,
nothing is sent.

## What changes for learners

- **Your own server:** an address is optional. Learners add or remove it in Settings › Account & system › Sign-in.
- **`RS_DEPLOYMENT=cloud`:** a new account needs a confirmed address. An invitation sent by email has already confirmed
  it; with a link you copied, the join page asks for an address and the code sent to it. Accounts that already exist
  keep working and are asked for an address on Today.

Changing an address needs the password or a passkey again and the code from the new address. The old address is told and
can undo the change for 7 days.

## A forgotten password

With email on, the sign-in page has **Forgot your password?**. The learner types their address and gets a link that
works once, for 1 hour. A new password signs everyone else out, assistants included; the learner then sees which
passkeys and connector tokens still open the account and can remove them.

- The page says the same whether or not the address has an account. An address without one gets no message.
- At most 3 messages an hour and 6 a day go to one address, and a third of `RS_MAIL_DAILY_LIMIT` in all. Your phone
  gets an alert when that third is used up: someone may be asking in bulk.
- **With two-step sign-in on, the link also needs the second step,** so a mailbox alone does not open the account
  ([two-step-sign-in.md](two-step-sign-in.md)).
- **Your own account, the operator's, gets a link only with two-step sign-in on,** because it runs the server. Without
  it, sign in with a passkey and change the password in Settings, or run `recallspring reset-password --username <name>` on the server.
- **An address that was put back from a message gets no link** until the learner signs in and confirms it in Settings ›
  Account & system › Sign-in. Otherwise someone reading an old mailbox could put it back and take the account. A
  learner who cannot sign in then needs a sign-in link from you, after you checked that it is them.
- Without two-step sign-in, whoever reads a learner's current mailbox can set a new password with it, as with any
  service that does this.

The [Privacy Notice](https://recallspring.org/privacy/) says what is sent and names the mail service of RecallSpring
Cloud. If you use another one, tell your learners which.

## When messages do not go out

RecallSpring tries again after 1, 5, 15, 60 and 240 minutes, then gives up. Settings › Server › Email shows what waits,
and the operator's phone gets an alert after three failed tries or when the daily limit is reached. Nobody who already
has an account is locked out: signing in never needs email. On a Cloud server, joining with a copied link waits until
email works again.

The text and address of a message are deleted as soon as it was sent or given up, and the rest of its record after 7
days. After a restore from a backup, waiting messages are dropped rather than sent late.

## Turn it off

Remove the lines from `.env` and run `recallspring start`. Confirmed addresses stay with the accounts and can be used
again later.
