# Lead Finder — Setup Guide (Windows)

Lead Finder একটি ওয়েবসাইট। এখানে niche আর location লিখে Google Maps থেকে business-এর তালিকা আনা হয়। প্রতিটা business-এর website থেকে email খোঁজা হয়, সেটা যাচাই (verify) করা হয়, duplicate বাদ যায়, আর সব database-এ জমা থাকে। এরপর score ও Cold / Warm / Hot দিয়ে filter করা যায়।

এই গাইডে কোনো programming লাগবে না। শুধু কয়েকটা account খুলবেন, কিছু key copy-paste করবেন, আর একটা file upload করবেন। সব মিলিয়ে প্রায় ১–২ ঘণ্টা লাগবে।

> **নিরাপত্তার নিয়ম:** কোনো key, password বা database link কাউকে পাঠাবেন না, chat-এও না। এগুলো শুধু Railway-র "Variables"-এ বসবে।

---

## যা যা লাগবে

| Account | কাজ | খরচ |
|---|---|---|
| [GitHub](https://github.com) | Code রাখার জায়গা | Free |
| [GitHub Desktop](https://desktop.github.com) (Windows app) | Code upload করার সহজ উপায় | Free |
| [Supabase](https://supabase.com) | Database ও login | শুরুতে free plan |
| [Railway](https://railway.com) | ওয়েবসাইট চালু রাখা | ছোট মাসিক খরচ (pricing page দেখুন) |
| [Outscraper](https://outscraper.com) | Google Maps-এর তালিকা | ব্যবহার অনুযায়ী |
| [ZeroBounce](https://www.zerobounce.net) | Email আসলেই চালু কি না যাচাই | ব্যবহার অনুযায়ী (প্রতি email ১ credit) |
| [Hunter](https://hunter.io) (ঐচ্ছিক) | Website-এ email না পেলে খোঁজা | Free plan আছে |

সঠিক দাম প্রতিটা service-এর pricing page-এ দেখে নিন, কারণ এগুলো বদলায়।

একটা Notepad file খুলে রাখুন। নিচের ধাপগুলোতে যে key পাবেন, সাময়িকভাবে সেখানে লিখে রাখবেন। কাজ শেষে file-টা মুছে দেবেন।

---

## ধাপ ১ — Supabase project তৈরি

1. supabase.com-এ sign up করে **New project** চাপুন।
2. নাম দিন `lead-finder`। একটা শক্ত **Database password** দিন এবং Notepad-এ লিখে রাখুন।
3. Region: আপনার client যেখানে, তার কাছাকাছি বেছে নিন (US client হলে US East)।
4. Project তৈরি হতে ১–২ মিনিট লাগবে।

## ধাপ ২ — Database তৈরি (একবারই)

1. বাঁ দিকের menu থেকে **SQL Editor** খুলুন, তারপর **New query**।
2. এই project-এর `supabase/setup.sql` file-টা Notepad দিয়ে খুলুন। সব লেখা select করে (Ctrl+A) copy করুন (Ctrl+C)।
3. SQL Editor-এ paste করে (Ctrl+V) **Run** চাপুন।
4. নিচে "Success. No rows returned" দেখালে কাজ হয়ে গেছে।

এই ধাপে সব table তৈরি হয়, আর security নিয়ম (RLS) চালু হয়, যাতে এক client আরেক client-এর data দেখতে না পায়।

## ধাপ ৩ — Login-এর setting

1. **Authentication** menu-তে যান।
2. Settings / Sign In অংশে **"Allow new users to sign up"** বন্ধ (off) করুন। এতে বাইরের কেউ নিজে থেকে account খুলতে পারবে না; শুধু আপনি যাদের invite করবেন তারাই ঢুকতে পারবে। (Supabase-এর menu-র নাম একটু ভিন্ন হতে পারে।)
3. **Authentication → Users → Add user → Create new user** খুলুন। নিজের email আর একটা password দিন, **Auto Confirm User** টিক দিন, তারপর Create চাপুন।

## ধাপ ৪ — Supabase থেকে চারটা জিনিস copy

1. **Project Settings → API Keys** খুলুন:
   - **Publishable key** (`sb_publishable_…` দিয়ে শুরু; পুরনো project-এ নাম "anon") → এটা `SUPABASE_PUBLISHABLE_KEY`
   - **Secret key** (`sb_secret_…`; পুরনো project-এ "service_role") → এটা `SUPABASE_SECRET_KEY`। **এটা সবচেয়ে গোপন key।**
2. Project URL (যেমন `https://abcd1234.supabase.co`) → এটা `SUPABASE_URL`
3. উপরের **Connect** button চাপুন → **Session pooler**-এর URI copy করুন। এর ভেতরের `[YOUR-PASSWORD]` অংশের জায়গায় ধাপ ১-এর database password বসান → এটা `DATABASE_URL`

## ধাপ ৫ — অন্য service-গুলোর key

- **Outscraper:** account খুলে Profile → API key copy করুন → `OUTSCRAPER_API_KEY`। শুরুতে কিছু balance যোগ করতে হতে পারে।
- **ZeroBounce:** account খুলে API → API key → `ZEROBOUNCE_API_KEY`। ১০০ lead-এর জন্য প্রায় ১০০–১৫০ credit লাগে।
- **Hunter** (ঐচ্ছিক): Dashboard → API → `HUNTER_API_KEY`

## ধাপ ৬ — Code GitHub-এ তোলা

1. GitHub-এ sign up করুন। তারপর GitHub Desktop install করে সেই account দিয়ে login করুন।
2. আমার দেওয়া `leadfinder.zip` file-টা extract করুন (right-click → Extract All)।
3. GitHub Desktop-এ **File → Add local repository** → extract করা `leadfinder` folder বেছে নিন। জিজ্ঞেস করলে **create a repository** চাপুন।
4. **Publish repository** চাপুন। **"Keep this code private" অবশ্যই টিক দেওয়া রাখবেন।**

## ধাপ ৭ — Railway-তে চালু করা

1. railway.com-এ GitHub দিয়ে login করুন।
2. **New Project → Deploy from GitHub repo** → `leadfinder` repo বেছে নিন। Railway নিজে থেকেই বানানো শুরু করবে।
3. Service-টা খুলে **Settings → Networking → Generate Domain** চাপুন। একটা ঠিকানা পাবেন, যেমন `https://leadfinder-production.up.railway.app`। এটা `PUBLIC_BASE_URL`।
4. **Variables → Raw Editor** খুলুন। এই project-এর `.env.example` file-এর লেখা paste করুন, আর ফাঁকা জায়গাগুলো Notepad থেকে পূরণ করুন:
   - `BOOTSTRAP_ADMIN_EMAIL` = ধাপ ৩-এ যে email দিয়েছেন সেটা
   - বাকি key-গুলো আগের ধাপ থেকে
5. **Update Variables** চাপুন। Railway নিজে থেকে আবার চালু হবে (২–৩ মিনিট)।
6. Supabase-এ ফিরে **Authentication → URL Configuration** খুলুন। **Site URL**-এ আপনার Railway ঠিকানা দিন, আর **Redirect URLs**-এ একই ঠিকানা যোগ করুন। এতে invite ও password-reset email-এর link সঠিক জায়গায় নিয়ে যাবে।

**যাচাই:** browser-এ `আপনার-ঠিকানা/api/health` খুলুন। `"ok": true` দেখালে সব ঠিক আছে। কিছু না মিললে কোন setting বাকি আছে সেটা ওখানেই লেখা থাকবে। মূল ঠিকানা খুললেও একই তালিকা দেখাবে।

## ধাপ ৮ — প্রথম login

1. Railway ঠিকানাটা খুলে ধাপ ৩-এর email ও password দিয়ে sign in করুন।
2. প্রথমবার login করলে **"Internal"** নামে আপনার নিজের workspace নিজে থেকেই তৈরি হবে, আর আপনি Admin হবেন।

## ধাপ ৯ — প্রথম ১০০ lead

1. **Niche:** `Dental Clinics`, **Location:** `New York` লিখে **Find Leads** চাপুন।
2. উপরে অগ্রগতি দেখা যাবে: কয়টা নতুন lead, কয়টা জায়গা দেখা হলো, কয়টা duplicate, কয়টা email পাওয়া গেল। ১০০টা lead-এ সাধারণত ১০–২০ মিনিট লাগে, কারণ প্রতিটা website পড়া ও verify করা হয়।
3. শেষ হলে **Report** খুলুন। সেখানে আলাদা করে লেখা থাকবে:
   - কয়টা নতুন lead store হলো, আর কয়টা বন্ধ, অপ্রাসঙ্গিক বা duplicate বলে বাদ গেল
   - কয়টায় verified email আছে
   - কয়টায় website আছে কিন্তু কোনো email প্রকাশ করা নেই, আর কয়টার website-ই নেই
   - Verification failure: invalid, catch-all, unknown
   - কত ZeroBounce credit খরচ হলো

**কোনো email অনুমান করে বানানো হয় না।** প্রতিটা email হয় website-এ, নয় Hunter বা Google Maps-এ সত্যিই পাওয়া গেছে। কোথা থেকে পাওয়া গেছে, সেটা lead-এ click করলে দেখা যায়।

## Client যোগ করা

1. **Settings → Workspace → New client workspace**-এ client-এর নাম দিয়ে তৈরি করুন।
2. উপরের workspace তালিকা থেকে নতুন workspace-এ যান।
3. **Settings → Team**-এ client-এর email দিয়ে **Client** role-এ invite করুন। তিনি email পাবেন, password ঠিক করবেন, আর শুধু নিজের workspace-এর lead দেখতে ও CSV download করতে পারবেন।

## Instantly / Smartlead সংযোগ (পরে)

1. **Settings → Email platform webhooks**-এ platform বেছে **Create webhook URL** চাপুন।
2. যে URL দেখাবে সেটা copy করুন। **এটা মাত্র একবার দেখানো হয়।**
3. Instantly বা Smartlead-এর webhook setting-এ সেই URL paste করুন।

এরপর reply, click, bounce ও unsubscribe নিজে থেকেই আসবে আর lead-এর score ও Cold/Warm/Hot বদলাবে। Email open গোনা হয় না, কারণ Apple Mail-এর privacy feature-এর জন্য open-এর তথ্য নির্ভরযোগ্য নয়। Unsubscribe, bounce বা spam complaint এলে সেই email নিজে থেকেই do-not-contact তালিকায় চলে যায়।

## সমস্যা হলে

| যা দেখছেন | কী করবেন |
|---|---|
| "Lead Finder needs a few settings" পাতা | তালিকায় যে setting বাকি, সেটা Railway Variables-এ যোগ করুন |
| "Cannot connect to the database" | `DATABASE_URL`-এ Session pooler-এর link আর সঠিক password আছে কি না দেখুন |
| "Database tables are missing" | ধাপ ২ আবার করুন |
| Login-এ "Wrong e-mail or password" | Supabase → Users-এ user আছে আর Auto Confirm করা কি না দেখুন |
| Login হয় কিন্তু "No workspace yet" | `BOOTSTRAP_ADMIN_EMAIL` আপনার login email-এর সাথে হুবহু মিলছে কি না দেখুন |
| Search-এ "source is not set up" | `OUTSCRAPER_API_KEY` দিন |
| Invite email যায় না | Supabase-এর built-in email ঘণ্টায় অল্প কয়েকটা পাঠায়। বেশি লাগলে Supabase → Authentication → SMTP-তে নিজের email service যোগ করুন |
| Search "Failed" দেখায় | Report-এর লেখা পড়ুন। সাধারণত Outscraper balance শেষ বা key ভুল |

Railway-তে **Deployments → View logs**-এ বিস্তারিত log দেখা যায়। log-এ email address আংশিক ঢাকা থাকে।

---

## For developers

- Architecture, schema and data flow: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- Tests (needs a Postgres 15+ you can create databases on):
  `cd backend && TEST_PG_DSN=postgresql://postgres@127.0.0.1:5432/postgres python -m unittest discover -s tests -t .`
- Rebuild the dashboard after editing `web/src`: `npm i -g typescript && web/build.sh`
- Local demo with fake providers and a fake Supabase Auth: `cd backend && python -m tests.devserver` → http://127.0.0.1:8800 (`admin@agency.com`, any password)
- CLI: `python -m leadfinder.cli check` · `python -m leadfinder.cli search --workspace <slug> --niche "Dental Clinics" --location "New York" --limit 100`
