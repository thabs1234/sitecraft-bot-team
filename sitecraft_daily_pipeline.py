#!/usr/bin/env python3
"""
SiteCraft SA daily lead -> copy -> post pipeline (self-contained, v2).

WHY v2: the original shelled out to `hermes profile use <bot>` + `hermes chat`,
but this Hermes build ignores active_profile / HERMES_PROFILE when launched from
a given profile -- every stage ran as `publisher` and the loop collapsed
(publisher's auto-router misroute-detected its own prompts). Result: 0 leads
staged, silently, forever.

v2 does the whole loop inside ONE script, no cross-profile handoff:
  - lead-gen  : FREE DuckDuckGo HTML scrape (urllib, no key) for "<town> <cat>
                without website" leads. (Matches CLAUDE.md money-engine rule.)
  - copywriter: deterministic templated outreach + caption (R1,500 + R450/mo
                offer, SA tone, <=1 hashtag) -- no LLM dependency, so the cron
                never fails on a model fallback.
  - publisher : stage each WhatsApp draft + caption to disk; NEVER auto-send
                (Thabang sends from his own WhatsApp). Stage-only.
Output: C:/Users/Thabang/SiteCraft/publisher/

This script is intentionally free, keyless, and dependency-light so the daily
cron is resilient. If you later want LLM-written copy, swap the
`draft_copy()` function for a hermes/HTTP call -- but keep it inside this
script (no subprocess profile switching).
"""
import os, re, json, datetime, urllib.request, urllib.parse

OUT_DIR = "C:/Users/Thabang/SiteCraft/publisher"
TOWNS = [
    "Johannesburg", "Mbombela", "Rustenburg", "Kimberley", "George",
    "Paarl", "Welkom", "Klerksdorp", "Bethlehem", "Mahikeng",
]
CAT = "salon or spaza shop"
PROVINCES = ["Free State", "Gauteng", "Limpopo", "KwaZulu-Natal", "Western Cape",
             "Eastern Cape", "Northern Cape", "North West", "Mpumalanga"]
# A result is only a lead if its title/snippet signals a real business in the
# target vertical. Without this, free engines return travel/sports/directory junk.
BUSINESS_KW = ["salon", "spaza", "hair", "beauty", "barber", "nails", "spa",
               "saloon", "stylist", "salon"]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

OFFER = ("SiteCraft SA — we build your local business a clean website + keep "
         "you found on Google for R1,500 once-off setup and only R450/month. "
         "No long contract.")


def town_for_today():
    idx = datetime.date.today().timetuple().tm_yday % len(TOWNS)
    return TOWNS[idx]


def _extract_results(html, title_pat, snip_pat, max_results=8):
    """Generic extractor shared by DDG + Bing HTML scrapes."""
    results = []
    titles = re.findall(title_pat, html, re.S)
    snippets = re.findall(snip_pat, html, re.S)
    for i, (href, title) in enumerate(titles[:max_results]):
        m = re.search(r"uddg=([^&]+)", href)
        real = urllib.parse.unquote(m.group(1)) if m else href
        snip = re.sub(r"<[^>]+>", "", snippets[i]) if i < len(snippets) else ""
        snip = re.sub(r"\s+", " ", snip).strip()
        title_txt = re.sub(r"<[^>]+>", "", title)
        title_txt = re.sub(r"\s+", " ", title_txt).strip()
        if real.startswith("http"):
            results.append((title_txt, real, snip))
    return results


def ddg_search(query, max_results=8):
    """Free DuckDuckGo HTML scrape. Returns list of (title, url, snippet)."""
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
    except Exception as e:
        return [], f"search_error: {e}"
    return _extract_results(
        html,
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        r'class="result__snippet"[^>]*>(.*?)</a>',
        max_results,
    ), None


def bing_search(query, max_results=8):
    """Free Bing HTML scrape (keyless) — used as fallback when DDG throttles."""
    import base64
    url = "https://www.bing.com/search?q=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
    except Exception as e:
        return [], f"search_error: {e}"
    blocks = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', html, re.S)
    results = []
    for b in blocks[:max_results]:
        h2 = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
        if not h2:
            continue
        href, title = h2.group(1), h2.group(2)
        # Bing wraps the real URL in /ck/a?...&u=a1<base64> — decode it.
        # Note: Bing HTML-encodes ampersands as &amp; so unescape first.
        decoded_href = href.replace("&amp;", "&")
        real = decoded_href
        um = re.search(r"[?&]u=a1([^&]+)", decoded_href)
        if um:
            try:
                real = base64.urlsafe_b64decode(um.group(1) + "==").decode("utf-8", "ignore")
            except Exception:
                real = decoded_href
        pm = re.search(r"<p[^>]*>(.*?)</p>", b, re.S)
        snip = re.sub(r"<[^>]+>", "", pm.group(1)) if pm else ""
        snip = re.sub(r"\s+", " ", snip).strip()
        title_txt = re.sub(r"<[^>]+>", "", title)
        title_txt = re.sub(r"\s+", " ", title_txt).strip()
        if real.startswith("http") and "bing.com/ck/a" not in real:
            results.append((title_txt, real, snip))
    return results, None


def google_search(query, max_results=8):
    """Free Google HTML scrape (keyless) — last-resort fallback. Google obfuscates
    result links into JS, so this pulls every external href and de-obfuscates the
    /url?q= form. Frequently returns 0 on this host (rate-limited); never raises."""
    url = "https://www.google.com/search?q=" + urllib.parse.quote(query) + "&num=10"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
    except Exception as e:
        return [], f"search_error: {e}"
    candidates = []
    for h in re.findall(r'href="(/url\?q=|https?://)([^"&]+)"', html):
        pre, u = h
        real = urllib.parse.unquote(u)
        if pre == "/url?q=":
            real = urllib.parse.unquote(u.split("&")[0])
        if any(b in real.lower() for b in ["google.", "gstatic", "youtube.",
                "accounts.google", "googleapis", "schema.org"]):
            continue
        if real.startswith("http") and "google" not in real.lower():
            candidates.append(real)
    results = []
    for real in candidates[:max_results]:
        results.append((real.split("/")[-1].replace("-", " ").title()[:60] or real, real, ""))
    return results, None


# Query variants — rotated so a throttle on one phrasing still finds leads.
# Pivot toward business-listing style queries (real salons/spaza shops), not
# thin "without website" phrasing that returns mostly geo/directory junk.
QUERY_VARIANTS = [
    '{town} hair salon',
    '{town} spaza shop',
    '{town} beauty salon contact',
    '{town} salon near me',
]


def find_leads(town, cat):
    """Search engines in fallback order; rotate query wording on each attempt.
    Returns (leads, error_or_None). Never raises."""
    # engines = [ddg_search, bing_search, google_search]
    # NOTE: google_search disabled 2026-08-24 — Google obfuscates result links into
    # JS and the derived titles are junk (e.g. "U.S. Time Zones"). Not trustworthy for
    # real-business leads. DDG/Bing are the vetted free sources; both throttled/blocked
    # from this host today, so the pipeline honestly yields 0 rather than fake leads.
    engines = [ddg_search, bing_search]
    last_err = None
    # results that are NOT real businesses — drop them
    NONBIZ = ["wikipedia", "britannica", "wikidata", "tripadvisor", "trip101",
              "trip101.com", "booking.com", "expedia", "gov.za", "municipal",
              "tourism", "things to do", "best things", "about welkom", "history of",
              "places to visit", "to visit", "top 10", "getaway", "tourist",
              "prediction", "livescore", "betting", "odds", "police club",
              "sports lovers", "vs kalighat", "preview", "soccer", "match",
              "xscores", "sporty", "betimate"]
    for qi, qtmpl in enumerate(QUERY_VARIANTS):
        query = qtmpl.format(town=town, cat=cat)
        for engine in engines:
            raw, err = engine(query)
            if err:
                last_err = err
                continue
            leads = []
            for title, url, snip in raw:
                low = (title + " " + url + " " + snip).lower()
                if any(s in url.lower() for s in ["facebook", "instagram",
                        "linkedin", "yelp", "yellowpages", "gov", "wikipedia",
                        "bing.com", "duckduckgo", "mzansimirror", "trip101",
                        "tripadvisor", "booking.com", "expedia"]):
                    continue
                # skip non-business / geographic / directory results
                if any(nb in low for nb in NONBIZ):
                    continue
                # require a POSITIVE business signal for the target vertical
                if not any(k in low for k in BUSINESS_KW):
                    continue
                biz = re.sub(r"\s*[-|–].*$", "", title).strip()[:60] or url.split("/")[-1][:40]
                if not biz or biz.lower() == town.lower():
                    continue
                # reject geo / directory page titles (e.g. "Welkom, Free State")
                biz_low = biz.lower()
                if (biz_low.startswith(town.lower() + ",")
                        or biz_low.endswith(tuple(", " + p.lower() for p in PROVINCES))):
                    continue
                score = 5
                if "salon" in low or "spaza" in low or "hair" in low or "beauty" in low:
                    score += 2
                if "website" in snip.lower() and ("no" in snip.lower() or "without" in snip.lower()):
                    score += 2
                leads.append({
                    "business": biz,
                    "town": town,
                    "source_url": url,
                    "snippet": snip[:160],
                    "score": score,
                    "verified_number": False,
                    "cat": cat,
                })
                if len(leads) >= 3:
                    break
            if leads:
                return leads, None
    if last_err:
        return [], last_err
    # all engines returned 0 (throttled/blocked) — honest empty, not junk
    return [], "all_engines_empty"


def draft_copy(lead):
    """Templated, SA-tone outreach + caption. No LLM needed (resilient)."""
    biz = lead["business"]
    town = lead["town"]
    # clean category phrase for natural reading
    cat_phrase = (lead.get("cat") or "local business").replace(" or ", " and ")
    msg = (
        f"Hi {biz} in {town} 👋 I'm Thabang from SiteCraft SA. "
        f"Most customers in {town} search Google before they visit — and many "
        f"local {cat_phrase} still can't be found online. "
        f"We'll build you a clean site + keep you on Google's map for "
        f"R1,500 once-off and just R450/month. No contract. "
        f"Can I send you a quick example? 😊"
    )
    caption = (
        f"{biz} in {town} deserves to be found online. "
        f"SiteCraft SA builds local sites + Google visibility from R1,500 setup, "
        f"R450/mo. DM us to get your business on the map. #SiteCraftSA"
    )
    return msg, caption


def stage(leads, town, stamp):
    os.makedirs(OUT_DIR, exist_ok=True)
    lines = [f"# SiteCraft queue {stamp}", ""]
    send_block = [f"# Manual-send block ({stamp}, town={town}) — paste into YOUR WhatsApp:", ""]
    staged = 0
    for i, lead in enumerate(leads, 1):
        msg, caption = draft_copy(lead)
        fn = f"whatsapp_{re.sub(r'[^a-z0-9]+', '', lead['business'].lower())}{town.lower()}.txt"
        with open(os.path.join(OUT_DIR, fn), "w", encoding="utf-8") as f:
            f.write(msg)
        lines.append(f"## Lead {i}: {lead['business']} ({lead.get('cat','')}) — {lead['source_url']}")
        lines.append(f"- WhatsApp draft: \"{msg}\"")
        lines.append(f"- Verified number: {'yes' if lead['verified_number'] else 'FLAGGED (find public number or skip)'}")
        lines.append(f"- Caption: \"{caption}\"")
        lines.append(f"- Send: pending (manual)")
        lines.append("")
        send_block.append(f"[{i}] {lead['business']} ({lead['town']}): {msg}")
        send_block.append("")
        staged += 1
    # write queue + caption file
    qpath = os.path.join(OUT_DIR, f"queue_{stamp}.md")
    with open(qpath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    capath = os.path.join(OUT_DIR, "caption_post_ready.txt")
    with open(capath, "a", encoding="utf-8") as f:
        for lead in leads:
            _, caption = draft_copy(lead)
            f.write(caption + "\n")
    sbpath = os.path.join(OUT_DIR, f"send_block_{stamp}.txt")
    with open(sbpath, "w", encoding="utf-8") as f:
        f.write("\n".join(send_block))
    return qpath, capath, sbpath, staged


def load_manual_leads():
    """Thabang's manual-lead inbox: drop businesses here, they get staged
    (priority, bypasses throttled free search). Format (one object per line
    or a JSON array):
      {"business": "Lerato Hair & Beauty", "town": "Welkom",
       "category": "salon", "phone": "+27..."}  # phone optional
    After staging, entries are moved to leads_inbox_done.json so they aren't
    re-run. If the file is missing or empty, returns [].
    """
    inbox = os.path.join(OUT_DIR, "leads_inbox.json")
    done = os.path.join(OUT_DIR, "leads_inbox_done.json")
    if not os.path.exists(inbox):
        return [], []
    try:
        raw = open(inbox, encoding="utf-8").read().strip()
    except Exception:
        return [], []
    if not raw:
        return [], []
    # accept either a JSON array or newline-delimited JSON objects
    entries = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            entries = parsed
        elif isinstance(parsed, dict):
            entries = [parsed]
    except Exception:
        for line in raw.splitlines():
            line = line.strip().rstrip(",")
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except Exception:
                continue
    leads = []
    for e in entries:
        if not isinstance(e, dict) or not e.get("business"):
            continue
        leads.append({
            "business": str(e["business"]).strip(),
            "town": str(e.get("town") or town_for_today()).strip(),
            "source_url": str(e.get("source_url") or e.get("url") or "manual-entry"),
            "snippet": str(e.get("snippet") or ""),
            "score": 99,  # manual leads always prioritized
            "verified_number": bool(e.get("phone")),
            "cat": str(e.get("category") or CAT),
            "phone": str(e.get("phone") or ""),
        })
    return leads, entries


def archive_manual_leads(entries):
    """Move processed manual entries to the done file (append)."""
    if not entries:
        return
    done = os.path.join(OUT_DIR, "leads_inbox_done.json")
    existing = []
    if os.path.exists(done):
        try:
            d = json.loads(open(done, encoding="utf-8").read() or "[]")
            if isinstance(d, list):
                existing = d
        except Exception:
            existing = []
    existing.extend(entries)
    with open(done, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, ensure_ascii=False)
    inbox = os.path.join(OUT_DIR, "leads_inbox.json")
    # clear the inbox (processed)
    open(inbox, "w", encoding="utf-8").close()


# --- SureThing-style social-draft engine (free, offline, stage-only) ---
# Replicates the video's core value: auto-generate platform-tailored post
# DRAFTS per brand angle (text / image+caption / short-video script) across
# Twitter/X, Instagram, TikTok, YouTube, Reddit + reusable WhatsApp template.
# Runs EVERY day regardless of lead count (the video's "autopilot content").
SOCIAL_ANGLES = [
    {"topic": "Local Google visibility",
     "hook": "Your Johannesburg clients are Googling you right now — are you showing up?",
     "body": "Most local salons have no website, so they lose the customer who searches before they ever walk in. A local-ready site fixes that."},
    {"topic": "Price objection",
     "hook": "Think a website costs a fortune? Not here.",
     "body": "R1,500 once-off + R450/month gets you online with no dev retainer. One invoice, then a small monthly that covers hosting + updates + SEO."},
    {"topic": "Bookings while you sleep",
     "hook": "Your shop closes at 6. Your website never does.",
     "body": "A simple site takes bookings, shows your work, and answers 'are you open?' at 11pm."},
    {"topic": "Come & Buy cross-sell",
     "hook": "Running Come & Buy too? Your stock deserves a storefront.",
     "body": "Same build, tuned for product listings — link your WhatsApp so buyers DM straight through. R1,500 once-off + R450/month."},
]
SOCIAL_OFFER = "R1,500 once-off + R450/month (hosting, updates, local SEO)"
SOCIAL_NICHE = "Johannesburg salons, barbers, spas & local services"


def _twitter(a):
    return (f"{a['hook']} SiteCraft SA builds local-ready sites for {SOCIAL_NICHE} "
            f"from {SOCIAL_OFFER}. DM to grab a spot. #Johannesburg #SmallBizSA")


def _instagram(a):
    return (f"{a['hook']}\n\n{a['body']}\n\n"
            f"📍 {SOCIAL_NICHE}\n💻 {SOCIAL_OFFER}\n\n"
            f"#Johannesburg #SalonOwner #SmallBusinessSA #WebDesign #LocalBiz")


def _tiktok(a):
    return (f"[HOOK] {a['hook']}\n[BEAT 1] {a['body']}\n"
            f"[BEAT 2] We build it in days, not weeks.\n"
            f"[BEAT 3] You keep your number, your brand, your clients.\n"
            f"[CTA] DM SiteCraft SA. {SOCIAL_OFFER}.")


def _youtube(a):
    return (f"{a['hook']} SiteCraft SA helps {SOCIAL_NICHE} get found on Google with a "
            f"local-ready site — {SOCIAL_OFFER}. Comment 'SITE' and we'll send a sample.")


def _reddit(a):
    return (f"Title: Local business without a website in Johannesburg salons?\n\n"
            f"{a['body']} We set these up from {SOCIAL_OFFER} — happy to answer "
            f"questions about what actually moves the needle locally.")


def stage_social_drafts(stamp, town):
    """Append platform-tailored post drafts to the daily queue. Always runs.

    IMPORTANT: caller must invoke this AFTER stage() (which opens the queue
    file with 'w' and would otherwise truncate these drafts). This function
    only appends ('a') and never creates/truncates the queue file itself.
    """
    qpath = os.path.join(OUT_DIR, f"queue_{stamp}.md")
    lines = ["", "## Social drafts (SureThing-style auto-gen — stage-only, review before posting)", ""]
    for i, a in enumerate(SOCIAL_ANGLES, 1):
        lines.append(f"### Angle {i}: {a['topic']}")
        lines.append("**Twitter/X**")
        lines.append("```\n" + _twitter(a) + "\n```")
        lines.append("**Instagram (caption + hashtags)**")
        lines.append("```\n" + _instagram(a) + "\n```")
        lines.append("**TikTok (short-video script)**")
        lines.append("```\n" + _tiktok(a) + "\n```")
        lines.append("**YouTube (community post)**")
        lines.append("```\n" + _youtube(a) + "\n```")
        lines.append("**Reddit (value post)**")
        lines.append("```\n" + _reddit(a) + "\n```")
        lines.append("")
    # also append to the post-ready caption file
    capath = os.path.join(OUT_DIR, "caption_post_ready.txt")
    with open(capath, "a", encoding="utf-8") as f:
        f.write(f"\n# {stamp} social drafts\n")
        for a in SOCIAL_ANGLES:
            f.write(_instagram(a) + "\n")
    # Queue file was created by stage() (leads) or by main() (0 leads) BEFORE
    # this runs. If somehow absent, create a minimal header so the append works.
    if not os.path.exists(qpath):
        with open(qpath, "w", encoding="utf-8") as f:
            f.write(f"# SiteCraft queue {stamp}\n")
    with open(qpath, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return qpath, capath


def main():
    stamp = datetime.date.today().isoformat()
    town = town_for_today()
    print(f"=== SiteCraft daily pipeline {stamp} | town: {town} ===")

    # 1) Manual leads first (priority, never throttled)
    manual, manual_entries = load_manual_leads()
    # 2) Free-search leads (throttle-prone)
    auto, err = find_leads(town, CAT)
    if err:
        print(f"LEAD-GEN ERROR (auto): {err}")
    leads = manual + auto
    # dedupe by business name (case-insensitive)
    seen, deduped = set(), []
    for l in leads:
        key = l["business"].lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(l)
    leads = deduped[:6]  # cap daily volume

    print(f"Manual: {len(manual)} | Auto: {len(auto)} | Total staged: {len(leads)}")
    if not leads:
        # 0-lead path: create the queue file so social drafts can append to it
        qpath0 = os.path.join(OUT_DIR, f"queue_{stamp}.md")
        if not os.path.exists(qpath0):
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(qpath0, "w", encoding="utf-8") as f:
                f.write(f"# SiteCraft queue {stamp}\n")
        print("No leads this run (DDG + Bing both empty AND no manual inbox). Social drafts still staged below.")
    else:
        qpath, capath, sbpath, staged = stage(leads, town, stamp)
        # archive manual entries so they aren't re-run
        archive_manual_leads(manual_entries)
        print(f"STAGED: {staged} leads")
        print(f"Queue:    {qpath}")
        print(f"Captions: {capath}")
        print(f"Sendblock:{sbpath}")
        print("NOTE: stage-only. Thabang sends from his own WhatsApp. Never auto-sent.")
        if manual:
            print(f"Manual leads archived to leads_inbox_done.json ({len(manual)}).")

    # 0) SureThing-style social drafts — ALWAYS run LAST (appends after stage(),
    #    which opens the queue file with 'w' and would otherwise truncate it).
    sq, sc = stage_social_drafts(stamp, town)
    print(f"Social drafts staged: {sq}")
    print("=== pipeline complete ===")


if __name__ == "__main__":
    main()
