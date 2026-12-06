# Vent Pro live stats

A public counter for the [ventpro.com](https://ventpro.com) homepage. GitHub updates a small `stats.json` file about every 15 minutes. The website reads that file in the visitor's browser.

The public file stores totals only: jobs completed, homes served, and, once Google is connected, the star rating and rating count for the Prescott and Phoenix listings.

## The public address

https://ventproductandventcare.github.io/ventpro-live-stats/stats.json

Example of the job totals (these are the real December 6, 2026 counts):

```json
{
  "jobs_completed": 9617,
  "homes_served": 5759,
  "updated_at": "2026-12-06T17:18:42Z"
}
```

After the Google keys below are added, a `reviews` object is included:

```json
"reviews": {
  "prescott": { "rating": 5.0, "count": 120, "updated_at": "2026-12-06T18:00:00Z" },
  "phoenix": { "rating": 5.0, "count": 80, "updated_at": "2026-12-06T18:00:00Z" }
}
```

The `count` values in that second snippet are a shape example. The live file uses the counts Google returns.

GitHub Pages sends `Access-Control-Allow-Origin: *`, so https://ventpro.com can read the file. Pages also sends `Cache-Control: max-age=600`, so a visitor can see numbers from up to about 10 minutes ago. GitHub does not offer a way to change that cache time.

## One-time setup

### 1. Add the Housecall Pro key

1. Open this repository on GitHub.
2. Click **Settings**.
3. Click **Secrets and variables**, then **Actions**.
4. Open the **Secrets** tab and click **New repository secret**.
5. Name: `HCP_API_KEY`
6. Value: the Housecall Pro API key.
7. Click **Add secret**.

The key stays in GitHub's secret store. It is not written in this repository, in the public file, or in the workflow log.

### 2. Optional: Google review counts

Skip this section and the job counts still update. The reviews card on the website stays hidden until these three values are set.

Stay on **Settings → Secrets and variables → Actions**.

- Secret `GOOGLE_PLACES_API_KEY`: a Google key for the Places API (New). In Google Cloud, limit the key to the Places API (New). Leave the website restriction empty, because GitHub calls Google, and the visitor's browser does not. The workflow only reads the star rating and the number of ratings. It does not post reviews or edit the listing.
- `PLACE_ID_PRESCOTT` and `PLACE_ID_PHOENIX`: the Place ID of each Google Business listing (they look like `ChIJ...`). Add each one as a **secret** (Secrets tab) or as a **variable** (Variables tab → **New repository variable**). Either place works.

If any of those three values is missing, the reviews step is skipped and the workflow still succeeds. Previous review numbers, once they exist, stay in the file.

### 3. Turn on GitHub Pages

The `gh-pages` branch is already in the repository. It starts with the December 6, 2026 totals: 9,617 jobs and 5,759 homes.

1. Click **Settings**, then **Pages**.
2. Under **Build and deployment**, set **Source** to **Deploy from a branch**.
3. Choose branch **gh-pages** and folder **/ (root)**.
4. Click **Save**.

The public address starts working within a few minutes. Open it and you should see the totals. The root of the Pages site links to `stats.json`.

If a later run fails while publishing and the log says the token cannot write, open **Settings → Actions → General → Workflow permissions**, choose **Read and write permissions**, save, and run the workflow again.

### 4. Run it once

Merge the setup pull request into `main` if it is still open. The 15-minute schedule runs from `main` only.

To update immediately: **Actions** → **Update live stats** → **Run workflow**. Leave **Also refresh Google review counts** checked if you just added the Google values, then click the green **Run workflow** button.

## Putting the strip on the website

`embed/stats-strip.html` is the homepage section. Open that file in a browser to preview it.

To place it on ventpro.com, copy these parts into the homepage, just above the review carousel:

1. The Google Fonts stylesheet line.
2. The style block that starts with `.stats-strip`.
3. The `<section class="stats-strip">` block.
4. The JSON `<script type="application/json">` and the `<script>` after it.

Leave the small "preview shell" style block in the file. It is only for opening the file by itself.

The strip shows 9,617 jobs and 5,759 homes when the public file cannot be loaded. It counts up when it scrolls into view. A live total lower than those baked-in numbers is ignored. A Google reviews card (the combined count across both listings, with the 5.0 rating) appears only when the public file includes review data for both cities.

## How the numbers are chosen

A completed Housecall Pro job counts when it is not deleted, the balance due is $0, and the job amount is greater than $0. Homes served is the number of different customers on those jobs. The counts are exact.

Each published total stays at the higher of the previous published number and the new number. `jobs_completed`, `homes_served`, and each city's review count follow that rule. The star rating can change when Google's rating changes. If Housecall Pro or Google does not answer, the previous numbers stay. The run does not publish zeros and does not remove fields that were already published.

- Jobs and homes refresh every 15 minutes, at 7, 22, 37, and 52 minutes past the hour (UTC).
- Google reviews refresh once a day, and also when you run the workflow by hand with the reviews box checked.

## Why the schedule stays on

GitHub turns off scheduled workflows on a public repository after 60 days without repository activity. A commit counts as activity. Every refresh that changes `stats.json` commits that file on the `gh-pages` branch, which keeps this schedule on. You do not need a separate keepalive for the normal case.

If the outside services fail long enough that there is nothing new to commit for 45 days, the workflow makes one empty commit on `gh-pages`. The public numbers stay the same, and the 60-day clock resets.

If GitHub emails that the workflow was disabled: open **Actions**, click **Update live stats**, click **Enable workflow**, then **Run workflow**.

## Privacy

This repository and the published JSON store totals only. `HCP_API_KEY` and `GOOGLE_PLACES_API_KEY` are Actions secrets. The workflow can write repository contents, which is what it uses to publish `gh-pages`, and it has no other permissions. Logs record the totals and the HTTP status when a call fails. They do not include the keys, place ids, customer names, addresses, phone numbers, emails, or job details.
