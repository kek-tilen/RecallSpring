# Open sign-up (optional)

Accounts on a RecallSpring server come from invitations. On a server for many learners (`RS_DEPLOYMENT=cloud`) the
operator can also let anybody make one: the sign-in page then shows **Create an account** instead of **Request an
invitation**. It is off until you turn it on, twice.

## What a visitor does

1. Types an email address and gets a six-digit code. No account exists before the code is typed.
2. Chooses a sign-in name, a password and a time zone, says they are at least 16 and accepts your terms of use.
3. Starts with the same first steps as someone with an invitation. Who came from an assistant's *Connect* (Claude,
   ChatGPT) goes back to the page that connects it.

The page never says whether an address already has an account; only its mailbox learns that. RecallSpring does not ask
for a date of birth.

## What it needs

- Email that works: [docs/email.md](email.md).
- Your name and contact: `RS_OPERATOR_NAME` and `RS_OPERATOR_CONTACT`.
- Terms of use on a page of yours: `RS_TERMS_URL`. Have them, and your privacy notice, checked by someone who knows the
  law where you are. You run the service, so they are yours; RecallSpring cannot write them for you.
- A limit of accounts for the server: `RS_MAX_ACCOUNTS`.
- A backup that succeeded, and a learners' disk that is less than 70 % full.

## Turn it on

Add these lines to `.env` in the install folder, then run `recallspring start`:

```
RS_OPEN_SIGN_UP=true
RS_TERMS_URL=https://example.org/terms
```

| Setting | Meaning | Default |
|---|---|---|
| `RS_OPEN_SIGN_UP` | Whether you can open sign-up in the app at all | `false` |
| `RS_TERMS_URL` | Your terms of use, an `https://` address | none |
| `RS_TERMS_VERSION` | Raise it by one when the terms change so much that learners have to accept them again | 1 |
| `RS_PUBLIC_CHECK` | The browser check before the public forms send a message: `true` or `false`. It needs https | on with `RS_DEPLOYMENT=cloud` |
| `RS_CHECK_COST`, `RS_CHECK_COUNTER` | The size of its task: iterations of one try, and how many tries at most (half on average) | 1000, 1000 |

Then open it in **Settings › Server › Open sign-up**. The card shows what is still missing. You choose two limits and
confirm it is you:

- **Accounts altogether.** Open invitations count, so a place you promised is never given away.
- **New ones in 24 hours.** A wave of made-up accounts stops here until you look.

Start small, for example with 25 places for a week, and raise the limits later on the same card.

**Close sign-up** works at once, with one click. Who was just filling in the form can no longer finish. Accounts that
were made stay, and invitations work all the time.

## It pauses by itself

Nobody can sign up while a limit is reached, the learners' disk is 70 % full, backups are more than a day late or email
does not go out. It goes on by itself when that is over. The card says why it is paused, and your phone gets one alert
for each pause when alerts are on (Settings › Server › Alerts). What you closed yourself stays closed, also after
`RS_OPEN_SIGN_UP` was taken away and set again, and after a restore from a backup.

## Misuse

- Codes go at most 3 times an hour and 8 times a day to one address, and 5 times an hour to one visitor.
- All codes for signing up together take at most a third of `RS_MAIL_DAILY_LIMIT`. Links for forgotten passwords have a
  third of their own, so someone who uses up the first cannot stop the second.
- There is no CAPTCHA. Someone with many real mailboxes can still make several accounts, up to your daily limit.
- **Settings › Server › Accounts** shows who signed up, and can show only empty accounts that nobody used for 60 days.
  RecallSpring never deletes them by itself.

## Terms of use

With `RS_TERMS_URL` set, everyone who makes an account accepts the terms, with an invitation as well, even while sign-up
is closed. RecallSpring keeps the version and the time. Accounts that were there before are asked on Today; nobody is
locked out. You, the operator, are not asked.

Without `RS_TERMS_URL` nothing is asked and nothing is shown.

## Turn it off

Close it in Settings › Server, or remove `RS_OPEN_SIGN_UP` from `.env` and run `recallspring start`.
