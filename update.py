#!/usr/bin/env python3
"""Refreshes jobs.json from Alljobs by Teletalk, the public government job portal.

Runs on GitHub Actions, standard library only. The portal gives the post, vacancies, dates,
apply link and circular PDF, but not grade, salary or qualification: those are filled in from
the usual grade of the post's name and marked "est", so the page shows them as "usually".
Hand-checked circulars already in jobs.json are kept and win over the portal's copy.
"""
import json, re, sys, time, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

SITE = "https://alljobs.teletalk.com.bd"
API = SITE + "/api/v1/govt-jobs"
OUT = Path(__file__).resolve().parent / "jobs.json"
DHAKA = timezone(timedelta(hours=6))
KEEP_DAYS = 45  # how long an expired circular stays, for people who saved it

SCALE = {9: "44,000–1,05,900", 10: "32,000–77,300", 11: "25,000–60,500", 12: "24,300–58,700",
         13: "24,000–58,000", 14: "23,500–56,800", 15: "22,800–55,200", 16: "21,900–52,900"}
LOW = (r"সহায়ক|এম\.?এল\.?এস\.?এস|প্রহরী|গার্ড|পরিচ্ছন্ন|সুইপার|মালী|বার্তা বাহক|দপ্তরী|প্যাকার|রানার|মেইল ক্যারিয়ার|"
       r"পোস্টম্যান|স্ট্যাম্প ভেন্ডার|খালাসী|বাবুর্চি|এটেনডেন্ট|এ্যাটেনডেন্ট|পরিচারক|চেইনম্যান|কনস্টেবল|সিপাই|লস্কর|গ্রীজার|ভান্ডারী|তোপাষ|সার্ভিসম্যান")
# post name -> (usual grade or None, fit). First match wins.
RULES = [
    (r"সাঁট.?লিপি", 13, "no"), (r"সাঁট", 14, "no"), (r"হিসাব সহকারী", 16, "no"),
    (r"ডাটা এন্ট্রি", 16, "now"), (r"(অফিস|নিম্নমান) সহকারী.*(মুদ্রাক্ষরিক|টাইপি)", 16, "now"),
    (r"^\W*কম্পিউটার মুদ্রাক্ষরিক", 16, "now"),
    (r"সার্টিফিকেট সহকারী|সায়রাত|বেঞ্চ সহকারী|কপিস্ট|পেশকার|নাজির", 16, "now"),
    (r"(পোস্টাল|মেইল) অপারেটর", 15, "now"), (r"কম্পিউটার\s+অপারেটর", 13, "no"),
    (r"প্রধান সহকারী", 13, "grad"), (r"উচ্চমান সহকারী", 14, "grad"),
    (r"সমাজকর্মী", 14, "grad"), (r"সমাজসেবা (অফিসার|কর্মকর্তা)|প্রবেশন অফিসার", None, "grad"),
    (r"ইউনিয়ন পরিষদ প্রশাসনিক|সহকারী পরিদর্শক", None, "grad"), (r"প্রশাসনিক কর্মকর্তা", 10, "grad"),
    (r"গাড়[িী]\s?চালক|ড্রাইভার", 16, "no"), (r"ক্যাশিয়ার|হিসাবরক্ষক", 14, "no"),
    (r"প্রভাষক|সহকারী প্রকৌশলী|মেডিকেল অফিসার", 9, "no"),
]
COMPANY = r"লিমিটেড|পিএলসি|কোম্পানি|limited|\bplc\b|company"
DISTRICT = r"জেলা|সিভিল সার্জন|পুলিশ সুপার|রেঞ্জ|\bdc office|distric|deputy commissioner"
LOCAL = "সাধারণত নির্দিষ্ট জেলার স্থায়ী বাসিন্দারা আবেদন করতে পারেন, বিজ্ঞপ্তি দেখে নিন"


def norm(s):
    # the portal mixes composed and split forms of য়, ড়, ঢ়
    s = str(s or "").replace("\u09df", "\u09af\u09bc").replace("\u09dc", "\u09a1\u09bc").replace("\u09dd", "\u09a2\u09bc")
    return re.sub(r"\s+", " ", s).strip()


def get(url):
    for i in range(4):
        try:
            q = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (personal job list)", "Accept": "application/json", "Referer": SITE + "/jobs/government"})
            with urllib.request.urlopen(q, timeout=45) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            err = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"{url}: {err}")


def when(v):
    """Portal date -> Dhaka 'YYYY-MM-DDTHH:MM', or only the date if it gives no time."""
    if not v:
        return ""
    s = str(v)
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s[:10] if re.match(r"\d{4}-\d\d-\d\d", s) else ""
    if (d.hour, d.minute) == (0, 0):
        return d.date().isoformat()
    if d.tzinfo:
        d = d.astimezone(DHAKA)
    return d.strftime("%Y-%m-%dT%H:%M")


def digits(v):
    s = re.sub(r"\D", "", str(v or ""))
    return int(s) if s else 0


def fetch():
    ids, page, seen = [], 1, 0
    while page <= 40:
        d = get(f"{API}/org-list?page={page}&limit=50")
        orgs = d.get("govtOrgJobs") or []
        seen += len(orgs)
        ids += [j["id"] for o in orgs for j in (o.get("govt_jobs") or []) if j.get("id")]
        if not orgs or seen >= (d.get("count") or 0):
            break
        page += 1
    ids = list(dict.fromkeys(ids))
    rows, bad = [], 0
    for i in ids:
        try:
            x = get(f"{API}/public-details?id={i}").get("details") or {}
        except RuntimeError as e:
            bad += 1
            print("skip", e, file=sys.stderr)
            continue
        o = x.get("job_utilities_govtorganization") or {}
        adv = x.get("advertisement_file")
        lo, hi = digits(x.get("min_age")), digits(x.get("max_age"))
        rows.append(dict(id=i, title=x.get("job_title_bn") or x.get("job_title"), org=o.get("name_bn") or o.get("name"),
                         start=when(x.get("published_date")), end=when(x.get("deadline_date")), n=digits(x.get("vacancy")),
                         age=f"{lo}–{hi} বছর" if lo and hi else "", link=x.get("application_site"), pdf=f"{SITE}/media/{adv}" if adv else ""))
        time.sleep(0.15)
    if not rows or bad > len(ids) / 4:
        raise SystemExit(f"portal gave {len(rows)} of {len(ids)} posts: jobs.json left as it was")
    return rows


def post(r, company):
    name = norm(r["title"])
    name = re.sub(r"^[(\[](.*)[)\]]$", r"\1", name)
    p = dict(id=f"t{r['id']}", name=name, dept="", g=0, n=r["n"], qual="", sal="", fee="", fit="no", est=True, pdf=r["pdf"])
    for pat, g, fit in RULES:
        if re.search(norm(pat), name):
            p["fit"] = fit
            if g and not company:
                p["g"], p["sal"] = g, SCALE[g] + " টাকা"
            break
    return p


def host(u):
    return re.sub(r"^www\.", "", urlparse(str(u or "")).hostname or "")


def build(rows, old, now):
    today = now.strftime("%Y-%m-%d")
    limit = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    kept = [c for c in old.get("circulars", []) if (c.get("end") or "9")[:10] >= limit]
    hand = [c for c in kept if not c.get("auto")]
    prev = {c["id"]: c for c in kept if c.get("auto")}
    covered = {(host(c["link"]), c["end"][:10]) for c in hand}
    groups = {}
    for r in rows:
        h = host(r["link"])
        if h and r["end"] and r["end"][:10] >= today and (h, r["end"][:10]) not in covered and not re.search(norm(LOW), norm(r["title"])):
            groups.setdefault((h, r["end"][:10]), []).append(r)
    fresh = {}
    for (h, end), rs in groups.items():
        org, cid = norm(rs[0]["org"]) or h, f"t-{h.split('.')[0]}-{end}"
        was = prev.get(cid)
        fresh[cid] = dict(id=cid, org=org, start=min(r["start"] for r in rs), end=max(r["end"] for r in rs),
                          link=re.sub(r"^http:", "https:", rs[0]["link"].strip()), age=Counter(r["age"] for r in rs).most_common(1)[0][0],
                          note=LOCAL if re.search(norm(DISTRICT), org, re.I) else "", src=SITE + "/jobs/government",
                          added=was.get("added", "") if was else (today if old.get("auto_ready") else ""), auto=True,
                          posts=[post(r, re.search(norm(COMPANY), org, re.I)) for r in rs])
    # a circular the portal stopped listing stays only once it has expired
    gone = [c for i, c in prev.items() if i not in fresh and c["end"][:10] < today]
    return {"updated": now.strftime("%Y-%m-%dT%H:%M"), "auto_ready": True, "circulars": hand + gone + list(fresh.values())}


def save(d):
    OUT.write_text('{"updated":%s,"auto_ready":true,\n"circulars":[\n' % json.dumps(d["updated"]) +
                   ",\n".join(json.dumps(c, ensure_ascii=False) for c in d["circulars"]) + "\n]}\n", encoding="utf-8")


if __name__ == "__main__":
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    new = build(fetch(), old, datetime.now(DHAKA))
    save(new)
    print(len(new["circulars"]), "circulars,", sum(len(c["posts"]) for c in new["circulars"]), "posts")
