"use strict";

(() => {
  const HOST = "www.cvkeskus.ee";
  const BASE = `https://${HOST}`;
  const LISTING_URL = /^https:\/\/www\.cvkeskus\.ee\/[a-z0-9-]+-[0-9]{7}$/;
  const WORD = "\\p{L}\\p{N}_";
  const TEST_COUNT = 280;
  const LOW_TEXT_BULLETS = 3;
  const CARD_MAX_TAGS = 4;
  const BULLET_PREVIEW_COUNT = 6;

  const SECTORS = ["all", "it", "hospitality", "service_sales", "logistics_industry", "office_finance"];
  const SECTOR_LABELS = {
    all: "sectorAll",
    it: "sectorIt",
    hospitality: "sectorHospitality",
    service_sales: "sectorServiceSales",
    logistics_industry: "sectorLogisticsIndustry",
    office_finance: "sectorOfficeFinance",
  };
  // Every job.category is a key of job_radar.CATEGORIES (the MCP tools' `category` argument).
  const CATEGORIES = [
    "it", "assisteerimine", "muuk", "logistika", "toitlustus", "turism", "klienditeenindus", "ehitus",
    "tootmine", "mehaanika", "elektroonika", "energeetika", "finants", "pangandus", "turundus", "meedia",
    "personal", "haridus", "tervishoid", "oigus", "turva", "kultuur", "pollumajandus",
  ];

  // Estonian skill lists; presets with plain-language words have English equivalents that hit the same bilingual
  // alias groups. International technology names are identical in both.
  const PRESETS = {
    ai: ["AI", "agent", "MCP", "API", "töövoog", "automatiseerimine", "Python", "LLM"],
    backend: ["Python", "Java", "SQL", "API", "Kafka", "AWS", "Docker", "CI/CD"],
    devops: ["Kubernetes", "Docker", "AWS", "Linux", "CI/CD", "Terraform", "turve"],
    fullstack: ["TypeScript", "React", "Node.js", "SQL", "API", "Git", "C#"],
    hospitality: ["baarmen", "kokteil", "teenindaja", "kassa", "vahetus"],
    kitchen: ["kokk", "köök", "menüü", "toitlustus", "hügieen"],
    sales: ["müük", "klienditeenindus", "CRM", "B2B", "nõustamine"],
    logistics: ["logistika", "ladu", "tõstuk", "autojuht", "komplekteerimine"],
    office: ["raamatupidamine", "finants", "Excel", "administreerimine", "turundus"],
  };
  const PRESETS_EN = {
    ai: ["AI", "agent", "MCP", "API", "workflow", "Automation", "Python", "LLM"],
    devops: ["Kubernetes", "Docker", "AWS", "Linux", "CI/CD", "Terraform", "security"],
    hospitality: ["bartender", "cocktail", "waiter", "cashier", "shift"],
    kitchen: ["chef", "kitchen", "menu", "catering", "hygiene"],
    sales: ["sales", "customer service", "CRM", "B2B", "consulting"],
    logistics: ["logistics", "warehouse", "forklift", "driver", "order picking"],
    office: ["accounting", "finance", "Excel", "administration", "marketing"],
  };
  const PRESET_SECTOR = {
    ai: "it",
    backend: "it",
    devops: "it",
    fullstack: "it",
    hospitality: "hospitality",
    kitchen: "hospitality",
    sales: "service_sales",
    logistics: "logistics_industry",
    office: "office_finance",
  };
  const PRESET_LABELS = {
    ai: "presetAi",
    backend: "presetBackend",
    devops: "presetDevops",
    fullstack: "presetFullstack",
    hospitality: "presetHospitality",
    kitchen: "presetKitchen",
    sales: "presetSales",
    logistics: "presetLogistics",
    office: "presetOffice",
  };

  function presetKeywords(key, lang) {
    return [...((lang === "en" && PRESETS_EN[key]) || PRESETS[key] || [])];
  }

  function presetsInSector(sector) {
    return Object.keys(PRESETS).filter((key) => sector === "all" || PRESET_SECTOR[key] === sector);
  }

  const ACRONYMS = new Set([
    "AI", "IT", "ML", "MLAI", "LLM", "MCP", "API", "ERP", "SQL", "AWS", "GCP",
    "CI/CD", "C#", ".NET", "QA", "BI", "UI", "UX", "HR", "OÜ", "AS", "ERR", "B2B", "SaaS",
  ]);

  const GUARD_VECTORS = [
    { url: "https://evil.example.com/x-1234567", et: "Võõras domeen (SSRF)", en: "External host (SSRF)" },
    { url: "http://www.cvkeskus.ee/ai-arendaja-1066842", et: "HTTP allakäik", en: "HTTP downgrade" },
    { url: "https://www.cvkeskus.ee.evil.com/ai-arendaja-1066842", et: "Alamdomeeni pettus", en: "Subdomain spoof" },
    { url: "https://www.cvkeskus.ee@evil.com/ai-arendaja-1066842", et: "Userinfo möödahiil", en: "Userinfo bypass" },
    { url: "https://www.cvkeskus.ee:8443/ai-arendaja-1066842", et: "Mitte-standardne port", en: "Custom port" },
    { url: "https://www.cvkeskus.ee/../etc/passwd-1066842", et: "Kaustatee läbimine", en: "Path traversal" },
    { url: "https://www.cvkeskus.ee/ai-arendaja-1066842?redirect=https://evil.com", et: "Query suunamine", en: "Query redirect" },
  ];

  const JOB_FIELDS = [
    "url", "title", "company", "posted", "valid_through",
    "employment_type", "salary", "remote_possible", "bullet_points", "low_text",
  ];

  // Pure core logic — mirrored 1:1 with job_radar.py and cross-tested via Node in pytest.
  function escapeRegex(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function normalizeKeywords(list) {
    const seen = new Set();
    const out = [];
    for (const raw of list || []) {
      const kw = String(raw).trim();
      if (!kw) continue;
      const key = kw.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        out.push(kw);
      }
    }
    return out;
  }

  function splitSkillsInput(text) {
    return normalizeKeywords(
      String(text || "")
        .split(/[\n,;•·]+/)
        .map((s) => s.trim().replace(/^[-*]\s*/, "").trim())
    );
  }

  const EXACT_TECH_VOWEL = new Set(["java", "scala"]);
  const EXACT_TECH_CONSONANT = new Set(["react", "rest", "redis", "rust", "swift"]);
  const ET_VOWEL_SUFFIX = "(?:s|t|ga|le|st|ni|na|ta|ks|l|lt|d)?";
  const ET_CONSONANT_SUFFIX = "(?:[ie](?:s|t|ga|le|st|ni|na|ta|ks|l|lt|d)?)?";
  // Bilingual ET<->EN skill groups: [keywords that select the group, stems searched for any of them].
  // Mirrored with job_radar.py.
  const ALIAS_GROUPS = [
    [["ai", "tehisaru", "tehisintellekt"], ["ai", "tehisaru", "tehisintellekt"]],
    [["architect", "arhitekt"], ["architect", "arhitekt"]],
    [["automation", "automated", "automate", "automatiseerimine", "automat"], ["automat"]],
    [["workflow", "töövoog", "töövood"], ["workflow", "töövoo"]],
    [["developer", "arendaja"], ["developer", "arendaja"]],
    [["integration", "integrat", "liidestus", "liidestamine"], ["integrat", "liidestus", "liidestam"]],
    [["database", "andmebaas"], ["database", "andmebaas"]],
    // Non-IT sectors. "bar" is deliberately not aliased: "raise the bar" must never match a bartender search.
    // "server" is deliberately not a waiter keyword either: it would hijack the IT keyword "server".
    [
      ["barman", "bartender", "baarmen", "baaridaam", "baariteenindaja"],
      ["barman", "bartender", "baarmen", "baaridaam", "baariteenind"],
    ],
    [["cocktail", "cocktails", "coctail", "coctails", "kokteil", "kokteilid"], ["cocktail", "coctail", "kokteil"]],
    [
      ["waiter", "waitress", "kelner", "ettekandja", "teenindaja"],
      ["waiter", "waitress", "kelner", "ettekan", "teenindaj"],
    ],
    [["chef", "cook", "kokk", "peakokk"], ["chef", "cook", "kokk", "peakokk"]],
    [["hospitality", "catering", "toitlustus", "hotellindus"], ["hospitality", "catering", "toitlust", "hotell"]],
    [["sales", "müük", "müügijuht"], ["sales", "müügi", "müük"]],
    [
      ["warehouse", "logistics", "ladu", "laotöö", "logistika"],
      ["warehouse", "logistic", "ladu", "laotöö", "logistika"],
    ],
    [["driver", "autojuht", "kuller"], ["driver", "autojuht", "kuller"]],
    [
      ["customer support", "customer service", "klienditugi", "klienditeenindus"],
      ["customer support", "customer service", "klienditug", "klienditeenind"],
    ],
    // English equivalents of the non-IT presets, so EN-mode presets also hit Estonian ads.
    [["kitchen", "köök"], ["kitchen", "köök", "köögi", "kööki"]],
    [["menu", "menüü"], ["menu", "menüü"]],
    [["hygiene", "hügieen"], ["hygiene", "hügieen"]],
    [["cashier", "kassa", "kassapidaja"], ["cashier", "kassa", "kassapidaja"]],
    [["shift", "vahetus"], ["shift", "vahetus"]],
    [["consulting", "nõustamine"], ["consulting", "nõustamine"]],
    [["forklift", "tõstuk"], ["forklift", "tõstuk"]],
    [["order picking", "komplekteerimine"], ["order picking", "picking", "komplekteerim"]],
    // Office & finance preset.
    [["accounting", "raamatupidamine", "raamatupidaja"], ["accounting", "raamatupidam", "raamatupidaj"]],
    [["finance", "finants"], ["finance", "finants"]],
    [["administration", "administreerimine", "assistent"], ["administrat", "administreerim", "assistent"]],
    [["marketing", "turundus"], ["marketing", "turundus"]],
    // IT security. Never a bare "turv" or "turva" stem: it would match "turvas" (peat).
    [
      ["security", "turve", "turvalisus"],
      [
        "security", "cybersecurity", "turve", "turbe", "turvalisus", "küberturve", "küberturbe",
        "küberturvalisus", "infoturve", "infoturbe", "infoturvalisus",
      ],
    ],
  ];
  const STEM_ALIASES = new Map(
    ALIAS_GROUPS.flatMap(([keywords, stems]) => keywords.map((k) => [k, stems]))
  );

  // The trailing [WORD]* on long stems makes highlights cover the whole inflected word.
  function stemPattern(word) {
    const escaped = escapeRegex(word).replace(/ /g, "\\s+");
    let pattern = `(?<![${WORD}])${escaped}`;
    if (new RegExp(`[^${WORD}\\s-]`, "u").test(word)) {
      pattern += `(?![${WORD}])`;
    } else if ([...word].length <= 2) {
      pattern += `(?![${WORD}#+])`;
    } else if ([...word].length === 3) {
      pattern += `s?(?![${WORD}#+])`;
    } else if (EXACT_TECH_VOWEL.has(word)) {
      pattern += `${ET_VOWEL_SUFFIX}(?![${WORD}])`;
    } else if (EXACT_TECH_CONSONANT.has(word)) {
      pattern += `${ET_CONSONANT_SUFFIX}(?![${WORD}])`;
    } else {
      pattern += `[${WORD}]*`;
    }
    return pattern;
  }

  function buildKeywordRegex(keyword, flags = "u") {
    const word = String(keyword).toLowerCase().trim().replace(/\s+/g, " ");
    if (!word) return null;
    const stems = STEM_ALIASES.get(word) || [word];
    return new RegExp(stems.map(stemPattern).join("|"), flags);
  }

  function containsKeyword(haystack, keyword) {
    const rx = buildKeywordRegex(keyword);
    return rx ? rx.test(haystack) : false;
  }

  function roundHalfEven(x) {
    const r = Math.round(x);
    return r - x === 0.5 && r % 2 !== 0 ? r - 1 : r;
  }

  function scoreText(text, profileKeywords) {
    const uniqueKw = normalizeKeywords(profileKeywords);
    const haystack = String(text || "").replace(/\s+/g, " ").toLowerCase();
    const hits = uniqueKw.filter((k) => containsKeyword(haystack, k));
    const misses = uniqueKw.filter((k) => !hits.includes(k));
    const score = roundHalfEven((100 * hits.length) / Math.max(uniqueKw.length, 1));
    return { score, hits, misses, total: uniqueKw.length };
  }

  function scoreJob(job, profileKeywords) {
    const combined = [job.title, ...(job.bullet_points || [])].join(" ");
    const { score, hits, misses } = scoreText(combined, profileKeywords);
    const low_text = (job.bullet_points || []).length < LOW_TEXT_BULLETS;
    return { url: job.url, title: job.title, company: job.company, score, hits, misses, low_text };
  }

  // Translated fields exist for the language opposite the ad's own: title_en/bullet_points_en for Estonian ads
  // (shown in EN view) and title_et/bullet_points_et for English ads (shown in ET view).
  function displayJob(job, currentLang, showOriginal = false) {
    const suffix = currentLang === "en" ? "en" : currentLang === "et" ? "et" : null;
    const title = suffix && job ? job[`title_${suffix}`] : null;
    const bullets = suffix && job ? job[`bullet_points_${suffix}`] : null;
    const hasTranslation = Boolean(
      typeof title === "string" && title.trim() && Array.isArray(bullets) && bullets.length
    );
    if (hasTranslation && !showOriginal) {
      return {
        ...job,
        title,
        bullet_points: bullets,
        hasTranslation: true,
        showingTranslated: true,
      };
    }
    return {
      ...job,
      hasTranslation,
      showingTranslated: false,
    };
  }

  // Only recommends presets of the active sector (any sector when it is "all").
  function betterPreset(rawJob, currentScore, sector = "all", lang = "et") {
    const best = presetsInSector(sector)
      .map((key) => ({ key, score: scoreJob(rawJob, presetKeywords(key, lang)).score }))
      .sort((a, b) => b.score - a.score)[0];
    return best && best.score >= 50 && best.score - currentScore >= 25 ? best : null;
  }

  // Which keywords visibly match inside the text that is being displayed (translated or original).
  function hitsInText(text, keywords) {
    const haystack = String(text || "").replace(/\s+/g, " ").toLowerCase();
    return keywords.filter((k) => containsKeyword(haystack, k));
  }

  function isAllowlistedUrl(url) {
    if (typeof url !== "string" || !url || url.includes("\\")) return false;
    for (let i = 0; i < url.length; i++) {
      const code = url.charCodeAt(i);
      if (code <= 0x20 || code === 0x7f) return false;
    }
    let parsed;
    try {
      parsed = new URL(url);
    } catch (_) {
      return false;
    }
    if (parsed.protocol !== "https:" || parsed.host !== HOST) return false;
    if (parsed.username !== "" || parsed.password !== "") return false;
    if (!parsed.pathname.startsWith("/")) return false;
    let decodedPath;
    try {
      decodedPath = decodeURIComponent(parsed.pathname);
    } catch (_) {
      return false;
    }
    if (decodedPath.split("/").includes("..")) return false;
    // Also reject raw ".." segments before browser URL normalization collapses them.
    const rawPath = url.slice(BASE.length).split(/[?#]/, 1)[0];
    if (rawPath.split("/").includes("..")) return false;
    return true;
  }

  function formatCapsSegment(segment) {
    const letters = segment.match(/\p{L}/gu) || [];
    const upper = segment.match(/\p{Lu}/gu) || [];
    if (letters.length < 6 || upper.length / letters.length < 0.75) return segment;
    let firstWordDone = false;
    return segment.replace(/[\p{L}\p{N}#./+-]+/gu, (token) => {
      const up = token.toUpperCase();
      if (ACRONYMS.has(up)) {
        firstWordDone = true;
        return up;
      }
      if (token.includes("-") && token.split("-").some((p) => ACRONYMS.has(p.toUpperCase()))) {
        firstWordDone = true;
        return token
          .split("-")
          .map((p) => (ACRONYMS.has(p.toUpperCase()) ? p.toUpperCase() : p.toLowerCase()))
          .join("-");
      }
      const lower = token.toLowerCase();
      if (!firstWordDone && /\p{L}/u.test(lower)) {
        firstWordDone = true;
        return lower[0].toUpperCase() + lower.slice(1);
      }
      return lower;
    });
  }

  function formatDisplayTitle(title) {
    return String(title || "")
      .trim()
      .split(/(\s+[-–—]\s+)/)
      .map((part, i) => (i % 2 === 1 ? part : formatCapsSegment(part)))
      .join("");
  }

  const I18N = {
    et: {
      docTitle: "Job Radar — Eesti tööpakkumiste nutikas sobivusradar",
      docDesc: "Avatud lähtekoodiga read-only MCP server Eesti tööpakkumiste (IT, toitlustus, müük, logistika, kontor) otsimiseks, täpseks sobivushindamiseks ja SSRF-kaitseks.",
      ariaLang: "Keel",
      ariaKeyword: "Lisa oma oskus või kleebi nimekiri",
      ariaDetail: "Rolli ülevaade",
      ariaRemove: "Eemalda",
      ariaTabs: "Vaated",
      ariaSort: "Järjestus",
      ariaTrust: "Kvaliteedinäitajad",
      githubBtn: " kood",
      themeLight: "Hele",
      themeDark: "Tume",
      heroTitle: "Leia sobivaimad Eesti tööpakkumised sekunditega",
      heroSub: "Sisesta oma oskused ja võrdle neid kohe värskete cvkeskus.ee kuulutustega — IT-st toitlustuse, müügi, logistika ja kontorini — või ühenda avatud lähtekoodiga MCP-server oma AI-agendiga.",
      mTests: "automaattesti",
      mZeroVal: "0 LLM",
      mZero: "reeglipõhine skoor",
      mRate: "turvaline päringupiirang",
      mLicense: "Avatud lähtekood (MIT)",
      tabMatch: "Tööpakkumised",
      tabCustom: "Testi oma kuulutust",
      tabGuard: "Turvakaitse",
      tabArch: "AI-agendile (MCP)",
      tryProfile: "Vali roll:",
      presetAi: "AI & agendid",
      presetBackend: "Backend & pilv",
      presetDevops: "DevOps & turve",
      presetFullstack: "Full-stack & veeb",
      presetHospitality: "Baarmen & teenindus",
      presetKitchen: "Kokk & köök",
      presetSales: "Müük & klienditugi",
      presetLogistics: "Logistika & ladu",
      presetOffice: "Kontor & finants",
      ariaSector: "Valdkond",
      sectorAll: "Kõik valdkonnad",
      sectorIt: "IT & tarkvara",
      sectorHospitality: "Toitlustus & hotellindus",
      sectorServiceSales: "Teenindus & müük",
      sectorLogisticsIndustry: "Logistika & tootmine",
      sectorOfficeFinance: "Kontor & finants",
      hitsOriginalNote: "Mõned tabamused pärinevad originaalkeelsest tekstist, mida tõlkes ei näidata.",
      shareBtn: "Jaga profiili",
      shareCopied: "Link kopeeritud",
      clearBtn: "Tühjenda",
      resetBtn: "Algseis",
      addKw: "+ Lisa",
      kwPlaceholder: "Lisa oskus või kleebi nimekiri...",
      pasteHint: "Vihje: võid kleepida korraga terve oskuste nimekirja (nt Python, SQL, Docker, AWS).",
      remoteOnly: "Ainult kaugtöö",
      sortScore: "Sobivus %",
      sortPosted: "Uuemad ees",
      sortSalary: "Palgaga ees",
      matchCount: (shown, total) => `${shown} / ${total} kuulutust`,
      statusLoading: "Laen kuulutusi…",
      statusLive: (time, count) => `cvkeskus.ee · ${count} kuulutust · ${time}`,
      statusStale: "üle 48h vana",
      statusFile: "kohalik fail (file://)",
      statusError: "Hetktõmmist ei õnnestunud laadida",
      modeLiveNote: (time) => `Igapäevane värskendus · ${time} (Eesti aeg)`,
      remoteYes: "Kaugtöö",
      noSalary: "Palk märkimata",
      lowText: "Vähe teksti",
      lowTextHint: "Alla 3 loetud rea (sageli pilt või PDF) — kontrolli originaalkuulutust.",
      posted: "Lisatud",
      validThrough: "Kehtib kuni",
      expired: "Aegunud",
      noHits: "Kattuvaid oskusi pole",
      noJobs: "Selle filtriga kuulutusi pole.",
      subOverview: "Ülevaade",
      subWire: "MCP JSON",
      openAd: "Ava kuulutus CV Keskuses ↗",
      testInGuard: "Kontrolli linki →",
      lblHits: "Sobivad oskused",
      lblMisses: "Kuulutuses mainimata",
      lblBullets: "Peamised punktid",
      showAllBullets: (n) => `Näita kõiki ${n} punkti`,
      showLessBullets: "Näita vähem",
      translatedNote: "Tõlgitud inglise keelest",
      showingOriginalNote: "Kuvatakse ingliskeelne originaal",
      viewOriginal: "Vaata originaali",
      viewTranslated: "Kuva eesti keeles",
      fullMatch: "100% kattuvus",
      none: "Puudub",
      hintText: (name, score) => `Teine roll sobib paremini: „${name}“ annab sellele kuulutusele ${score}%.`,
      hintBtn: "Vaheta rolli",
      copyJson: "Kopeeri JSON",
      copyCmd: "Kopeeri",
      copied: "Kopeeritud",
      copyFailed: "Kopeerimine ebaõnnestus",
      customTitle: "Testi oma kuulutuse või CV tekstiga",
      customSampleBtn: "Laadi näide",
      customDesc: "Kleebi siia ükskõik milline töökuulutus (LinkedIn, CV.ee, CV Keskus) ja muuda oma oskusi. Skoor arvutatakse täpselt sama reeglipõhise loogikaga nagu Pythoni MCP serveris.",
      customSkillsLbl: "Sinu oskused (komaga eraldatud)",
      customTextLbl: "Kuulutuse tekst",
      customTextPlaceholder: "Kleebi siia töökuulutuse kirjeldus või nõuded...",
      customPrivacy: "100% sinu brauseris · midagi ei saadeta serverisse",
      customResultTitle: "Sobivustulemus",
      customMeta: (hits, total) => `${hits} / ${total} oskust leitud tekstist`,
      customPreviewLbl: "Esile tõstetud tabamused",
      customPreviewEmpty: "Kleebi vasakule kuulutuse tekst või vajuta „Laadi näide“.",
      customSampleText:
        "Otsime vanem-süsteemiarhitekti ja AI-töövoogude arendajat.\n\n" +
        "Sinu roll:\n" +
        "- Ehitad Pythonis ja TypeScriptis tootmisvalmis AI-agente ja read-only MCP servereid.\n" +
        "- Lood API integratsioonid ERP, SQL andmebaaside ja pilveteenuste vahele.\n" +
        "- Automatiseerid korduvad äriprotsessid (töövood + inimese kinnitusväravad) ning hoiad CI/CD testid rohelisena.\n\n" +
        "Kasuks tuleb: kogemus .NET (mitte ainult ASP.NET), C# (mitte C++) ja Dockeri keskkondadega.",
      guardTitle: "Domeenilukk ja SSRF-kaitse",
      guardDesc: "Iga AI-agendi saadetud URL kontrollitakse rangelt enne võrgupäringut: lubatud on ainult https://www.cvkeskus.ee, ilma portide, userinfo, reavahetuste ja kaustatee läbimiseta.",
      testUrl: "Testi",
      verdictOk: "LUBATUD — Turvaline päring lubatud domeenile",
      verdictBlock: "BLOKEERITUD — Tagastati puhas ToolError",
      mcpResp: "Tagastatud MCP vastus",
      vectorsTitle: "Ühe klõpsu ründetestid",
      vectorsDesc: "Samad ründemustrid on automaattestitud failis tests/test_job_radar.py (lisaks üks päris lubatud kuulutus):",
      guardVectorValid: "Lubatud päris kuulutus",
      guardNoSample: "Aadress läbib filtri. Seda kuulutust hetktõmmises pole (veebileht ise cvkeskus.ee-le päringuid ei tee).",
      gStep1: "1. Protokoll, host, port & userinfo",
      gStep1Ok: "https://www.cvkeskus.ee/ (puhas host)",
      gStep1Fail: "Peatatud enne võrguühendust",
      gStep2: "2. Range kuulutuse URL-i muster",
      gStep2Ok: "Sobib <slug>-<7 ASCII numbrit>",
      gStep2Trav: "Kaustatee läbimine keelatud",
      gStep2Query: "Päringuparameetrid keelatud",
      gStep2Fail: "Vale URL-i kuju",
      gStep3: "3. Suunamiste (redirect) kaitse",
      gStep3Ok: "Võõrale domeenile suunamine blokeeritud (max 3)",
      gStep3Fail: "Peatatud juba sisendfiltris",
      pass: "OK",
      block: "BLOKK",
      a1Step: "01 · Ainult lugemine",
      a1Title: "Turvaline read-only leping",
      a1Desc: "Kõik 4 MCP tööriista kannavad read_only_hint=True märget. Ainult GET-päringud — ei küpsiseid, sisselogimist ega isikuandmete saatmist.",
      a2Step: "02 · Domeenilukk",
      a2Title: "Range SSRF-kaitse",
      a2Desc: "urlsplit() kontrollib protokolli, täpset hosti, porte, userinfo'd ja kaustateed. Suunamised võõrale domeenile peatatakse enne ühenduse avamist.",
      a3Step: "03 · Reeglipõhine",
      a3Title: "Täpne koodipõhine skoor",
      a3Desc: "Java ei kattu JavaScriptiga, C ei kattu C#-ga, .NET ei kattu ASP.NET-ga ning täissõnad (nt automatiseerimine) püüavad kapoti all nii eesti kui inglise käänded nii Pythonis kui JS-is.",
      a4Step: "04 · Automaatika",
      a4Title: "Testid ja igapäevane uuendus",
      a4Desc: "Lõimekindel 1 req/s piirang, 15m vahemälu, 2 MB limiit, offline pytest + JS/Python pariteeditestid ja igapäevane tõrkekindel GitHub Actions uuendus.",
      installCodeTitle: "Käivita Claude Code'is (või lokaalselt)",
      installDesktopTitle: "Claude Desktop / Cursor MCP seadistus",
      footerLeft: "Autor: Hendri Mikita · MIT litsents · Andmed: igapäevane cvkeskus.ee hetktõmmis · Ei ole seotud cvkeskus.ee-ga",
    },
    en: {
      docTitle: "Job Radar — Smart Skill Matcher for Estonian Jobs",
      docDesc: "Open-source read-only MCP server that searches Estonian job ads (IT, hospitality, sales, logistics, office) on cvkeskus.ee, scores matches deterministically, and enforces strict SSRF protection.",
      ariaLang: "Language",
      ariaKeyword: "Add your skill or paste a list",
      ariaDetail: "Role overview",
      ariaRemove: "Remove",
      ariaTabs: "Views",
      ariaSort: "Sort order",
      ariaTrust: "Quality highlights",
      githubBtn: " Repo",
      themeLight: "Light",
      themeDark: "Dark",
      heroTitle: "Find Your Best-Fit Estonian Roles in Seconds",
      heroSub: "Enter your skills to score live Estonian roles from cvkeskus.ee instantly — from IT to hospitality, sales, logistics and office work — or connect the open-source MCP server to your AI agent.",
      mTests: "automated tests",
      mZeroVal: "0 LLM",
      mZero: "deterministic scoring",
      mRate: "polite rate cap",
      mLicense: "Open-source (MIT)",
      tabMatch: "Job Matches",
      tabCustom: "Test Your Own Ad",
      tabGuard: "Security Guard",
      tabArch: "For AI Agents (MCP)",
      tryProfile: "Choose role:",
      presetAi: "AI & Agents",
      presetBackend: "Backend & Cloud",
      presetDevops: "DevOps & Security",
      presetFullstack: "Full-Stack & Web",
      presetHospitality: "Bartender & Service",
      presetKitchen: "Chef & Kitchen",
      presetSales: "Sales & Support",
      presetLogistics: "Logistics & Warehouse",
      presetOffice: "Office & Finance",
      ariaSector: "Sector",
      sectorAll: "All sectors",
      sectorIt: "IT & Software",
      sectorHospitality: "Hospitality & Food",
      sectorServiceSales: "Service & Sales",
      sectorLogisticsIndustry: "Logistics & Industry",
      sectorOfficeFinance: "Office & Finance",
      hitsOriginalNote: "Some matches come from the original-language text, which the translation does not show.",
      shareBtn: "Share profile",
      shareCopied: "Link copied",
      clearBtn: "Clear",
      resetBtn: "Reset",
      addKw: "+ Add",
      kwPlaceholder: "Add a skill or paste a list...",
      pasteHint: "Tip: paste a whole skill list at once (e.g. Python, SQL, Docker, AWS).",
      remoteOnly: "Remote only",
      sortScore: "Best match",
      sortPosted: "Newest first",
      sortSalary: "Salary first",
      matchCount: (shown, total) => `${shown} / ${total} roles`,
      statusLoading: "Loading roles…",
      statusLive: (time, count) => `cvkeskus.ee · ${count} live roles · ${time}`,
      statusStale: "older than 48h",
      statusFile: "local copy (file://)",
      statusError: "Could not load snapshot",
      modeLiveNote: (time) => `Updated daily · ${time} (Tallinn time)`,
      remoteYes: "Remote",
      noSalary: "Salary not listed",
      lowText: "Little text",
      lowTextHint: "Under 3 parsed lines (often an image or PDF ad) — check the original.",
      posted: "Posted",
      validThrough: "Open until",
      expired: "Expired",
      noHits: "No matched skills",
      noJobs: "No roles match this filter.",
      subOverview: "Overview",
      subWire: "MCP JSON",
      openAd: "Open on CV Keskus ↗",
      testInGuard: "Check URL safety →",
      lblHits: "Matched skills",
      lblMisses: "Not mentioned",
      lblBullets: "Role highlights",
      showAllBullets: (n) => `Show all ${n} highlights`,
      showLessBullets: "Show less",
      translatedNote: "Translated from Estonian",
      showingOriginalNote: "Showing original Estonian ad",
      viewOriginal: "View original",
      viewTranslated: "Show English",
      fullMatch: "100% profile match",
      none: "None",
      hintText: (name, score) => `Another role fits better: “${name}” scores this listing ${score}%.`,
      hintBtn: "Switch role",
      copyJson: "Copy JSON",
      copyCmd: "Copy",
      copied: "Copied",
      copyFailed: "Copy failed",
      customTitle: "Test with your own job ad or CV text",
      customSampleBtn: "Load sample",
      customDesc: "Paste any real job description (LinkedIn, CV.ee, CV Keskus) and edit your skills. Scoring uses the exact same deterministic matcher as the Python MCP server.",
      customSkillsLbl: "Your skills (comma-separated)",
      customTextLbl: "Job ad text",
      customTextPlaceholder: "Paste any job description or requirements here...",
      customPrivacy: "100% local in your browser · nothing is sent to a server",
      customResultTitle: "Match Result",
      customMeta: (hits, total) => `${hits} / ${total} skills found in text`,
      customPreviewLbl: "Highlighted matches",
      customPreviewEmpty: "Paste a job ad on the left or click “Load sample”.",
      customSampleText:
        "We are looking for a Senior Systems Architect & AI Workflow Engineer.\n\n" +
        "What you'll build:\n" +
        "- Production-ready AI agents and read-only MCP servers in Python and TypeScript.\n" +
        "- Reliable API integrations across ERP, SQL databases and cloud services.\n" +
        "- Automated business workflows with human-in-the-loop gates and CI/CD test suites.\n\n" +
        "Nice to have: experience with .NET (not just ASP.NET), C# (not C++) and Docker.",
      guardTitle: "Host Allowlist & SSRF Guard",
      guardDesc: "Every URL from an AI agent is strictly parsed before any socket opens: only https://www.cvkeskus.ee is permitted, with no custom ports, userinfo, control chars, or traversal.",
      testUrl: "Test URL",
      verdictOk: "ALLOWED — Safe request to allowlisted host",
      verdictBlock: "BLOCKED — Clean ToolError returned",
      mcpResp: "Returned MCP Response",
      vectorsTitle: "One-Click Attack Vectors",
      vectorsDesc: "The same attack patterns are verified in tests/test_job_radar.py (plus one live allowlisted ad):",
      guardVectorValid: "Allowed live ad",
      guardNoSample: "The URL passes the guard. This ad is not in the daily snapshot (the web UI itself sends no requests to cvkeskus.ee).",
      gStep1: "1. Scheme, Host, Port & Userinfo",
      gStep1Ok: "https://www.cvkeskus.ee/ (clean host)",
      gStep1Fail: "Blocked before socket open",
      gStep2: "2. Strict Listing URL Pattern",
      gStep2Ok: "Matched <slug>-<7 ASCII digits>",
      gStep2Trav: "Path traversal blocked",
      gStep2Query: "Query params blocked",
      gStep2Fail: "Invalid URL format",
      gStep3: "3. Redirect Guard",
      gStep3Ok: "Off-host 3xx & downgrade refused (max 3)",
      gStep3Fail: "Short-circuited by input guard",
      pass: "PASS",
      block: "BLOCK",
      a1Step: "01 · Read-Only",
      a1Title: "Read-Only by Contract",
      a1Desc: "All 4 MCP tools declare read_only_hint=True. GET only — zero cookies, zero login, zero personal data leaves your machine.",
      a2Step: "02 · Allowlist",
      a2Title: "Zero-SSRF Allowlist",
      a2Desc: "urlsplit() verifies scheme, exact host, port, userinfo and path. Off-host redirects are refused before opening a socket.",
      a3Step: "03 · Deterministic",
      a3Title: "Pure-Code Scoring",
      a3Desc: "Java never matches JavaScript, C never matches C#, .NET never matches ASP.NET, and clean labels like Automation match both English and Estonian inflections across Python and JS.",
      a4Step: "04 · Automated",
      a4Title: "Verified CI & Daily Snapshot",
      a4Desc: "Thread-safe 1 req/s cap, 15m cache, 2 MB limit, offline pytest + JS/Python parity suite, and a fail-safe daily GitHub Actions snapshot.",
      installCodeTitle: "Run in Claude Code (or locally)",
      installDesktopTitle: "Claude Desktop / Cursor MCP config",
      footerLeft: "Built by Hendri Mikita · MIT License · Data: daily cvkeskus.ee snapshot · Not affiliated with cvkeskus.ee",
    },
  };

  // Export pure helpers when loaded under Node for automated Python <-> JS parity tests.
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      BASE,
      HOST,
      LISTING_URL,
      TEST_COUNT,
      I18N,
      PRESETS,
      PRESETS_EN,
      PRESET_SECTOR,
      SECTORS,
      CATEGORIES,
      ALIAS_GROUPS,
      presetKeywords,
      presetsInSector,
      betterPreset,
      hitsInText,
      normalizeKeywords,
      splitSkillsInput,
      buildKeywordRegex,
      containsKeyword,
      roundHalfEven,
      scoreText,
      scoreJob,
      displayJob,
      isAllowlistedUrl,
      formatDisplayTitle,
    };
  }

  if (typeof document === "undefined") return;

  // Minimal fallback used ONLY when opened directly from disk (file://) where browsers block fetch().
  const FILE_FALLBACK = {
    updated_at: "2026-12-01T09:52:55Z",
    source: "cvkeskus.ee",
    jobs: [
      {
        url: "https://www.cvkeskus.ee/ai-agentide-arendaja-ja-implementeerija-tallinnas-kindlustusest-kindlustusmaakler-ou-1066842",
        slug: "ai-agentide-arendaja-ja-implementeerija-tallinnas-kindlustusest-kindlustusmaakler-ou-1066842",
        title: "AI-AGENTIDE ARENDAJA JA IMPLEMENTEERIJA",
        title_en: "AI Agent Developer & Implementer",
        company: "KindlustusEst Kindlustusmaakler OÜ",
        posted: "2026-11-26",
        valid_through: "2026-12-14",
        employment_type: "FULL_TIME",
        salary: null,
        remote_possible: true,
        low_text: false,
        sector: "it",
        category: "it",
        bullet_points: [
          "Mõtled välja strateegilised AI workflow lahendused alates sellest, mis andmeid ja süsteeme agent kasutab, kuni selleni, kus peab jääma human in the loop.",
          "Sul on tehniline taust ehk tunned API-sid, MCP-d ja erinevaid integratsioone ning oled kasutanud suuremaid LLM-lahendusi reaalsete äriprobleemide lahendamiseks.",
          "Kasuks tuleb varasem tarkvaraanalüütiku või -arhitekti taust.",
        ],
        bullet_points_en: [
          "Design strategic AI workflow solutions end to end — from which data and systems an agent accesses to where a human in the loop must remain.",
          "Strong technical background: you know APIs, MCP, and system integrations, and have used major LLMs to solve real business problems.",
          "Prior experience as a software analyst or software architect is a strong plus.",
        ],
      },
      {
        url: "https://www.cvkeskus.ee/senior-mlai-platform-engineer-tallinnas-bolt-technology-ou-1067035",
        slug: "senior-mlai-platform-engineer-tallinnas-bolt-technology-ou-1067035",
        title: "Senior ML/AI Platform Engineer",
        company: "Bolt Technology OÜ",
        posted: "2026-11-28",
        valid_through: "2026-12-28",
        employment_type: "FULL_TIME",
        salary: null,
        remote_possible: true,
        low_text: false,
        sector: "it",
        category: "it",
        bullet_points: [
          "Design, build and optimise components of the Core AI Platform across MLOps, data and GenAI layers.",
          "Tune and optimize live services and infrastructure to reach best cost/performance - Kubernetes, vLLM and AWS.",
          "You have built and run high-load, production-grade systems, with sound design, security and reliability practices.",
        ],
        title_et: "Vanem ML/AI platvormi insener",
        bullet_points_et: [
          "Projekteeri, ehita ja optimeeri Core AI platvormi komponente MLOpsi, andme- ja GenAI kihtides.",
          "Häälesta ja optimeeri töötavaid teenuseid ja taristut parima kulu/jõudluse suhte saavutamiseks – Kubernetes, vLLM ja AWS.",
          "Oled ehitanud ja käitanud suure koormusega tootmistaseme süsteeme, järgides head disaini-, turva- ja töökindluse tavasid.",
        ],
      },
    ],
  };

  function readStored(key) {
    try { return localStorage.getItem("job-radar:" + key); } catch (_) { return null; }
  }

  function store(key, value) {
    try { localStorage.setItem("job-radar:" + key, value); } catch (_) {}
  }

  function tallinnTime(date) {
    return new Intl.DateTimeFormat("sv-SE", {
      timeZone: "Europe/Tallinn",
      dateStyle: "short",
      timeStyle: "short",
    }).format(date);
  }

  function isExpired(job) {
    return job.valid_through !== "" && job.valid_through < tallinnTime(new Date()).slice(0, 10);
  }

  function toolResult(job) {
    return Object.fromEntries(JOB_FIELDS.map((f) => [f, job[f]]));
  }

  function readSnapshot(data) {
    const text = (v) => (typeof v === "string" ? v : "");
    const jobs = (Array.isArray(data?.jobs) ? data.jobs : [])
      .filter((j) => j && typeof j.url === "string" && LISTING_URL.test(j.url) && text(j.title))
      .map((j) => {
        const bullets = (Array.isArray(j.bullet_points) ? j.bullet_points : []).filter((b) => typeof b === "string");
        const translation = (suffix) => ({
          title: text(j[`title_${suffix}`]).trim(),
          bullets: (Array.isArray(j[`bullet_points_${suffix}`]) ? j[`bullet_points_${suffix}`] : []).filter((b) => typeof b === "string"),
        });
        const item = {
          url: j.url,
          slug: j.url.slice(BASE.length + 1),
          title: text(j.title),
          company: text(j.company),
          posted: text(j.posted),
          valid_through: text(j.valid_through),
          employment_type: text(j.employment_type),
          salary: text(j.salary) || null,
          remote_possible: j.remote_possible === true,
          bullet_points: bullets,
          low_text: bullets.length < LOW_TEXT_BULLETS,
          sector: SECTORS.includes(j.sector) && j.sector !== "all" ? j.sector : "it",
          category: CATEGORIES.includes(j.category) ? j.category : "it",
        };
        for (const suffix of ["en", "et"]) {
          const { title, bullets: translated } = translation(suffix);
          if (title && translated.length) {
            item[`title_${suffix}`] = title;
            item[`bullet_points_${suffix}`] = translated;
          }
        }
        return item;
      });
    const updated = new Date(text(data?.updated_at));
    if (!jobs.length || Number.isNaN(updated.getTime())) throw new Error("invalid snapshot");
    return { jobs, updated };
  }

  function guardVectors() {
    if (!JOBS.length) return GUARD_VECTORS;
    return [
      ...GUARD_VECTORS,
      { url: JOBS[0].url, et: I18N.et.guardVectorValid, en: I18N.en.guardVectorValid },
    ];
  }

  function evaluateGuard(url, currentLang) {
    const t = I18N[currentLang] || I18N.et;
    const allowHost = isAllowlistedUrl(url);
    const allowed = allowHost && LISTING_URL.test(url);
    const hasTraversal = url.includes("..");
    const hasQuery = url.includes("?");
    const snapshot = JOBS.find((j) => j.url === url);

    const steps = [
      { name: t.gStep1, ok: allowHost, detail: allowHost ? t.gStep1Ok : t.gStep1Fail },
      {
        name: t.gStep2,
        ok: allowed,
        detail: allowed ? t.gStep2Ok : hasTraversal ? t.gStep2Trav : hasQuery ? t.gStep2Query : t.gStep2Fail,
      },
      { name: t.gStep3, ok: allowed, detail: allowed ? t.gStep3Ok : t.gStep3Fail },
    ];

    const response = allowed
      ? snapshot
        ? { isError: false, structuredContent: toolResult(snapshot) }
        : { demo_note: t.guardNoSample }
      : {
          isError: true,
          content: [{ type: "text", text: "Error executing tool job_details: url must look like https://www.cvkeskus.ee/<slug>-<7 digit id>" }],
        };

    return { allowed, steps, response };
  }

  // Safe DOM builders (zero HTML string concatenation on untrusted text)
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function lowTextBadge(t) {
    const badge = el("span", "badge miss", t.lowText);
    badge.title = t.lowTextHint;
    return badge;
  }

  function buildRingNode(score) {
    const r = 21;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - score / 100);
    const tone = score >= 60 ? "ring-high" : score >= 30 ? "ring-mid" : "ring-low";

    const wrap = el("div", `ring-wrap ${tone}`);
    wrap.setAttribute("aria-label", `${score}%`);

    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("width", "54");
    svg.setAttribute("height", "54");
    svg.setAttribute("viewBox", "0 0 54 54");
    svg.setAttribute("aria-hidden", "true");

    const track = document.createElementNS(ns, "circle");
    track.setAttribute("class", "ring-track");
    track.setAttribute("cx", "27");
    track.setAttribute("cy", "27");
    track.setAttribute("r", String(r));

    const prog = document.createElementNS(ns, "circle");
    prog.setAttribute("class", "ring-prog");
    prog.setAttribute("cx", "27");
    prog.setAttribute("cy", "27");
    prog.setAttribute("r", String(r));
    prog.setAttribute("stroke-dasharray", c.toFixed(1));
    prog.setAttribute("stroke-dashoffset", offset.toFixed(1));

    svg.append(track, prog);
    wrap.append(svg, el("span", "ring-text", `${score}%`));
    return wrap;
  }

  function buildHighlightedFragment(text, hits) {
    const frag = document.createDocumentFragment();
    const raw = String(text || "");
    const spans = [];
    for (const kw of hits) {
      const globalRx = buildKeywordRegex(kw, "giu");
      if (!globalRx) continue;
      let m;
      while ((m = globalRx.exec(raw)) !== null) {
        if (m[0].length === 0) break;
        spans.push([m.index, m.index + m[0].length]);
      }
    }
    if (!spans.length) {
      frag.append(document.createTextNode(raw));
      return frag;
    }
    spans.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
    const merged = [spans[0]];
    for (let i = 1; i < spans.length; i++) {
      const last = merged[merged.length - 1];
      if (spans[i][0] <= last[1]) last[1] = Math.max(last[1], spans[i][1]);
      else merged.push(spans[i]);
    }
    let cursor = 0;
    for (const [start, end] of merged) {
      if (start > cursor) frag.append(document.createTextNode(raw.slice(cursor, start)));
      frag.append(el("mark", "", raw.slice(start, end)));
      cursor = end;
    }
    if (cursor < raw.length) frag.append(document.createTextNode(raw.slice(cursor)));
    return frag;
  }

  async function copyWithFeedback(text, btn, idleKey) {
    const t = I18N[lang];
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) {
      ok = false;
    }
    if (!ok) {
      try {
        const area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        document.body.appendChild(area);
        area.select();
        ok = document.execCommand("copy");
        area.remove();
      } catch (_) {
        ok = false;
      }
    }
    btn.textContent = ok ? t.copied : t.copyFailed;
    setTimeout(() => { btn.textContent = I18N[lang][idleKey]; }, 1400);
  }

  // Application state
  const params = new URLSearchParams(window.location.search);
  const isLang = (v) => v === "et" || v === "en";
  let lang = [params.get("lang"), readStored("lang")].find(isLang) || "et";

  const urlSkills = params.get("skills") ? splitSkillsInput(params.get("skills")) : [];
  const urlPreset = Object.keys(PRESETS).includes(params.get("preset")) ? params.get("preset") : null;
  let activePreset = urlSkills.length ? null : urlPreset || "ai";
  let keywords = urlSkills.length ? urlSkills : presetKeywords(activePreset, lang);
  let sector = SECTORS.includes(params.get("sector")) ? params.get("sector") : activePreset && urlPreset ? PRESET_SECTOR[activePreset] : "all";
  let JOBS = [];
  let selectedSlug = null;
  let showOriginalSelected = false;
  let bulletsExpanded = false;
  let dataInfo = { state: "loading", updated: null };
  let lastWireText = "";

  const kwBox = document.getElementById("kw-box");
  const kwInput = document.getElementById("kw-input");
  const remoteOnly = document.getElementById("remote-only");
  const sortBy = document.getElementById("sort-by");
  const jobListEl = document.getElementById("job-list");
  const customSkillsInput = document.getElementById("custom-skills");
  const customTextInput = document.getElementById("custom-text");

  function syncPresetPills() {
    document.querySelectorAll("[data-preset]").forEach((b) => {
      const on = b.dataset.preset === activePreset;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
      // Only offer the roles of the sector being browsed (all roles under "all").
      b.classList.toggle("hidden", !presetsInSector(sector).includes(b.dataset.preset));
    });
  }

  function sectorJobs() {
    return sector === "all" ? JOBS : JOBS.filter((j) => j.sector === sector);
  }

  function syncSectorPills() {
    const t = I18N[lang];
    document.querySelectorAll("[data-sector]").forEach((b) => {
      const key = b.dataset.sector;
      const on = key === sector;
      const count = key === "all" ? JOBS.length : JOBS.filter((j) => j.sector === key).length;
      b.textContent = `${t[SECTOR_LABELS[key]]} · ${count}`;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    });
  }

  function applyPreset(key) {
    if (!key || !PRESETS[key]) return;
    activePreset = key;
    keywords = presetKeywords(key, lang);
    sector = PRESET_SECTOR[key];
    syncSectorPills();
    syncPresetPills();
    syncCustomSkillsField();
    renderKeywords();
    renderRanker();
    renderCustom();
  }

  function syncCustomSkillsField() {
    customSkillsInput.value = keywords.join(", ");
  }

  function renderStatus() {
    const t = I18N[lang];
    const pill = document.getElementById("data-status");
    const pillText = document.getElementById("data-status-text");
    const modeMeta = document.getElementById("mode-meta");

    let text = dataInfo.state === "error" ? t.statusError : t.statusLoading;
    let tone = dataInfo.state === "error" ? "danger" : "";
    modeMeta.textContent = "";

    if (dataInfo.updated) {
      const formatted = tallinnTime(dataInfo.updated);
      const ageHours = (Date.now() - dataInfo.updated.getTime()) / 3600000;
      const stale = ageHours > 48;
      if (dataInfo.state === "file") {
        text = `${t.statusFile} · ${JOBS.length}`;
        tone = "warn";
      } else {
        text = t.statusLive(formatted, JOBS.length) + (stale ? ` · ${t.statusStale}` : "");
        tone = stale ? "warn" : "";
        modeMeta.textContent = t.modeLiveNote(formatted);
      }
    }
    pill.className = "status-pill" + (tone ? " " + tone : "");
    pillText.textContent = text;
  }

  function updateThemeButton() {
    const isDark = document.documentElement.dataset.theme === "dark";
    const t = I18N[lang];
    document.getElementById("theme-toggle").textContent = isDark ? t.themeLight : t.themeDark;
  }

  function renderKeywords() {
    const t = I18N[lang];
    kwBox.querySelectorAll(".kw-chip").forEach((c) => c.remove());
    keywords.forEach((kw, idx) => {
      const chip = el("span", "kw-chip");
      chip.append(document.createTextNode(kw));
      const rm = el("button", "", "×");
      rm.type = "button";
      rm.setAttribute("aria-label", `${t.ariaRemove} ${kw}`);
      rm.addEventListener("click", () => {
        keywords.splice(idx, 1);
        activePreset = null;
        syncPresetPills();
        syncCustomSkillsField();
        renderKeywords();
        renderRanker();
        renderCustom();
        kwInput.focus();
      });
      chip.append(rm);
      kwBox.insertBefore(chip, kwInput);
    });
  }

  function addSkillsFromRaw(raw) {
    const incoming = splitSkillsInput(raw);
    if (!incoming.length) return;
    keywords = normalizeKeywords([...keywords, ...incoming]);
    activePreset = null;
    syncPresetPills();
    syncCustomSkillsField();
    renderKeywords();
    renderRanker();
    renderCustom();
  }

  function salaryNumber(salary) {
    if (!salary) return -1;
    const nums = salary.match(/\d[\d ]*/g);
    if (!nums) return -1;
    return Math.max(...nums.map((n) => parseInt(n.replace(/\s+/g, ""), 10) || 0));
  }

  function renderRanker() {
    const t = I18N[lang];
    // Always score against rawJob (1:1 parity with Python job_radar.py); translation is display-only.
    const inSector = sectorJobs();
    const scored = inSector.map((rawJob) => {
      const viewJob = displayJob(rawJob, lang, rawJob.slug === selectedSlug && showOriginalSelected);
      return { rawJob, job: viewJob, match: scoreJob(rawJob, keywords) };
    });
    const rankedByScore = [...scored].sort((a, b) => b.match.score - a.match.score);

    let visible = scored.filter((s) => !remoteOnly.checked || s.job.remote_possible);
    const sortMode = sortBy.value;
    if (sortMode === "posted") {
      visible.sort((a, b) => (b.job.posted || "").localeCompare(a.job.posted || "") || b.match.score - a.match.score);
    } else if (sortMode === "salary") {
      visible.sort((a, b) => salaryNumber(b.job.salary) - salaryNumber(a.job.salary) || b.match.score - a.match.score);
    } else {
      visible.sort((a, b) => b.match.score - a.match.score);
    }

    if (!visible.some((s) => s.job.slug === selectedSlug)) {
      selectedSlug = visible[0]?.job.slug || null;
      showOriginalSelected = false;
      bulletsExpanded = false;
    }

    document.getElementById("match-count").textContent = t.matchCount(visible.length, inSector.length);
    jobListEl.replaceChildren();

    visible.forEach(({ job, match }) => {
      const isSelected = job.slug === selectedSlug;
      const card = el("div", `job-card${isSelected ? " selected" : ""}`);
      card.tabIndex = 0;
      card.setAttribute("role", "button");
      card.setAttribute("aria-pressed", String(isSelected));
      card.dataset.slug = job.slug;

      const row = el("div", "job-row");
      const main = el("div", "job-main");
      main.append(el("h3", "job-title", formatDisplayTitle(job.title)));

      const meta = el("div", "job-meta");
      meta.append(el("span", "", job.company));
      if (job.salary) {
        meta.append(el("span", "", "·"));
        meta.append(el("span", "salary-pill", job.salary));
      }
      if (isExpired(job)) meta.append(el("span", "badge danger", t.expired));
      if (job.remote_possible) meta.append(el("span", "badge remote", t.remoteYes));
      if (match.low_text) meta.append(lowTextBadge(t));
      main.append(meta);

      const tags = el("div", "tag-row");
      if (match.hits.length) {
        match.hits.slice(0, CARD_MAX_TAGS).forEach((h) => tags.append(el("span", "badge hit", h)));
        if (match.hits.length > CARD_MAX_TAGS) {
          tags.append(el("span", "badge more", `+${match.hits.length - CARD_MAX_TAGS}`));
        }
      } else {
        tags.append(el("span", "badge miss", t.noHits));
      }
      main.append(tags);

      row.append(main, buildRingNode(match.score));
      card.append(row);

      const select = () => {
        if (selectedSlug !== job.slug) {
          selectedSlug = job.slug;
          showOriginalSelected = false;
          bulletsExpanded = false;
        }
        renderRanker();
        if (window.matchMedia("(max-width: 980px)").matches) {
          const detail = document.getElementById("detail-card");
          if (detail && !detail.classList.contains("hidden")) {
            const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
            detail.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
          }
        }
      };
      card.addEventListener("click", select);
      card.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        select();
        jobListEl.querySelector(`[data-slug="${selectedSlug}"]`)?.focus();
      });
      jobListEl.append(card);
    });

    if (!visible.length && dataInfo.state !== "loading") {
      jobListEl.append(el("p", "card empty-note", dataInfo.state === "error" ? t.statusError : t.noJobs));
    }

    const active = visible.find((s) => s.job.slug === selectedSlug) || visible[0];
    document.getElementById("detail-card").classList.toggle("hidden", !active);
    if (active) {
      const { job, match } = active;
      document.getElementById("d-title").textContent = formatDisplayTitle(job.title);

      const dMeta = document.getElementById("d-meta");
      dMeta.replaceChildren();
      dMeta.append(el("span", "", job.company));
      if (job.salary) {
        dMeta.append(el("span", "", "·"));
        dMeta.append(el("span", "salary-pill", job.salary));
      } else {
        dMeta.append(el("span", "", `· ${t.noSalary}`));
      }
      if (job.remote_possible) dMeta.append(el("span", "badge remote", t.remoteYes));
      if (match.low_text) dMeta.append(lowTextBadge(t));
      const dates = [
        job.posted && `${t.posted}: ${job.posted}`,
        job.valid_through && `${t.validThrough}: ${job.valid_through}`,
      ].filter(Boolean).join(" · ");
      if (dates) dMeta.append(el("span", "detail-dates", dates));

      document.getElementById("d-ring").replaceChildren(buildRingNode(match.score));
      document.getElementById("d-link").href = job.url;

      const transBar = document.getElementById("d-translation-bar");
      transBar.classList.toggle("hidden", !job.hasTranslation);
      if (job.hasTranslation) {
        document.getElementById("d-translation-note").textContent = job.showingTranslated
          ? t.translatedNote
          : t.showingOriginalNote;
        document.getElementById("d-translation-toggle").textContent = job.showingTranslated
          ? t.viewOriginal
          : t.viewTranslated;
      }

      const better = betterPreset(active.rawJob, match.score, sector, lang);
      document.getElementById("d-hint").classList.toggle("hidden", !better);
      if (better) {
        document.getElementById("d-hint-text").textContent = t.hintText(t[PRESET_LABELS[better.key]], better.score);
        const hintBtn = document.getElementById("d-hint-btn");
        hintBtn.textContent = t.hintBtn;
        hintBtn.dataset.target = better.key;
      }

      const dHits = document.getElementById("d-hits");
      dHits.replaceChildren();
      if (match.hits.length) {
        match.hits.forEach((h) => dHits.append(el("span", "badge hit", `+ ${h}`)));
      } else {
        dHits.append(el("span", "badge miss", t.none));
      }
      // Scores come from the original text; when the translation is on screen, say so for hits it does not show.
      const shownText = [job.title, ...job.bullet_points].join(" ");
      const visibleHits = job.showingTranslated ? hitsInText(shownText, match.hits) : match.hits;
      document.getElementById("d-hits-note").classList.toggle("hidden", visibleHits.length === match.hits.length);

      const dMisses = document.getElementById("d-misses");
      dMisses.replaceChildren();
      if (match.misses.length) {
        match.misses.forEach((m) => dMisses.append(el("span", "badge miss", m)));
      } else {
        dMisses.append(el("span", "badge hit", t.fullMatch));
      }

      const dBullets = document.getElementById("d-bullets");
      dBullets.replaceChildren();
      const totalBullets = job.bullet_points.length;
      const shownBullets = bulletsExpanded ? job.bullet_points : job.bullet_points.slice(0, BULLET_PREVIEW_COUNT);
      shownBullets.forEach((b) => {
        const li = document.createElement("li");
        li.append(buildHighlightedFragment(b, match.hits));
        dBullets.append(li);
      });

      const moreBtn = document.getElementById("d-bullets-more");
      if (totalBullets > BULLET_PREVIEW_COUNT) {
        moreBtn.classList.remove("hidden");
        moreBtn.textContent = bulletsExpanded ? t.showLessBullets : t.showAllBullets(totalBullets);
      } else {
        moreBtn.classList.add("hidden");
      }
    }

    const cleanKw = normalizeKeywords(keywords);
    const wireCategory = active?.rawJob.category || (sector === "all" ? "it" : inSector[0]?.category) || "it";
    const wireObj = {
      request: {
        method: "tools/call",
        params: { name: "rank_jobs", arguments: { category: wireCategory, profile_keywords: cleanKw, top_n: 5 } },
      },
      response: cleanKw.length
        ? {
            isError: false,
            structuredContent: { matches: rankedByScore.slice(0, 5).map((s) => s.match), scanned: rankedByScore.length, skipped: [] },
          }
        : {
            isError: true,
            content: [{ type: "text", text: "Error executing tool rank_jobs: profile_keywords must contain at least one non-empty keyword" }],
          },
    };
    lastWireText = JSON.stringify(wireObj, null, 2);
    document.getElementById("wire-json").textContent = lastWireText;
  }

  function renderCustom() {
    const t = I18N[lang];
    const skills = splitSkillsInput(customSkillsInput.value);
    const text = customTextInput.value;
    const res = scoreText(text, skills);

    document.getElementById("custom-meta").textContent = t.customMeta(res.hits.length, res.total);
    document.getElementById("custom-ring").replaceChildren(buildRingNode(res.score));

    const cHits = document.getElementById("custom-hits");
    cHits.replaceChildren();
    if (res.hits.length) {
      res.hits.forEach((h) => cHits.append(el("span", "badge hit", `+ ${h}`)));
    } else {
      cHits.append(el("span", "badge miss", t.none));
    }

    const cMisses = document.getElementById("custom-misses");
    cMisses.replaceChildren();
    if (res.misses.length) {
      res.misses.forEach((m) => cMisses.append(el("span", "badge miss", m)));
    } else if (skills.length) {
      cMisses.append(el("span", "badge hit", t.fullMatch));
    } else {
      cMisses.append(el("span", "badge miss", t.none));
    }

    const preview = document.getElementById("custom-preview");
    preview.replaceChildren();
    if (text.trim()) {
      preview.append(buildHighlightedFragment(text, res.hits));
    } else {
      preview.textContent = t.customPreviewEmpty;
    }
  }

  function renderGuard(url) {
    const t = I18N[lang];
    const res = evaluateGuard(url, lang);
    const verdict = document.getElementById("guard-verdict");
    verdict.className = "verdict " + (res.allowed ? "ok" : "danger");
    document.getElementById("guard-verdict-text").textContent = res.allowed ? t.verdictOk : t.verdictBlock;

    const pill = document.getElementById("guard-verdict-pill");
    pill.textContent = res.allowed ? "isError: false" : "isError: true";
    pill.className = "badge " + (res.allowed ? "hit" : "danger");

    const trace = document.getElementById("guard-trace");
    trace.replaceChildren();
    res.steps.forEach((s) => {
      const row = el("div", "trace-row");
      row.append(el("strong", "", s.name));
      row.append(el("span", `badge ${s.ok ? "hit" : "danger"}`, `${s.ok ? t.pass : t.block} · ${s.detail}`));
      trace.append(row);
    });

    document.getElementById("guard-json").textContent = JSON.stringify(res.response, null, 2);
  }

  function renderVectors() {
    const list = document.getElementById("vector-list");
    list.replaceChildren();
    guardVectors().forEach((v) => {
      const ok = isAllowlistedUrl(v.url) && LISTING_URL.test(v.url);
      const btn = el("button", "vector-btn");
      btn.type = "button";
      const urlSpan = el("span", "vector-url", v.url);
      urlSpan.title = v.url;
      btn.append(urlSpan, el("span", `badge ${ok ? "hit" : "danger"}`, v[lang]));
      btn.addEventListener("click", () => {
        document.getElementById("guard-url").value = v.url;
        renderGuard(v.url);
      });
      list.append(btn);
    });
  }

  function applyLang(prevLang) {
    const t = I18N[lang];
    document.documentElement.lang = lang;
    document.title = t.docTitle;
    document.querySelector('meta[name="description"]').content = t.docDesc;
    document.getElementById("metric-tests").textContent = `${TEST_COUNT} / ${TEST_COUNT}`;

    if (prevLang && customTextInput.value === I18N[prevLang].customSampleText) {
      customTextInput.value = t.customSampleText;
    }
    if (prevLang && activePreset) {
      keywords = presetKeywords(activePreset, lang); // a preset follows the interface language
      syncCustomSkillsField();
    }

    document.querySelectorAll("[data-i18n-aria]").forEach((n) => {
      n.setAttribute("aria-label", t[n.dataset.i18nAria]);
    });
    document.querySelectorAll("[data-lang]").forEach((b) => {
      const on = b.dataset.lang === lang;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    });
    document.querySelectorAll("[data-i18n]").forEach((n) => {
      const key = n.dataset.i18n;
      if (t[key] !== undefined) n.textContent = t[key];
    });
    kwInput.placeholder = t.kwPlaceholder;
    customTextInput.placeholder = t.customTextPlaceholder;

    syncSectorPills();
    syncPresetPills();
    renderStatus();
    updateThemeButton();
    renderVectors();
    renderKeywords();
    renderRanker();
    renderCustom();
    renderGuard(document.getElementById("guard-url").value);
  }

  function showTab(target) {
    document.querySelectorAll("[data-tab]").forEach((b) => {
      const on = b.dataset.tab === target;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    });
    ["rank", "custom", "guard", "arch"].forEach((id) => {
      document.getElementById("view-" + id).classList.toggle("hidden", id !== target);
    });
  }

  // Event bindings
  document.querySelectorAll("[data-lang]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const prevLang = lang;
      lang = btn.dataset.lang;
      if (lang === prevLang) return;
      showOriginalSelected = false;
      store("lang", lang);
      const here = new URL(window.location.href);
      if (here.searchParams.has("lang")) {
        here.searchParams.set("lang", lang);
        history.replaceState(null, "", here);
      }
      applyLang(prevLang);
    });
  });

  document.getElementById("theme-toggle").addEventListener("click", () => {
    const root = document.documentElement;
    root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
    store("theme", root.dataset.theme);
    updateThemeButton();
  });

  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => showTab(btn.dataset.tab));
  });

  document.getElementById("d-translation-toggle").addEventListener("click", () => {
    showOriginalSelected = !showOriginalSelected;
    renderRanker();
  });

  document.getElementById("d-bullets-more").addEventListener("click", () => {
    bulletsExpanded = !bulletsExpanded;
    renderRanker();
  });

  document.getElementById("d-url-test").addEventListener("click", () => {
    const url = JOBS.find((j) => j.slug === selectedSlug)?.url;
    if (!url) return;
    document.getElementById("guard-url").value = url;
    renderGuard(url);
    showTab("guard");
    document.getElementById("guard-url").focus({ preventScroll: true });
    document.getElementById("view-guard").scrollIntoView({ block: "start" });
  });

  document.getElementById("d-hint-btn").addEventListener("click", (e) => {
    document.querySelector(`[data-preset="${e.currentTarget.dataset.target}"]`)?.click();
    jobListEl.querySelector(`[data-slug="${selectedSlug}"]`)?.focus({ preventScroll: true });
  });

  document.querySelectorAll("[data-sub]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sub = btn.dataset.sub;
      document.querySelectorAll("[data-sub]").forEach((b) => b.classList.toggle("active", b.dataset.sub === sub));
      document.getElementById("sub-overview").classList.toggle("hidden", sub !== "overview");
      document.getElementById("sub-wire").classList.toggle("hidden", sub !== "wire");
    });
  });

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
  });

  document.querySelectorAll("[data-sector]").forEach((btn) => {
    btn.addEventListener("click", () => {
      sector = btn.dataset.sector;
      selectedSlug = null;
      // A role preset of another sector would score these ads with the wrong skills: move to this sector's first role.
      const sectorPresets = presetsInSector(sector);
      if (activePreset && !sectorPresets.includes(activePreset)) {
        if (sectorPresets.length) {
          applyPreset(sectorPresets[0]);
          return;
        }
        activePreset = null;
      }
      syncSectorPills();
      syncPresetPills();
      renderRanker();
    });
  });

  kwBox.addEventListener("click", (e) => {
    if (e.target === kwBox) kwInput.focus();
  });

  document.getElementById("kw-add").addEventListener("click", () => {
    addSkillsFromRaw(kwInput.value);
    kwInput.value = "";
    kwInput.focus();
  });

  kwInput.addEventListener("paste", (e) => {
    const pasted = e.clipboardData?.getData("text") || "";
    if (/[\n,;]/.test(pasted)) {
      e.preventDefault();
      addSkillsFromRaw(pasted);
      kwInput.value = "";
    }
  });

  kwInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      addSkillsFromRaw(kwInput.value);
      kwInput.value = "";
    } else if (e.key === "Backspace" && !kwInput.value && keywords.length) {
      keywords.pop();
      activePreset = null;
      syncPresetPills();
      syncCustomSkillsField();
      renderKeywords();
      renderRanker();
      renderCustom();
    }
  });

  document.getElementById("clear-btn").addEventListener("click", () => {
    keywords = [];
    activePreset = null;
    syncPresetPills();
    syncCustomSkillsField();
    renderKeywords();
    renderRanker();
    renderCustom();
    kwInput.focus();
  });

  document.getElementById("reset-btn").addEventListener("click", () => {
    activePreset = "ai";
    keywords = presetKeywords("ai", lang);
    sector = "all";
    remoteOnly.checked = false;
    sortBy.value = "score";
    syncSectorPills();
    syncPresetPills();
    syncCustomSkillsField();
    renderKeywords();
    renderRanker();
    renderCustom();
  });

  document.getElementById("share-btn").addEventListener("click", (e) => {
    const shareUrl = new URL(window.location.href);
    shareUrl.searchParams.set("lang", lang);
    if (keywords.length) shareUrl.searchParams.set("skills", keywords.join(","));
    else shareUrl.searchParams.delete("skills");
    if (sector !== "all") shareUrl.searchParams.set("sector", sector);
    else shareUrl.searchParams.delete("sector");
    shareUrl.searchParams.delete("preset");
    copyWithFeedback(shareUrl.toString(), e.currentTarget, "shareBtn");
  });

  remoteOnly.addEventListener("change", renderRanker);
  sortBy.addEventListener("change", renderRanker);

  // Custom Ad Sandbox bindings
  customSkillsInput.addEventListener("input", () => {
    keywords = splitSkillsInput(customSkillsInput.value);
    activePreset = null;
    syncPresetPills();
    renderKeywords();
    renderRanker();
    renderCustom();
  });

  customTextInput.addEventListener("input", renderCustom);

  document.getElementById("custom-sample-btn").addEventListener("click", () => {
    customTextInput.value = I18N[lang].customSampleText;
    renderCustom();
  });

  document.getElementById("custom-clear-btn").addEventListener("click", () => {
    customTextInput.value = "";
    renderCustom();
    customTextInput.focus();
  });

  document.getElementById("guard-form").addEventListener("submit", (e) => {
    e.preventDefault();
    renderGuard(document.getElementById("guard-url").value);
  });

  document.getElementById("copy-wire").addEventListener("click", (e) => {
    copyWithFeedback(lastWireText, e.currentTarget, "copyJson");
  });

  document.getElementById("copy-install").addEventListener("click", (e) => {
    copyWithFeedback(document.getElementById("install-code").textContent, e.currentTarget, "copyCmd");
  });

  document.getElementById("copy-desktop").addEventListener("click", (e) => {
    copyWithFeedback(document.getElementById("desktop-code").textContent, e.currentTarget, "copyCmd");
  });

  async function loadJobs() {
    try {
      const res = await fetch("./jobs_snapshot.json", { cache: "no-cache" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const { jobs, updated } = readSnapshot(await res.json());
      JOBS = jobs;
      dataInfo = { state: "live", updated };
    } catch (err) {
      if (window.location.protocol === "file:") {
        const { jobs, updated } = readSnapshot(FILE_FALLBACK);
        JOBS = jobs;
        dataInfo = { state: "file", updated };
      } else {
        JOBS = [];
        dataInfo = { state: "error", updated: null };
      }
    }
    renderStatus();
    syncSectorPills();
    renderVectors();
    renderRanker();
  }

  // Init
  syncCustomSkillsField();
  customTextInput.value = I18N[lang].customSampleText;
  applyLang();
  loadJobs();
})();
