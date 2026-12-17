# Off-site copy to Azure Blob

Decided 2026-12-08. Once a week RecallSpring uploads the newest **encrypted** backup to a container in Azure Blob
Storage. The server gets a key that can only **add files and list them**: it can never read, overwrite or delete
what is there. So a broken or compromised server cannot destroy the off-site copies, and nobody who takes the server
can read them back through it. Azure itself deletes old copies (a lifecycle rule), and soft delete keeps a deleted
copy 7 more days.

This is separate from **Cloud copy** (Google Drive, Dropbox, OneDrive or a synced folder, after every backup). The
two can run together.

Only the operator sets it up (Settings › Data & backups › Off-site copy), and only with encryption of backups on:
only encrypted backups leave the server.

## 1. In Azure (once)

Signed in to the [Azure portal](https://portal.azure.com) with your own account:

1. **Storage account** (Create a resource › Storage account):
   - Region: one in the EU (for example Sweden Central or West Europe), so the backups stay in the EU.
   - Performance **Standard**, redundancy **LRS** (locally redundant: the cheapest; the copy is already the second
     place your backups live).
   - Advanced: **Require secure transfer** on, **minimum TLS 1.2**, **Allow enabling anonymous access on individual
     containers** off, **Allow storage account key access** on (the key below is signed with the account key),
     default **access tier Cool**.
   - Data protection: **Enable soft delete for blobs, 7 days**. Leave versioning and change feed off.
2. **Container** (Data storage › Containers › + Container): for example `recallspring-offsite`, anonymous access
   level **Private**.
3. **Lifecycle rule** (Data management › Lifecycle management › Add a rule):
   - Rule scope: limit blobs with filters; blob type **Block blobs**, subtype **Base blobs**.
   - Base blobs: **if created more than 28 days ago, then delete the blob**.
   - Filter set, prefixes: `recallspring-offsite/weekly/` and `recallspring-offsite/check/` (container name first).

   Why 28 days: about four weekly copies are kept, and with 7 days of soft delete nothing stays longer than 35
   days, which is what RecallSpring promises learners about data removed for good. Azure runs the rule once a day,
   so a copy may stay a day longer.
4. **The key** (the container › Settings › Shared access tokens):
   - Signing method **Account key**, signing key Key 1. (A user delegation key lasts at most 7 days.)
   - Permissions: **Create** and **List**, nothing else. RecallSpring refuses a key that can Read, Write, Delete or
     more: a key that can delete would let a broken server delete the copies too.
   - Start: now. Expiry: up to a year ahead (for example 30 September next year). RecallSpring refuses a key that
     ends within 7 days.
   - Allowed IP addresses: optional, your server's public address if it has a fixed one.
   - Allowed protocols: **HTTPS only**.
   - **Generate SAS token and URL**, then copy the **Blob SAS URL**. It looks like
     `https://<account>.blob.core.windows.net/recallspring-offsite?sp=cl&st=…&se=…&spr=https&sv=…&sr=c&sig=…`.

   Treat it like a password. Rotating the storage account's Key 1 ends it at once.
5. Optional: Cost Management › Budgets, a small monthly budget with an e-mail alert.

Cost: Cool tier is a few cents per GB a month; each week the whole backup is uploaded again (see below), so expect
about five times one backup's size stored at any time. Cool tier bills each blob for at least 30 days.

## 2. In RecallSpring

Settings › Data & backups › **Off-site copy › Set up…**: paste the Blob SAS URL, **Check**, then **Save and copy
now**. *Check* shows the storage account, the container, what the key can do and its end date, and writes a small
test file (`check/<time>.txt`, deleted by the same rule). The first copy starts at once.

The address is stored in the server's secrets folder (encrypted, owner-only), never in the database or the backups,
and never shown again: Settings shows only the account, the container, the permissions and the end date. History and
the audit log record `backup.offsite_on`, `backup.offsite_key_replaced`, `backup.offsite_off` and
`backup.offsite_failed`, never the address.

Where Settings cannot change backups (`RS_BACKUP_SETTINGS_FROM_WEB=false`), use the command line; the address is read
from stdin only, so it never lands in the shell history:

```sh
recallspring offsite set --sas - < sas.txt     # Docker install: ./recallspring admin offsite set --sas - < sas.txt
recallspring offsite status
recallspring offsite copy
recallspring offsite stop
```

Delete `sas.txt` afterwards.

## 3. What happens each week

- After the first good encrypted backup on or after Sunday (in the server's time zone), RecallSpring uploads it;
  one copy a week. **Copy now** uploads the newest backup at any time.
- Right after encryption is turned on, every backup so far is unencrypted, so there is nothing to copy yet. The row
  says **Waiting** (not a failure, no phone alert) and the copy starts after the next backup; **Back up now** starts it
  sooner.
- Each weekly copy is **complete on its own**: `weekly/<backup name>/` holds `snapshots/<backup name>/` (the
  encrypted database dump, the encrypted secrets and the manifest) and `sealed/` (every encrypted file that backup
  needs). The local backup folder stores a file once and shares it between backups, but Azure's rule deletes by age,
  so a shared file uploaded six weeks ago would be deleted while the newest copy still needs it.
- Every 8 MiB piece is sent with its checksum (Azure refuses a damaged one) and the manifest goes last, so a copy
  with a manifest is complete. Afterwards the list of the copy (names and sizes) must match the backup. The key
  cannot read, so nothing is downloaded again; the backup itself was already test-restored on the server.
- An interrupted copy goes on where it stopped: files already in Azure with the right size are skipped.
- A failed copy tries again after 15 minutes, 1, 4 and 12 hours. Local backups are never affected.

## 4. Warnings

On Today › Needs attention (the operator), in the row and, if phone alerts are set up, as an alert (*The off-site copy
fails, or its key ends soon*, on by default; Settings › Server › Alerts):

- the key ends in 60, 30 and 7 days: make a new key (step 4 above, the same container) and paste it with **Replace
  key…**; the copies already in Azure stay;
- a copy failed (Today after a day of failures), or none was made for 9 days;
- the key has ended: the copy **pauses** and says so until a new key is pasted. Nothing is lost; local backups go on.

## 5. Getting it back

The server's key cannot read, so you download with your own Azure account, on your own computer. Your account needs
the role **Storage Blob Data Reader** on the container (or use Azure Storage Explorer, which can also use the account
key).

```sh
azcopy login
azcopy copy "https://<account>.blob.core.windows.net/recallspring-offsite/weekly/20261206-030000/*" ./offsite --recursive
```

The folder `./offsite` is a backup folder of its own, with the one backup in it:

```sh
# the whole server, with the current deletion journal kept separately from these snapshots
recallspring backup-restore --from ./offsite --key recovery-key.txt --removed-list ./removed-for-good.jsonl \
  --database recallspring_restored --storage /data/storage-restored

# or one learner's course or files (docs/restore-from-backup.md)
recallspring restore-learner --request 7f3c2a91 --backups ./offsite --from 2026-12-06 --identity - < recovery-key.txt
```

You need the **recovery key** for both: the copies are encrypted with it, like the backups. A whole-server restore
also needs the [current deletion journal](restore-from-backup.md#restoring-the-whole-server) from the original instance.

With the Docker install the commands run inside the container, which sees the install folder's `data` folder as
`/data`: copy the downloaded folder to `<install folder>/data/offsite`, then for example
`./recallspring admin restore-learner --request 7f3c2a91 --backups /data/offsite --from 2026-12-06 --identity - < recovery-key.txt`,
and delete `data/offsite` afterwards.

## 6. Stopping

**Stop off-site copy…** forgets the key; no more copies are made. The copies already in Azure stay until the rule
deletes them (28 days). To end it at once, delete the container or the storage account in the Azure portal yourself;
RecallSpring cannot.
