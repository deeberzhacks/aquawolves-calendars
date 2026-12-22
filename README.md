# Aquawolves Practice Calendars

One subscribable calendar per training group (Nationals, National Prep, Seniors,
Gold, Cobalt, Silver, Blue, Bronze), plus **All groups** and **Meets**.

Several times a day, GitHub reads Coach's recent posts on the team News page,
pulls every schedule grid it finds, and republishes the calendars. Anyone
subscribed sees changes automatically.

- **Final schedules** show as normal events.
- **Draft schedules** show as `DRAFT – Silver practice` and are replaced
  automatically when the final version is posted.
- Past practices stay on the calendars for about 4 months.

**Subscribe page (share this one link):**
`https://<your-github-name>.github.io/AquawolvesCalendar/`

## How it reads Coach's posts

- **Titles don't matter.** It reads the newest 12 News posts and uses any table
  whose rows start with a weekday ("Monday", "Tue 12/22", ...).
- **Dates** come from each row ("Monday 12/21"). If a row has only a weekday, the
  date comes from a "Week of 1/4" in the post title. Rows with no date either way,
  like the season-long template, are skipped.
- **DRAFT**: a whole post is a draft if its title says DRAFT. A table inside a
  post is a draft if a line between it and the table above says DRAFT (for
  example "THIS IS A DRAFT"). The intro above the first table is ignored,
  because Coach sometimes mentions next week's draft there.
- **Final beats draft**, and a newer post beats an older one, day by day.
- **Meets**: a day with "MEET" (or "sprint meet", etc.) goes on the Meets
  calendar. Meet names come from the Events page when possible.

## Files

| File | What it is |
|---|---|
| `swim_sync.py` | Builds the calendars |
| `meet_lookup.py` | Optional: reads meet names from the Events page |
| `requirements.txt` | Python packages |
| `.github/workflows/swim-sync.yml` | The schedule that runs it and publishes the page |
| `docs/` | Created by the script: the `.ics` calendars, the subscribe page, and saved data. Don't edit by hand. |

## If something looks wrong

1. Open **Actions**, click the latest run, and expand **Build calendars**. The log
   lists each post, each table (final / DRAFT / skipped), and the next 14 days.
2. Use **Run workflow** to update immediately instead of waiting.
3. Subscribed calendars refresh on the subscriber's schedule: Apple usually within
   an hour, Google Calendar can take up to a day.

## Settings you might change (top of `swim_sync.py`)

- `GROUPS`: group names, how Coach writes them, and calendar colors.
- `LOCATIONS`: pool names and addresses.
- `MAX_POSTS` / `KEEP_DAYS`: how many posts to read and how long to keep history.
