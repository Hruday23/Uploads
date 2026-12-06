import json
import os
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytz
from google import genai
from google.genai import types
from google.oauth2 import service_account as gdrive_sa
from google.oauth2.credentials import Credentials as UserCredentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

IST = pytz.timezone("Asia/Kolkata")
STATE_FILE = Path("posted_state.json")
LOG_FILE = Path("schedule_log.json")
BATCH_SIZE = 3

GAME_TAG_MAP = {
    "gta 6": {
        "hashtags": ["#gta6", "#gtavi", "#vicecity", "#leonida", "#gta6gameplay"],
        "tags": ["gta 6", "gta vi", "grand theft auto 6", "vice city", "leonida", "lucia and jason", "gta 6 shorts"],
    },
    "gta 5": {
        "hashtags": ["#gta5", "#gtav", "#gta5online", "#lossantos", "#gtavgameplay"],
        "tags": ["gta 5", "gta v", "grand theft auto v", "gta 5 online", "los santos", "trevor philips", "gta 5 shorts"],
    },
    "gta 4": {
        "hashtags": ["#gta4", "#gtaiv", "#libertycity", "#nikobellic", "#gta4gameplay"],
        "tags": ["gta 4", "gta iv", "grand theft auto iv", "liberty city", "niko bellic", "gta 4 shorts"],
    },
    "gta san andreas": {
        "hashtags": ["#gtasanandreas", "#gtasa", "#cj", "#grovestreet", "#sanandreas"],
        "tags": ["gta san andreas", "gta sa", "grand theft auto san andreas", "carl johnson", "grove street", "gta san andreas mods"],
    },
    "gta vice city": {
        "hashtags": ["#gtavicecity", "#vicecity", "#tommyvercetti", "#gtavc"],
        "tags": ["gta vice city", "gta vc", "grand theft auto vice city", "tommy vercetti", "vice city"],
    },
    "gta 3": {
        "hashtags": ["#gta3", "#gtaiii", "#libertycity", "#claude"],
        "tags": ["gta 3", "gta iii", "grand theft auto 3", "liberty city"],
    },
    "mixed gta": {
        "hashtags": ["#gta", "#gtacomparison", "#gtaclips", "#rockstargames", "#gtagaming"],
        "tags": ["gta", "grand theft auto", "gta comparison", "gta evolution", "rockstar games", "gta shorts"],
    },
}

GAME_ALIASES = {
    "gta vi": "gta 6",
    "grand theft auto 6": "gta 6",
    "grand theft auto vi": "gta 6",
    "gta v": "gta 5",
    "gtav": "gta 5",
    "grand theft auto 5": "gta 5",
    "grand theft auto v": "gta 5",
    "gta online": "gta 5",
    "gta iv": "gta 4",
    "gtaiv": "gta 4",
    "grand theft auto 4": "gta 4",
    "grand theft auto iv": "gta 4",
    "gta sa": "gta san andreas",
    "gtasa": "gta san andreas",
    "san andreas": "gta san andreas",
    "grand theft auto san andreas": "gta san andreas",
    "gta vc": "gta vice city",
    "gtavc": "gta vice city",
    "vice city": "gta vice city",
    "grand theft auto vice city": "gta vice city",
    "gta iii": "gta 3",
    "grand theft auto 3": "gta 3",
}


def normalize_game_key(raw_game: str) -> str:
    cleaned = raw_game.strip().lower()
    if cleaned in GAME_TAG_MAP:
        return cleaned
    if cleaned in GAME_ALIASES:
        return GAME_ALIASES[cleaned]
    for alias, canonical in GAME_ALIASES.items():
        if alias in cleaned:
            return canonical
    return "mixed gta"


def load_json(path: Path, default: dict) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    return default


def save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def get_drive_service():
    sa_info = json.loads(os.environ["GDRIVE_SERVICE_ACCOUNT_JSON"])
    creds = gdrive_sa.Credentials.from_service_account_info(
        sa_info, scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    return build("drive", "v3", credentials=creds)


def get_youtube_service():
    token_info = json.loads(os.environ["YT_TOKEN_JSON"])
    creds = UserCredentials.from_authorized_user_info(
        token_info, scopes=["https://www.googleapis.com/auth/youtube.upload"]
    )
    return build("youtube", "v3", credentials=creds)


def list_unposted_videos(drive_service, folder_id: str, posted_ids: set[str], limit: int) -> list[dict]:
    query = f"'{folder_id}' in parents and trashed = false and mimeType contains 'video/'"
    files = []
    page_token = None
    while True:
        results = (
            drive_service.files()
            .list(
                q=query,
                pageSize=250,
                orderBy="name",
                fields="nextPageToken, files(id, name, mimeType)",
                pageToken=page_token,
            )
            .execute()
        )
        files.extend(results.get("files", []))
        page_token = results.get("nextPageToken")
        if not page_token:
            break

    return [f for f in files if f["id"] not in posted_ids][:limit]


def download_drive_file(drive_service, file_id: str, dest_path: Path) -> None:
    request = drive_service.files().get_media(fileId=file_id)
    with open(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def plan_daily_slots(client: genai.Client, now_ist: datetime, video_names: list[str]) -> dict:
    weekday_name = now_ist.strftime("%A")
    date_str = now_ist.strftime("%Y-%m-%d")
    current_hm = now_ist.strftime("%H:%M")

    prompt = (
        f"Today is {weekday_name}, {date_str} in Asia/Kolkata (IST). Current time is {current_hm} IST. "
        f"We are scheduling {len(video_names)} Grand Theft Auto YouTube Shorts ({', '.join(video_names)}) for TODAY. "
        "Pick 3 distinct publish times in 24-hour HH:MM IST format tailored to THIS exact day of the week "
        "(explain how Monday work/commute/night watch patterns differ from mid-week or Saturday/Sunday gaming traffic). "
        "Each time MUST be at least 30 minutes after current IST time, between 07:30 and 23:30 IST, "
        "and separated by at least 90 minutes. Justify today's schedule clearly."
    )

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema={
                "type": "OBJECT",
                "properties": {
                    "day_strategy_justification": {"type": "STRING"},
                    "slots": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "time_ist": {"type": "STRING"},
                                "slot_reason": {"type": "STRING"},
                            },
                            "required": ["time_ist", "slot_reason"],
                        },
                    },
                },
                "required": ["day_strategy_justification", "slots"],
            },
        ),
    )
    plan = json.loads(response.text)

    fallback_hours = [(12, 0), (17, 30), (21, 15)]
    validated_slots = []
    min_allowed = now_ist + timedelta(minutes=30)

    for idx in range(len(video_names)):
        chosen_dt = None
        reason = "Default peak window"
        if idx < len(plan.get("slots", [])):
            raw_slot = plan["slots"][idx]
            reason = raw_slot.get("slot_reason", reason)
            try:
                hh, mm = map(int, raw_slot["time_ist"].strip().split(":")[:2])
                candidate = IST.localize(datetime(now_ist.year, now_ist.month, now_ist.day, hh, mm, 0))
                if candidate >= min_allowed:
                    chosen_dt = candidate
            except Exception:
                chosen_dt = None

        if chosen_dt is None:
            fh, fm = fallback_hours[idx % len(fallback_hours)]
            candidate = IST.localize(datetime(now_ist.year, now_ist.month, now_ist.day, fh, fm, 0))
            if candidate < min_allowed:
                candidate = min_allowed + timedelta(hours=idx * 2)
            chosen_dt = candidate

        if validated_slots and chosen_dt <= validated_slots[-1]["dt"]:
            chosen_dt = validated_slots[-1]["dt"] + timedelta(minutes=95)

        validated_slots.append({
            "dt": chosen_dt,
            "time_ist": chosen_dt.strftime("%H:%M"),
            "publish_at_utc": chosen_dt.astimezone(pytz.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slot_reason": reason,
        })

    return {
        "date_ist": date_str,
        "weekday": weekday_name,
        "day_strategy_justification": plan.get("day_strategy_justification", ""),
        "slots": validated_slots,
    }


def analyze_video_with_gemini(client: genai.Client, video_path: Path, filename: str, slot_info: dict) -> dict:
    uploaded = client.files.upload(file=str(video_path))
    try:
        while uploaded.state.name == "PROCESSING":
            time.sleep(5)
            uploaded = client.files.get(name=uploaded.name)

        if uploaded.state.name != "ACTIVE":
            raise RuntimeError(f"Gemini video processing failed with state: {uploaded.state.name}")

        prompt = (
            f"Analyze this Grand Theft Auto Short video (file: {filename}), scheduled for {slot_info['time_ist']} IST. "
            "1) Identify WHICH exact GTA game appears in the clip from graphics, HUD, map, characters, and audio: "
            "'GTA 6', 'GTA 5', 'GTA 4', 'GTA San Andreas', 'GTA Vice City', 'GTA 3', or 'Mixed GTA'. "
            "Do NOT claim GTA 6 unless the clip genuinely shows GTA 6.\n"
            "2) Detect the primary spoken/on-screen language (e.g., English, Hindi, Spanish) and write the title and description "
            "in that same language (use natural Hinglish if Hindi voiceover is used).\n"
            "Return JSON with:\n"
            "- 'detected_game': Exact game name from the list above\n"
            "- 'title': Scroll-stopping Shorts caption/title under 70 characters\n"
            "- 'description': 2 concise punchy sentences describing the clip + 1-line CTA to subscribe for 3 daily GTA Shorts\n"
            "- 'tags': Up to 8 scene-specific YouTube tags without '#'\n"
            "- 'hashtags': Up to 4 scene-specific hashtags starting with '#'"
        )

        models_to_try = ["gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-3.5-flash"]
        response = None
        last_err = None
        for model_name in models_to_try:
            for attempt in range(4):
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=[uploaded, prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema={
                                "type": "OBJECT",
                                "properties": {
                                    "detected_game": {"type": "STRING"},
                                    "title": {"type": "STRING"},
                                    "description": {"type": "STRING"},
                                    "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
                                    "hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
                                },
                                "required": ["detected_game", "title", "description", "tags", "hashtags"],
                            },
                        ),
                    )
                    break
                except Exception as exc:
                    last_err = exc
                    msg = str(exc)
                    if ("503" in msg or "UNAVAILABLE" in msg or "429" in msg or "RESOURCE_EXHAUSTED" in msg) and attempt < 3:
                        wait_sec = 5 * (2 ** attempt)
                        print(f"Model {model_name} busy ({attempt + 1}/4); retrying in {wait_sec}s...")
                        time.sleep(wait_sec)
                        continue
                    break
            if response is not None:
                break
        if response is None:
            raise last_err
        data = json.loads(response.text)
    finally:
        try:
            client.files.delete(name=uploaded.name)
        except Exception:
            pass

    game_key = normalize_game_key(data.get("detected_game", ""))
    game_preset = GAME_TAG_MAP[game_key]

    merged_hashtags = []
    for tag in ["#Shorts"] + game_preset["hashtags"] + data.get("hashtags", []) + ["#eviwibe", "#exoticniche"]:
        clean = tag.strip()
        if not clean:
            continue
        if not clean.startswith("#"):
            clean = "#" + clean
        if clean.lower() not in {h.lower() for h in merged_hashtags}:
            merged_hashtags.append(clean)

    full_description = f"{data['description'].strip()}\n\n{' '.join(merged_hashtags[:10])}".strip()
    title = data["title"].strip()[:100]

    clean_tags = []
    for t in game_preset["tags"] + ["gta shorts", "rockstar games"] + data.get("tags", []) + ["eviwibe", "exoticniche"]:
        item = t.lstrip("#").strip()[:30]
        if item and item.lower() not in {x.lower() for x in clean_tags}:
            clean_tags.append(item)

    return {
        "detected_game": game_key.upper(),
        "title": title,
        "description": full_description,
        "tags": clean_tags[:15],
    }


def schedule_on_youtube(youtube_service, video_path: Path, metadata: dict, publish_at_utc: str) -> str:
    body = {
        "snippet": {
            "title": metadata["title"],
            "description": metadata["description"],
            "tags": metadata["tags"],
            "categoryId": "20",  # Gaming
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at_utc,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), chunksize=1024 * 1024 * 5, resumable=True)
    request = youtube_service.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()
    return response["id"]


def main() -> None:
    now_ist = datetime.now(IST)
    state = load_json(STATE_FILE, {"posted_file_ids": []})
    posted_set = set(state.get("posted_file_ids", []))
    log_data = load_json(LOG_FILE, {"runs": []})

    drive_service = get_drive_service()
    youtube_service = get_youtube_service()
    gemini_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    batch = list_unposted_videos(drive_service, os.environ["GDRIVE_FOLDER_ID"], posted_set, BATCH_SIZE)
    if not batch:
        print("No unposted GTA videos remaining in Google Drive.")
        return

    plan = plan_daily_slots(gemini_client, now_ist, [item["name"] for item in batch])
    print(f"Day: {plan['weekday']} ({plan['date_ist']})")
    print(f"Justification: {plan['day_strategy_justification']}")

    run_entries = []

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        for idx, item in enumerate(batch):
            file_id = item["id"]
            safe_name = item["name"].replace("/", "_")
            local_video = tmp_path / safe_name
            slot = plan["slots"][idx]

            print(f"[{slot['time_ist']} IST] Downloading {safe_name}...")
            download_drive_file(drive_service, file_id, local_video)

            print("Analyzing clip with Gemini...")
            metadata = analyze_video_with_gemini(gemini_client, local_video, safe_name, slot)
            print(f"Detected: {metadata['detected_game']} | Title: {metadata['title']}")

            print(f"Scheduling on YouTube for {slot['publish_at_utc']}...")
            try:
                yt_video_id = schedule_on_youtube(youtube_service, local_video, metadata, slot["publish_at_utc"])
            except Exception as exc:
                if 'uploadLimitExceeded' in str(exc):
                    print('YouTube channel rolling 24h upload limit reached; saving progress so far and stopping cleanly.')
                    break
                raise
            posted_set.add(file_id)
            state["posted_file_ids"] = list(posted_set)
            save_json(STATE_FILE, state)

            run_entries.append({
                "drive_file_id": file_id,
                "filename": safe_name,
                "detected_game": metadata["detected_game"],
                "youtube_video_id": yt_video_id,
                "title": metadata["title"],
                "scheduled_time_ist": slot["time_ist"],
                "publish_at_utc": slot["publish_at_utc"],
                "slot_reason": slot["slot_reason"],
            })

    log_data["runs"].append({
        "date_ist": plan["date_ist"],
        "weekday": plan["weekday"],
        "day_strategy_justification": plan["day_strategy_justification"],
        "videos": run_entries,
    })
    save_json(LOG_FILE, log_data)


if __name__ == "__main__":
    main()

