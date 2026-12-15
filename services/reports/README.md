# rmod-reports

A small Cloudflare Worker that receives test reports from R Mod Assistant.
Volunteers choose to send a report after trying a mod on their camera. The
reports show which camera models and firmware versions work.

- Address: `https://reports.rcount.app`
- `POST /v1/reports` stores one report and answers `201 {"id":"RM-XXXXXXXX"}`.
- `GET /v1/health` answers `200 {"ok":true}`.

## What it stores

One row per report in a D1 database:

- a random report id (`RM-` and 8 characters) and the time it arrived (UTC)
- the app version, operating system name and app language
- the camera model and firmware version
- which steps passed or failed, and the four yes/no answers
- the SHA-256 and size of the ROM dump, and the SHA-256 of the build
- the names of the chosen mods
- the comment, if the volunteer wrote one

## What it never stores

- **No IP address.** The IP is used only to limit each sender to 5 requests
  per minute. It is not saved and not logged. Request logging is turned off in
  `wrangler.jsonc`; leave it off.
- **No ROM.** Only its hash and size. The ROM cannot be rebuilt from a hash.
- **No photos or other files.**
- **No serial numbers.**
- **No names, emails or accounts.**

The report has no field for any of these, and a report with an extra field is
rejected. The comment is free text, so it holds whatever the volunteer typed.
If someone writes personal details there, delete the report (see below).

## Tests

No install needed:

```sh
npm test
```

## Deploy

Run these from this directory. You need to be logged in (`npx wrangler login`).

1. Create the database:

   ```sh
   npx wrangler d1 create rmod-reports
   ```

2. Copy the `database_id` it prints into `wrangler.jsonc`, replacing
   `REPLACE_AFTER_D1_CREATE`.

3. Create the table:

   ```sh
   npx wrangler d1 migrations apply rmod-reports --remote
   ```

4. Deploy:

   ```sh
   npx wrangler deploy
   ```

5. Check it: `curl https://reports.rcount.app/v1/health`

## Read reports

Latest 20 reports:

```sh
npx wrangler d1 execute rmod-reports --remote --command "SELECT id, received_at, mode, model, firmware, app_version FROM reports ORDER BY received_at DESC LIMIT 20"
```

One full report:

```sh
npx wrangler d1 execute rmod-reports --remote --command "SELECT payload FROM reports WHERE id = 'RM-XXXXXXXX'"
```

Count by camera and firmware:

```sh
npx wrangler d1 execute rmod-reports --remote --command "SELECT model, firmware, COUNT(*) AS reports FROM reports GROUP BY model, firmware ORDER BY reports DESC"
```

## Delete a report

The app shows the volunteer their report id. If they ask for the report to be
removed, delete it by that id:

```sh
npx wrangler d1 execute rmod-reports --remote --command "DELETE FROM reports WHERE id = 'RM-XXXXXXXX'"
```

Then check it is gone:

```sh
npx wrangler d1 execute rmod-reports --remote --command "SELECT COUNT(*) FROM reports WHERE id = 'RM-XXXXXXXX'"
```

D1 keeps point-in-time backups (Time Travel) for up to 30 days, so a deleted
row can remain in those backups until they expire.
