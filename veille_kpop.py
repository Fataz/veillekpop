import datetime as dt
import html
import json
import os
import re
import sys
from pathlib import Path

import feedparser
import requests
from google import genai
from google.genai import types
from pydantic import BaseModel

SEEN_FILE = Path("seen_videos.json")
CHANNELS_CACHE = Path("channel_ids.json")
KEEP_DAYS = 30
HOURS_BACK = 240
MAX_PAGES = 2  # 50 résultats par page
REGION_CODE = "KR"  # oriente les résultats vers la Corée (None pour désactiver)
RELEVANCE_LANGUAGE = "ko"  # oriente vers le contenu coréen (None pour désactiver)
HANGUL_RE = re.compile(r"[가-힣]")

# Requête OR unique : 100 unités par appel (600/jour à raison d'un passage toutes les 4 h)
QUERY_OR = (
    '"BABYMONSTER"|"ILLIT"|"RESCENE"|"NMIXX"|"aespa"|"OURBIRTHDAY"|'
    '"ALLDAY PROJECT"|"MEOVV"|"i-dle"|"(G)I-DLE"|"LE SSERAFIM"|"ITZY"|"izna"|"Hearts2Hearts"|"EVERGLOW"|"TUIDE"|'
    '"베이비몬스터"|"아일릿"|"리센느"|"엔믹스"|"에스파"|"아워벌스데이"|'
    '"올데이 프로젝트"|"미야오"|"여자아이들"|"르세라핌"|"이즈나"|"하츠투하츠"|"에버글로우"|"튜이드"'
)

# Motifs de détection locale (le mot "idle" seul est volontairement exclu)
GROUPS = {
    "BABYMONSTER": r"baby\s?monster|베이비\s?몬스터",
    "ILLIT": r"\billit\b|아일릿",
    "RESCENE": r"\brescene\b|리센느",
    "NMIXX": r"\bnmixx\b|엔믹스",
    "aespa": r"\baespa\b|에스파",
    "OURBIRTHDAY": r"\bour\s?birthday\b|아워\s?[벌버]스데이",
    "ALLDAY PROJECT": r"\ball\s?day\s?project\b|올데이\s?프로젝트",
    "MEOVV": r"\bmeovv\b|미야오",
    "(G)I-DLE": r"\(?g\)?[\s-]?i-?dle\b|\bi-dle\b|\(?여자\)?아이들",
    "LE SSERAFIM": r"\ble\s?sserafim\b|르세라핌",
    "ITZY": r"\bitzy\b",  # "있지" est un mot courant en coréen : volontairement exclu
    "izna": r"\bizna\b|이즈나",
    "Hearts2Hearts": r"hearts\s?2\s?hearts|하츠\s?투\s?하츠",
    "EVERGLOW": r"\beverglow\b|에버글로우",
    "TUIDE": r"\btuide\b|튜이드",
}
GROUP_PATTERNS = {g: re.compile(p, re.IGNORECASE) for g, p in GROUPS.items()}

# Chaînes officielles déjà suivies (ex. dans NewPipe) : ignorées dans la recherche.
# Comparaison sur le nom exact de la chaîne, sans tenir compte de la casse : à ajuster.
IGNORED_CHANNELS = set()
IGNORED_LOWER = {c.lower() for c in IGNORED_CHANNELS}

# Filtre d'audience sur la recherche (le RSS n'est pas concerné)
MIN_SUBSCRIBERS = 100_000  # en dessous, la chaîne est écartée
TRUSTED_CHANNELS = set()  # toujours acceptées, quel que soit le nombre d'abonnés
BLOCKED_CHANNELS = set()  # toujours refusées (à remplir au fil des alertes)
TRUSTED_LOWER = {c.lower() for c in TRUSTED_CHANNELS}
BLOCKED_LOWER = {c.lower() for c in BLOCKED_CHANNELS}

# Filtre de durée (chaînes officielles + recherche) : seulement les vidéos de plus de 5 minutes
MIN_DURATION_SECONDS = 3* 60
DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")

# Chaînes officielles des groupes : tout ce qu'elles publient (de plus de 5 min) est retenu
OFFICIAL_KPOP_CHANNELS = {
    "BABYMONSTER": "@BABYMONSTER",
    "ILLIT": "@ILLIT_official",
    "RESCENE": "@RESCENE_official",
    "NMIXX": "@NMIXXOfficial",
    "aespa": "@aespa",
    "OURBIRTHDAY": "@OURBIRTHDAY",
    "ALLDAY PROJECT": "@ALLDAY_PROJECT",
    "MEOVV": "@MEOVV_OFFICIAL",
    "(G)I-DLE": "@official_i_dle",
    "LE SSERAFIM": "@LESSERAFIM_official",
    "ITZY": "@ITZY",
    "izna": "@izna_offcl",
    "Hearts2Hearts": "@Hearts2Hearts",
    "EVERGLOW": "@everglow_offcl",
    "TUIDE": "@TUIDE_official",
}

# Chaînes TV et émissions : retenues seulement si un de tes groupes est détecté
VARIETY_AND_TV_CHANNELS = {
    "KBS Kpop": "@KBSKpop",
    "M2 (Mnet)": "@M2",
    "MBC WORLD": "@MBCWORLD",
    "MBCkpop": "@MBCkpop",
    "KBS WORLD TV": "@KBSWORLDTV",
    "SBS KPOP": "@SBSKPOP",
    "SBS Entertainment": "@SBSEntertainment",
    "Knowing Bros (JTBC)": "@knowingbros",
    "Mnet KPOP": "@MnetKPOP",
    "SBS KPOP X INKIGAYO": "UCS_hnpJLQTvBkqALgapi_4g",
}

# (handle ou ID "UC...", tag fixe du groupe ou None)
# tag None (TV) : retenu seulement si un de tes groupes est détecté.
# Les handles non résolus sont signalés dans les logs.
OFFICIAL_CHANNELS = [
    (handle, group) for group, handle in OFFICIAL_KPOP_CHANNELS.items()
] + [
    (handle, None) for handle in VARIETY_AND_TV_CHANNELS.values()
]


class FilteredVideo(BaseModel):
    id: str
    group: str


# Flux RSS gratuits (0 unité de quota) : émissions où un membre est MC.
# Les vidéos retenues ici contournent le tri IA.
SHOW_FILTERS = [
    {
        "name": "SBSKPOP X INKIGAYO",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCS_hnpJLQTvBkqALgapi_4g",
        "keywords": ["UP코노2", "UPCONO2"],
        "tag": "RESCENE (May & Zena MC)",
    },
]


# ---------- Historique ----------
def load_seen() -> dict[str, str]:
    if not SEEN_FILE.exists():
        return {}
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if isinstance(data, list):  # ancien format : liste d'IDs
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        return {vid: now for vid in data}
    return data if isinstance(data, dict) else {}


def save_seen(seen: dict[str, str]) -> None:
    limit = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_DAYS)
    kept = {}
    for vid, ts in seen.items():
        try:
            if dt.datetime.fromisoformat(ts) < limit:
                continue
        except ValueError:
            pass
        kept[vid] = ts
    SEEN_FILE.write_text(
        json.dumps(kept, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


# ---------- Sources ----------
def resolve_channels(api_key: str) -> dict[str, str]:
    """Convertit les handles en ID de chaîne (1 unité par handle, une seule
    fois : le résultat est mis en cache dans channel_ids.json)."""
    cache: dict[str, str] = {}
    if CHANNELS_CACHE.exists():
        try:
            cache = json.loads(CHANNELS_CACHE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    changed = False
    for ref, _ in OFFICIAL_CHANNELS:
        if ref in cache:
            continue
        if ref.startswith("UC"):
            cache[ref] = ref
            changed = True
            continue
        try:
            resp = requests.get(
                "https://www.googleapis.com/youtube/v3/channels",
                params={"part": "id", "forHandle": ref, "key": api_key},
                timeout=20,
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"[officiel] résolution impossible pour {ref} : {e}", file=sys.stderr)
            continue
        items = resp.json().get("items", [])
        if items:
            cache[ref] = items[0]["id"]
            changed = True
        else:
            print(f"[officiel] handle introuvable : {ref}", file=sys.stderr)
    if changed:
        CHANNELS_CACHE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    return cache


def fetch_official_channels(api_key: str, hours_back: int = HOURS_BACK) -> list[dict]:
    """Flux RSS des chaînes officielles (0 unité de quota par flux)."""
    ids = resolve_channels(api_key)
    limit = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_back)
    videos = []
    for ref, tag in OFFICIAL_CHANNELS:
        cid = ids.get(ref)
        if not cid:
            continue
        try:
            resp = requests.get(
                f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}", timeout=20
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"[officiel] {ref} : {e}", file=sys.stderr)
            continue
        parsed = feedparser.parse(resp.content)
        channel = parsed.feed.get("title", ref)
        for entry in parsed.entries:
            vid_id = getattr(entry, "yt_videoid", "")
            if not vid_id or not getattr(entry, "published_parsed", None):
                continue
            published = dt.datetime(*entry.published_parsed[:6], tzinfo=dt.timezone.utc)
            if published < limit:
                continue
            video = {
                "id": vid_id,
                "title": getattr(entry, "title", ""),
                "channel": channel,
                "description": getattr(entry, "summary", ""),
                "url": f"https://www.youtube.com/watch?v={vid_id}",
            }
            groups = [tag] if tag else detect_groups(video)
            if groups:
                video["groups"] = groups
                videos.append(video)
    return videos


def fetch_targeted_shows() -> list[dict]:
    videos = []
    for cfg in SHOW_FILTERS:
        resp = requests.get(cfg["url"], timeout=20)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        keywords = [kw.lower() for kw in cfg["keywords"]]
        for entry in parsed.entries:
            vid_id = getattr(entry, "yt_videoid", "")
            title = getattr(entry, "title", "")
            summary = getattr(entry, "summary", "")
            if vid_id and any(kw in f"{title} {summary}".lower() for kw in keywords):
                videos.append({
                    "id": vid_id,
                    "title": title,
                    "channel": cfg["name"],
                    "groups": [cfg["tag"]],
                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                })
    return videos


def search_recent_videos(api_key: str, hours_back: int = HOURS_BACK) -> list[dict]:
    published_after = (
        dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_back)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {
        "part": "snippet",
        "q": QUERY_OR,
        "type": "video",
        "order": "date",
        "publishedAfter": published_after,
        "maxResults": 50,
        "key": api_key,
    }
    if REGION_CODE:
        params["regionCode"] = REGION_CODE
    if RELEVANCE_LANGUAGE:
        params["relevanceLanguage"] = RELEVANCE_LANGUAGE
    url = "https://www.googleapis.com/youtube/v3/search"
    videos = []
    for page in range(MAX_PAGES):  # 2e page seulement si la 1re est pleine (+100 unités)
        resp = requests.get(url, params=params, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
        for item in payload.get("items", []):
            vid_id = item.get("id", {}).get("videoId")
            if not vid_id:
                continue
            sn = item.get("snippet", {})
            channel = html.unescape(sn.get("channelTitle", ""))
            if channel.strip().lower() in IGNORED_LOWER | BLOCKED_LOWER:
                continue
            videos.append({
                "id": vid_id,
                "title": html.unescape(sn.get("title", "")),
                "channel": channel,
                "channel_id": sn.get("channelId", ""),
                "description": html.unescape(sn.get("description", "")),
                "url": f"https://www.youtube.com/watch?v={vid_id}",
            })
        token = payload.get("nextPageToken")
        if not token:
            break
        params["pageToken"] = token
    return videos


def filter_korean_audience(api_key: str, videos: list[dict]) -> list[dict]:
    """Garde les chaînes coréennes (pays KR ou hangul dans le nom) au-dessus de
    MIN_SUBSCRIBERS, plus les chaînes de confiance (channels.list : 1 unité par
    lot de 50 chaînes). Compteur masqué = refusé."""
    ids = sorted({v["channel_id"] for v in videos if v.get("channel_id")})
    info: dict[str, dict] = {}
    for i in range(0, len(ids), 50):
        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet,statistics", "id": ",".join(ids[i:i + 50]), "key": api_key},
            timeout=20,
        )
        resp.raise_for_status()
        for ch in resp.json().get("items", []):
            st = ch.get("statistics", {})
            subs = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))
            info[ch["id"]] = {"country": ch.get("snippet", {}).get("country", ""), "subs": subs}
    kept = []
    for v in videos:
        if v["channel"].strip().lower() in TRUSTED_LOWER:
            kept.append(v)
            continue
        meta = info.get(v.get("channel_id"), {})
        korean = meta.get("country") == "KR" or bool(HANGUL_RE.search(v["channel"]))
        big = meta.get("subs") is not None and meta["subs"] >= MIN_SUBSCRIBERS
        if korean and big:
            kept.append(v)
        else:
            print(f"[rejeté] {v['channel']} | pays={meta.get('country') or '?'} | "
                  f"abonnés={meta.get('subs')} | coréen={korean} | {v['title'][:40]}")
    return kept


def filter_by_duration(api_key: str, videos: list[dict]) -> list[dict]:
    """Garde les vidéos de plus de MIN_DURATION_SECONDS (videos.list : 1 unité
    par lot de 50). Les lives/premières sans durée (P0D) sont écartés."""
    ids = [v["id"] for v in videos]
    durations: dict[str, int] = {}
    for i in range(0, len(ids), 50):
        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "contentDetails", "id": ",".join(ids[i:i + 50]), "key": api_key},
            timeout=20,
        )
        resp.raise_for_status()
        for item in resp.json().get("items", []):
            m = DURATION_RE.fullmatch(item["contentDetails"].get("duration", ""))
            if m:
                h, mn, s = (int(x or 0) for x in m.groups())
                durations[item["id"]] = h * 3600 + mn * 60 + s
    kept = []
    for v in videos:
        d = durations.get(v["id"], 0)
        if d > MIN_DURATION_SECONDS:
            kept.append(v)
        else:
            print(f"[trop court] {v['channel']} | {d // 60}:{d % 60:02d} | {v['title'][:40]}")
    return kept


def detect_groups(video: dict) -> list[str]:
    text = f'{video["title"]} {video["channel"]} {video.get("description", "")}'
    return [g for g, pat in GROUP_PATTERNS.items() if pat.search(text)]


# ---------- Tri IA ----------
def filter_with_ai(videos: list[dict]) -> list[dict]:
    """L'IA renvoie des IDs + un nom de groupe ; les liens restent ceux de Python."""
    client = genai.Client()  # lit GEMINI_API_KEY
    by_id = {v["id"]: v for v in videos}
    compact = [
        {"id": v["id"], "title": v["title"], "channel": v["channel"],
         "groups_detected": v["groups"]}
        for v in videos
    ]
    prompt = (
        "Tu filtres des vidéos YouTube pour une veille K-pop. Le but : ne garder "
        "que les contenus qui concernent vraiment l'un des groupes de "
        "'groups_detected', publiés par une source coréenne liée à la K-pop ou à "
        "la musique (média, émission musicale ou TV, label, chaîne de fancams, "
        "chaîne de danse ou de musique).\n"
        "GARDE : clips, teasers, performances, émissions, interviews, "
        "apparitions TV, fancams, contenus officiels.\n"
        "ÉCARTE : les créateurs ou chaînes sans lien avec la K-pop (sport, "
        "patinage, humour, vlogs, jeux, lifestyle, etc.) qui ne font que citer "
        "ou reprendre le groupe ou son nom en hashtag, les simples mentions, "
        "les réactions, les covers amateurs et le clickbait. Un hashtag du "
        "groupe dans le titre ne suffit pas : le sujet de la vidéo doit être "
        "le groupe. Dans le doute sur un créateur extérieur, écarte.\n"
        "Renvoie la liste JSON des vidéos retenues avec leur `id` et le nom du "
        "`group` principal concerné.\n\n"
        f"{json.dumps(compact, ensure_ascii=False)}"
    )
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=list[FilteredVideo],
        ),
    )
    result = []
    for item in json.loads(response.text or "[]"):
        vid = by_id.get(item.get("id"))
        if vid:
            kept = dict(vid)
            kept["groups"] = [item.get("group") or ", ".join(vid["groups"])]
            result.append(kept)
    return result


# ---------- Notification ----------
def build_text(videos: list[dict]) -> str:
    return "\n\n".join(
        f'**[{", ".join(v["groups"])}]** sur *{v["channel"]}* — {v["title"]}\n{v["url"]}'
        for v in videos
    )


def send_webhook(webhook_url: str, text: str) -> None:
    if not webhook_url:
        print(text)
        return
    chunk = ""
    for block in text.split("\n\n"):
        block = block[:1900]
        if chunk and len(chunk) + len(block) + 2 > 1900:
            requests.post(webhook_url, json={"content": chunk}, timeout=15).raise_for_status()
            chunk = ""
        chunk = f"{chunk}\n\n{block}" if chunk else block
    if chunk:
        requests.post(webhook_url, json={"content": chunk}, timeout=15).raise_for_status()


# ---------- Main ----------
def main() -> None:
    yt_key = os.environ["YOUTUBE_API_KEY"]
    webhook_url = os.environ.get("NOTIFY_WEBHOOK_URL", "")
    seen = load_seen()
    errors = []

    # Sources indépendantes : une panne de l'une ne bloque pas les autres.
    # 1) Chaînes officielles (groupes + TV coréennes) en premier
    try:
        official_videos = fetch_official_channels(yt_key)
    except Exception as e:
        errors.append(f"officiel : {e}")
        official_videos = []
    try:
        rss_videos = fetch_targeted_shows()
    except Exception as e:
        errors.append(f"RSS : {e}")
        rss_videos = []
    try:
        search_videos = search_recent_videos(yt_key)
    except Exception as e:
        errors.append(f"search.list : {e}")
        search_videos = []

    official_new = {v["id"]: v for v in official_videos if v["id"] not in seen}
    rss_new = {
        v["id"]: v for v in rss_videos
        if v["id"] not in seen and v["id"] not in official_new
    }
    search_new = {
        v["id"]: v for v in search_videos
        if v["id"] not in seen and v["id"] not in official_new and v["id"] not in rss_new
    }

    # Chaînes officielles : durée > 5 min seulement (pas de tri IA)
    selected_official = list(official_new.values())
    print(f"[debug] {len(official_videos)} officielles récentes, "
          f"{len(selected_official)} nouvelles")
    if selected_official:
        try:
            selected_official = filter_by_duration(yt_key, selected_official)
            print(f"[debug] {len(selected_official)} officielles après durée > 5 min")
        except Exception as e:  # on garde les vidéos, mais l'erreur reste visible
            errors.append(f"videos.list (officiel) : {e}")

    # Recherche : pré-filtre local, puis chaînes coréennes + audience, puis durée, puis tri IA
    candidates = []
    for v in search_new.values():
        v["groups"] = detect_groups(v)
        if v["groups"]:
            candidates.append(v)
    print(f"[debug] {len(search_videos)} bruts, {len(search_new)} nouveaux, "
          f"{len(candidates)} avec groupe détecté")

    if candidates:
        try:
            candidates = filter_korean_audience(yt_key, candidates)
            print(f"[debug] {len(candidates)} après chaînes coréennes")
        except Exception as e:  # on garde les candidats, mais l'erreur reste visible
            errors.append(f"channels.list : {e}")

    if candidates:
        try:
            candidates = filter_by_duration(yt_key, candidates)
            print(f"[debug] {len(candidates)} après durée > 5 min")
        except Exception as e:  # on garde les candidats, mais l'erreur reste visible
            errors.append(f"videos.list : {e}")

    selected_search = candidates
    if candidates:
        try:
            selected_search = filter_with_ai(candidates)
            print(f"[debug] {len(selected_search)} après tri IA")
        except Exception as e:
            print(f"Tri IA indisponible ({e}), envoi de la liste brute.", file=sys.stderr)

    # Ordre d'envoi : officielles d'abord, puis émissions ciblées, puis recherche
    selected = selected_official + list(rss_new.values()) + selected_search

    if selected:
        try:
            send_webhook(webhook_url, build_text(selected))
        except requests.RequestException as e:
            # Rien n'est marqué comme vu : nouvel essai au prochain passage
            print(f"Échec de la notification : {e}", file=sys.stderr)
            sys.exit(1)

    now = dt.datetime.now(dt.timezone.utc).isoformat()
    for vid in list(official_new) + list(rss_new) + list(search_new):
        seen[vid] = now
    save_seen(seen)

    print(f"{len(official_new)} officielles ({len(selected_official)} retenues), "
          f"{len(rss_new)} RSS, {len(search_new)} recherche ({len(candidates)} candidates), "
          f"{len(selected)} envoyées.")
    if errors:
        for err in errors:
            print(f"Erreur source -> {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
