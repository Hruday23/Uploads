import os
import re
import time
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


class ShortMetadata(BaseModel):
    detected_streamer: str | None = Field(
        description="Exact streamer/creator name or handle visible in watermarks, overlays, subtitles, or filename. Null if none."
    )
    game_version: str = Field(
        description="Specific GTA version/mode shown (e.g., GTAV, GTARP, GTA6, GTASA, GTA4, GTAOnline)."
    )
    title: str = Field(
        description="Punchy, high-retention Shorts hook under 45 characters WITHOUT hashtags. Include streamer name naturally if detected."
    )
    description: str = Field(
        description="1-2 sentence plain summary of the clip action. Do NOT include any hashtags here."
    )
    title_hashtags: list[str] = Field(
        description="Exactly 5 single-word hashtags chosen specifically for this video: must include the streamer's hashtag if detected, the specific GTA version hashtag, #Shorts, and 2 action/server hashtags."
    )
    seo_tags: list[str] = Field(
        description="8 to 12 background YouTube keyword tags (plain words without #) for snippet.tags."
    )


def _format_hashtag(raw: str) -> str:
    """Normalizes any string into a valid single-word #Alphanumeric hashtag."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw)
    return f"#{cleaned}" if cleaned else ""


def _sanitize_youtube_text(text: str) -> str:
    """YouTube Data API v3 rejects '<' and '>' in snippet.title and snippet.description."""
    return text.replace("<", "").replace(">", "").strip()


def build_title_with_hashtags(meta: ShortMetadata, max_len: int = 100) -> str:
    """
    Combines the hook title with 5 video-specific hashtags
    inside the title ONLY, kept within YouTube's 100-character limit.
    """
    base_title = re.sub(r"#\w+", "", meta.title)
    base_title = _sanitize_youtube_text(base_title).strip(" -|•:")

    ordered_tags: list[str] = []
    seen: set[str] = set()

    def push_tag(candidate: str):
        tag = _format_hashtag(candidate)
        if len(tag) > 1 and tag.lower() not in seen:
            seen.add(tag.lower())
            ordered_tags.append(tag)

    # 1. Streamer hashtag first (highest relevance when detected)
    if meta.detected_streamer and meta.detected_streamer.lower() not in {"null", "none", "unknown"}:
        push_tag(meta.detected_streamer)

    # 2. Gemini's 5 video-analyzed hashtags
    for t in meta.title_hashtags:
        push_tag(t)

    # 3. Fallback fillers so 5 hashtags are always present
    for fallback in [meta.game_version or "GTAV", "Shorts", "GTA", "Gaming", "GTAClips"]:
        if len(ordered_tags) >= 5:
            break
        push_tag(fallback)

    selected_tags = ordered_tags[:5]
    hashtag_suffix = " " + " ".join(selected_tags)

    # Keep all 5 hashtags intact and trim base_title at a word boundary to fit <= 100 chars
    if len(base_title) + len(hashtag_suffix) > max_len:
        allowed = max_len - len(hashtag_suffix)
        if allowed >= 12:
            base_title = base_title[:allowed].rsplit(" ", 1)[0].rstrip(" ,.-|:")
        else:
            # Emergency short hook if 5 hashtags take > 88 characters
            base_title = "GTA Clip"[: max(1, allowed)]

    return f"{base_title}{hashtag_suffix}".strip()[:max_len]


def generate_video_metadata(video_path: str, original_filename: str) -> dict:
    """
    Uploads the video to Gemini File API, waits for ACTIVE state,
    and returns YouTube snippet fields with 5 hashtags placed ONLY in the title.
    """
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    uploaded_file = client.files.upload(file=video_path)
    try:
        while uploaded_file.state.name == "PROCESSING":
            time.sleep(2)
            uploaded_file = client.files.get(name=uploaded_file.name)

        if uploaded_file.state.name != "ACTIVE":
            raise RuntimeError(f"Gemini file processing failed: {uploaded_file.state.name}")

        prompt = f"""
Analyze this Grand Theft Auto gameplay clip (original filename: "{original_filename}").

Inspect every frame for:
1. On-screen watermarks, Twitch/Kick/YouTube handles, facecam labels, or subtitles to identify the streamer/creator. Also check the filename.
2. Exact GTA title or mode (GTA V, GTA RP / NoPixel / Prodigy, GTA 6, GTA San Andreas, GTA IV, GTA Online).
3. The main action happening in the clip (e.g., police chase, bank heist, car stunt, ragdoll fail, mod showcase).

Rules:
- `title`: Write a viral Shorts hook under 45 characters. Include the streamer's name naturally if visible. Do NOT put hashtags in this field.
- `title_hashtags`: Pick 5 mandatory single-word hashtags tailored strictly to this clip (must include `#StreamerName` if detected, the exact GTA version like `#GTARP` or `#GTAV`, `#Shorts`, and 2 specific action/server hashtags). Keep hashtags concise so all 5 fit comfortably in a 100-character YouTube title.
- `description`: Write 1-2 plain sentences describing the video and crediting the streamer. Do NOT include any `#` hashtags in the description.
"""

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[uploaded_file, prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ShortMetadata,
                temperature=0.4,
            ),
        )

        meta = ShortMetadata.model_validate_json(response.text)
        final_title = build_title_with_hashtags(meta)
        clean_description = _sanitize_youtube_text(re.sub(r"#\w+", "", meta.description))

        return {
            "title": final_title,
            "description": clean_description,
            "tags": [t.strip() for t in meta.seo_tags if t.strip()][:15],
        }
    finally:
        try:
            client.files.delete(name=uploaded_file.name)
        except Exception:
            pass