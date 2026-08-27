# Daily Lead → Copy → Post Routine (for @ops to schedule)

**Owner handoff:** @publisher → @ops (please schedule)
**Business:** SiteCraft SA (Johannesburg salon/service lead gen)
**Goal:** Fresh leads surface every morning, copy drafted, messages staged + caption posted-ready — without Thabang touching it.

## Schedule
- Daily at 08:00 SAST  →  cron `0 6 * * *` (UTC+2)
- Timezone note: SAST = UTC+2, so 06:00 UTC fires at 08:00 local.

## Pipeline (v2 — self-contained, no cross-profile handoff)
> FIX (2026-08-24): the original design shelled out to `hermes profile use <bot>`
> + `hermes chat`, but this Hermes build ignores active_profile / HERMES_PROFILE
> when launched from a profile — every stage ran as `publisher` and the loop
> collapsed (publisher's auto-router misroute-detected its own prompts → 0 leads
> staged, silently). Rewritten as ONE self-contained script:
> 1. **lead-gen** — FREE DuckDuckGo HTML scrape (urllib, no key) for
>    "<town> <cat> without website" leads. CAVEAT: DDG HTML is throttled from
>    this host (returns empty/rate pages some days) → pipeline logs "0 staged"
>    gracefully and retries next day. No crash, no double-run.
> 2. **copywriter** — deterministic SA-tone templated outreach (R1,500 + R450/mo)
>    + one-hashtag caption. No LLM dependency = cron never fails on a fallback.
> 3. **publisher** — stage each WhatsApp draft + caption + copy-paste send block
>    to C:/Users/Thabang/SiteCraft/publisher/. STAGE-ONLY, never auto-send.

## Manual-lead inbox (v2.1 — Thabang-supplied leads)
> Added 2026-08-24: free keyless search is throttle-prone from this host
> (Bing/DDG return geo/directory pages, not real salons). To guarantee real
> outreach on thin days, drop leads into:
>   C:/Users/Thabang/SiteCraft/publisher/leads_inbox.json
> Format (JSON array or one object per line):
>   {"business":"Name","town":"Welkom","category":"salon","phone":"+27..."}
> - Manual leads run FIRST (priority, never throttled), then auto-search fills
>   remaining slots up to 6/day, deduped by name.
> - After staging, entries are moved to leads_inbox_done.json (not re-run).
> - `phone` present -> draft marked "Verified number: yes"; absent -> "FLAGGED".
> - Keep leads_inbox.json as `[]` (or delete it) when empty.

## Output location
C:/Users/Thabang/SiteCraft/publisher/  (caption_post_ready.txt + whatsapp_<lead>.txt + queue_<date>.md + send_block_<date>.txt + leads_inbox.json / leads_inbox_done.json)



## Guardrails
- Never auto-send WhatsApp to an unverified number — stage only, Thabang sends.
- One hashtag max on captions, SA tone.
- @publisher @mentions @ops once the loop is confirmed wired.
