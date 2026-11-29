"""Veille des membres de 15 groupes K-pop (second script).

Réutilise l'historique, le webhook et les réglages d'audience de veille_kpop.py.
Conçu pour tourner 2 fois par jour (voir veille_membres.yml).
Les noms de la liste MEMBERS sont cherchés seuls : le filtre "chaîne coréenne +
abonnés" puis Gemini font le tri.
"""
import datetime as dt
import html
import json
import os
import re
import sys

import requests
from google import genai
from google.genai import types

import veille_kpop as base

HOURS_BACK = 13             # 2 passages par jour (toutes les 12 h) + marge
MAX_PAGES = 2               # 50 résultats par page
MAX_QUERY_CHARS = 450       # limite YouTube : 500 caractères par requête
MIN_SUBSCRIBERS = base.MIN_SUBSCRIBERS   # même seuil que le script principal
REGION_CODE = "KR"          # oriente les résultats vers la Corée (None pour désactiver)
RELEVANCE_LANGUAGE = "ko"   # oriente vers le contenu coréen (None pour désactiver)

HANGUL_RE = re.compile(r"[가-힣]")
PARTICLES = ("이랑|이는|이가|이도|이의|이를|이와|이에게|이한테|에게|한테|에서|부터|까지|으로|"
             "은|는|이|가|을|를|의|와|과|도|만|랑|에|로")


def M(group: str, name: str, *terms: str, common: bool = False) -> dict:
    """common=True : nom très courant. Il est cherché dans une requête à part
    (pour ne pas évincer les noms rares) et détecté seulement dans le titre
    et le nom de la chaîne (pas dans la description)."""
    return {"group": group, "name": name, "terms": list(terms), "common": common}


# Les noms en lettres latines ne sont gardés que lorsqu'ils sont distinctifs.
MEMBERS = [
    # BABYMONSTER
    M("BABYMONSTER", "Ruka", "Ruka", "루카"),
    M("BABYMONSTER", "Asa", "Asa", "아사"),
    M("BABYMONSTER", "Pharita", "Pharita", "파리타"),
    M("BABYMONSTER", "Ahyeon", "Ahyeon", "아현", common=True),
    M("BABYMONSTER", "Rami", "라미", common=True),
    M("BABYMONSTER", "Rora", "로라", common=True),
    M("BABYMONSTER", "Chiquita", "치키타"),
    # ILLIT
    M("ILLIT", "Yunah", "노윤아"),
    M("ILLIT", "Minju", "박민주"),
    M("ILLIT", "Wonhee", "Wonhee", "원희"),
    M("ILLIT", "Iroha", "Iroha", "이로하"),
    # RESCENE
    M("RESCENE", "Zena", "Zena", "제나"),
    M("RESCENE", "Woni", "Woni", "원이", common=True),
    M("RESCENE", "Liv", "리브", common=True),
    M("RESCENE", "Minami", "Minami", "미나미"),
    M("RESCENE", "May", "메이", common=True),
    # NMIXX
    M("NMIXX", "Haewon", "Haewon", "해원"),
    M("NMIXX", "Sullyoon", "Sullyoon", "설윤"),
    M("NMIXX", "Kyujin", "Kyujin", "규진"),
    M("NMIXX", "Jiwoo", "김지우"),
    M("NMIXX", "Lily", "릴리", common=True),
    # aespa
    M("aespa", "Karina", "카리나"),
    M("aespa", "Ningning", "Ningning", "닝닝"),
    M("aespa", "Giselle", "지젤", common=True),
    M("aespa", "Winter", "윈터", common=True),
    # OURBIRTHDAY
    M("OURBIRTHDAY", "Kuk Chorok", "국초록"),
    M("OURBIRTHDAY", "Shin Hyewon", "신혜원"),
    M("OURBIRTHDAY", "Cho Hyejin", "조혜진"),
    M("OURBIRTHDAY", "Achiraya", "아치라야"),
    # ALLDAY PROJECT
    M("ALLDAY PROJECT", "Woochan", "조우찬"),
    M("ALLDAY PROJECT", "Youngseo", "이영서"),
    M("ALLDAY PROJECT", "Bailey", "베일리"),
    M("ALLDAY PROJECT", "Tarzzan", "타잔"),
    # MEOVV
    M("MEOVV", "Gawon", "가원", common=True),
    M("MEOVV", "Narin", "나린", common=True),
    M("MEOVV", "Anna", "안나", common=True),
    M("MEOVV", "Ella", "엘라", common=True),
    M("MEOVV", "Sooin", "Sooin", "수인", common=True),
    # (G)I-DLE
    M("(G)I-DLE", "Miyeon", "미연", common=True),
    M("(G)I-DLE", "Minnie", "민니", common=True),
    M("(G)I-DLE", "Soyeon", "전소연"),
    M("(G)I-DLE", "Yuqi", "Yuqi", "우기", common=True),
    M("(G)I-DLE", "Shuhua", "Shuhua", "슈화"),
    # LE SSERAFIM
    M("LE SSERAFIM", "Kim Chaewon", "김채원"),
    M("LE SSERAFIM", "Huh Yunjin", "허윤진"),
    M("LE SSERAFIM", "Hong Eunchae", "홍은채"),
    M("LE SSERAFIM", "Kazuha", "Kazuha", "카즈하"),
    # ITZY
    M("ITZY", "Yeji", "예지", common=True),
    M("ITZY", "Lia", "리아", common=True),
    M("ITZY", "Chaeryeong", "Chaeryeong", "채령", common=True),
    M("ITZY", "Ryujin", "Ryujin", "류진"),
    M("ITZY", "Yuna", "신유나"),
    # izna
    M("izna", "Bang Jeemin", "방지민"),
    M("izna", "Choi Jungeun", "최정은"),
    M("izna", "Jeong Saebi", "정세비"),
    # Hearts2Hearts
    M("Hearts2Hearts", "Juun", "주은", common=True),
    M("Hearts2Hearts", "Ye-on", "예온", common=True),
    M("Hearts2Hearts", "Yuha", "유하", common=True),
    M("Hearts2Hearts", "A-na", "에이나", common=True),
    M("Hearts2Hearts", "Carmen", "카르멘", common=True),
    M("Hearts2Hearts", "Stella", "스텔라", common=True),
    M("Hearts2Hearts", "Ian", "이안", common=True),
    # EVERGLOW
    M("EVERGLOW", "Sihyeon", "Sihyeon", "시현"),
    M("EVERGLOW", "Aisha", "아샤"),
    # TUIDE
    M("TUIDE", "Seohee", "서희", common=True),
    M("TUIDE", "Seoyeon", "서연", common=True),
    M("TUIDE", "Jia", "지아", common=True),
    M("TUIDE", "Seah", "세아", common=True),
    M("TUIDE", "Saki", "사키", common=True),
    M("TUIDE", "Elena", "엘레나", common=True),
]


def term_pattern(term: str) -> str:
    if HANGUL_RE.search(term):
        # Pas collé à d'autres syllabes (서연대, 이안류...), mais accepté avec une
        # particule (서연이, 서연의...)
        return (rf"(?<![가-힣]){re.escape(term)}"
                rf"(?:(?![가-힣])|(?=(?:{PARTICLES})(?![가-힣])))")
    return rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])"


for m in MEMBERS:
    m["re"] = re.compile("|".join(term_pattern(t) for t in m["terms"]), re.IGNORECASE)


# ---------- Requêtes ----------

def build_queries() -> list[str]:
    """Noms rares d'abord, noms courants ensuite, découpés sous 450 caractères."""
    queries = []
    for common in (False, True):
        terms = []
        for m in MEMBERS:
            if m["common"] == common:
                terms += m["terms"]
        terms = list(dict.fromkeys(terms))
        current = ""
        for t in terms:
            piece = f'"{t}"'
            if current and len(current) + 1 + len(piece) > MAX_QUERY_CHARS:
                queries.append(current)
                current = piece
            else:
                current = f"{current}|{piece}" if current else piece
        if current:
            queries.append(current)
    return queries


def search_query(api_key: str, query: str) -> tuple[list[dict], bool]:
    """Retourne (vidéos, saturé). saturé = il restait d'autres pages au-delà du plafond."""
    published_after = (
        dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=HOURS_BACK)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {
        "part": "snippet",
        "q": query,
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

    videos, saturated = [], False
    for page in range(MAX_PAGES):
        resp = requests.get("https://www.googleapis.com/youtube/v3/search", params=params, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
        for item in payload.get("items", []):
            vid_id = item.get("id", {}).get("videoId")
            if not vid_id:
                continue
            sn = item.get("snippet", {})
            videos.append({
                "id": vid_id,
                "title": html.unescape(sn.get("title", "")),
                "channel": html.unescape(sn.get("channelTitle", "")),
                "channel_id": sn.get("channelId", ""),
                "description": html.unescape(sn.get("description", "")),
                "url": f"https://www.youtube.com/watch?v={vid_id}",
            })
        token = payload.get("nextPageToken")
        if not token:
            break
        if page == MAX_PAGES - 1:
            saturated = True
        params["pageToken"] = token
    return videos, saturated


# ---------- Détection locale ----------

def detect_members(video: dict) -> list[dict]:
    short = f'{video["title"]} {video["channel"]}'
    full = f'{short} {video.get("description", "")}'
    return [m for m in MEMBERS if m["re"].search(short if m["common"] else full)]


# ---------- Chaînes coréennes + audience ----------

def filter_korean_audience(api_key: str, videos: list[dict]) -> list[dict]:
    """Garde les chaînes coréennes (pays KR ou hangul dans le nom) au-dessus du seuil
    d'abonnés, plus les chaînes de confiance. Compteur masqué = refusé."""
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
        if v["channel"].strip().lower() in base.TRUSTED_LOWER:
            kept.append(v)
            continue
        meta = info.get(v.get("channel_id"), {})
        korean = meta.get("country") == "KR" or bool(HANGUL_RE.search(v["channel"]))
        big = meta.get("subs") is not None and meta["subs"] >= MIN_SUBSCRIBERS
        if korean and big:
            kept.append(v)
    return kept


# ---------- Tri IA ----------

def label(v: dict) -> str:
    return ", ".join(f'{m["group"]} - {m["name"]}' for m in v["members"][:3])


def filter_with_ai(videos: list[dict]) -> list[dict]:
    client = genai.Client()  # lit GEMINI_API_KEY
    by_id = {v["id"]: v for v in videos}
    compact = [
        {"id": v["id"], "title": v["title"], "channel": v["channel"],
         "idols_detected": [f'{m["name"]} ({m["group"]})' for m in v["members"]]}
        for v in videos
    ]
    prompt = (
        "Tu filtres des vidéos YouTube pour suivre des idoles K-pop. Garde "
        "uniquement les vidéos dont le sujet est une des idoles de "
        "'idols_detected' en tant qu'idole (fancams, focus cams, performances, "
        "apparitions TV et émissions, interviews, contenus de médias ou de chaînes "
        "musicales). ÉCARTE les homonymes (acteurs, chanteurs d'autres groupes, "
        "personnes ou personnages portant le même nom ou prénom, mots courants), "
        "les créateurs hors K-pop qui ne font que citer un nom, les réactions, les "
        "covers amateurs et le clickbait. Dans le doute, écarte. "
        "Renvoie la liste JSON des vidéos retenues avec leur `id` et dans `group` "
        "l'idole concernée sous la forme \"Groupe - Nom\".\n\n"
        f"{json.dumps(compact, ensure_ascii=False)}"
    )
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=list[base.FilteredVideo],
        ),
    )
    result = []
    for item in json.loads(response.text or "[]"):
        vid = by_id.get(item.get("id"))
        if vid:
            kept = dict(vid)
            kept["groups"] = [item.get("group") or label(vid)]
            result.append(kept)
    return result


# ---------- Main ----------

def main() -> None:
    yt_key = os.environ["YOUTUBE_API_KEY"]
    webhook_url = os.environ.get("NOTIFY_WEBHOOK_MEMBRES") or os.environ.get("NOTIFY_WEBHOOK_URL", "")
    seen = base.load_seen()  # partagé avec veille_kpop.py : pas de doublons entre les deux
    errors = []

    found: dict[str, dict] = {}
    for q in build_queries():
        try:
            videos, saturated = search_query(yt_key, q)
            found_before = len(found)
            for v in videos:
                found.setdefault(v["id"], v)
            print(f"Requête ({len(q)} car.) : {len(videos)} résultats, {len(found) - found_before} nouveaux"
                  + (" -- SATURÉE : des vidéos ont pu être évincées" if saturated else ""))
        except Exception as e:
            errors.append(f"recherche ({q[:40]}...) : {e}")

    skip = base.IGNORED_LOWER | base.BLOCKED_LOWER
    new_videos = {
        vid: v for vid, v in found.items()
        if vid not in seen and v["channel"].strip().lower() not in skip
    }

    candidates = []
    for v in new_videos.values():
        v["members"] = detect_members(v)
        if v["members"]:
            candidates.append(v)

    if candidates:
        try:
            candidates = filter_korean_audience(yt_key, candidates)
        except Exception as e:  # on garde les candidats, l'erreur reste visible
            errors.append(f"channels.list : {e}")

    selected = candidates
    if candidates:
        try:
            selected = filter_with_ai(candidates)
        except Exception as e:
            print(f"Tri IA indisponible ({e}), envoi de la liste brute.", file=sys.stderr)
            for v in selected:
                v["groups"] = [label(v)]

    if selected:
        try:
            base.send_webhook(webhook_url, base.build_text(selected))
        except requests.RequestException as e:
            print(f"Échec de la notification : {e}", file=sys.stderr)
            sys.exit(1)

    now = dt.datetime.now(dt.timezone.utc).isoformat()
    for vid in new_videos:
        seen[vid] = now
    base.save_seen(seen)

    print(f"Membres : {len(found)} trouvées, {len(new_videos)} nouvelles, "
          f"{len(candidates)} candidates (après filtre chaînes), {len(selected)} envoyées.")

    if errors:
        for err in errors:
            print(f"Erreur source -> {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
