#!/usr/bin/env python3
"""Create one strict JSON request for the Facebook Reel renderer using Gemini."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import requests

BANNED_BRAND_TERMS = (
    "astro toby",
    "astro tobby",
    "astrosignal",
    "dijitol nomad",
)

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "hook": {"type": "STRING", "maxLength": 48},
        "caption": {"type": "STRING"},
        "narration": {"type": "STRING"},
        "scenes": {
            "type": "ARRAY",
            "minItems": 5,
            "maxItems": 6,
            "items": {
                "type": "OBJECT",
                "properties": {
                    "query": {"type": "STRING", "maxLength": 100},
                    "beat": {"type": "STRING", "maxLength": 160},
                    "narration": {"type": "STRING"},
                    "caption": {"type": "STRING"},
                },
                "required": ["query", "beat", "narration", "caption"],
            },
        },
    },
    "required": ["title", "hook", "caption", "narration", "scenes"],
}


def _word_count(value: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", value or ""))


def _contains_brand(value: str) -> bool:
    normalized = " ".join((value or "").casefold().split())
    return any(term in normalized for term in BANNED_BRAND_TERMS)


def _strip_json_fence(value: str) -> str:
    text = (value or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^\`\`\`(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*\`\`\`$", "", text)
    return text.strip()


def validate_reel(data: Any, topic: str, reel_id: str, voice_channel: str) -> dict:
    """Validate generated content before handing it to a renderer or publisher."""
    if not isinstance(data, dict):
        raise ValueError("Gemini response must be a JSON object.")
    required = ("title", "hook", "caption", "narration", "scenes")
    missing = [key for key in required if key not in data]
    if missing:
        raise ValueError("Gemini response is missing: " + ", ".join(missing))

    title = str(data["title"]).strip()
    hook = str(data["hook"]).strip()
    caption = str(data["caption"]).strip()
    narration = " ".join(str(data["narration"]).split())
    if not title or not hook or not caption:
        raise ValueError("title, hook, and caption must be non-empty.")
    if len(hook) > 48 or _word_count(hook) > 7:
        raise ValueError("hook must be 7 words or fewer and 48 characters or fewer for the mobile overlay.")
    words = _word_count(narration)
    if not 120 <= words <= 180:
        raise ValueError(f"narration must contain 120–180 words; found {words}.")
    scenes = data["scenes"]
    if not isinstance(scenes, list) or not 5 <= len(scenes) <= 6:
        raise ValueError("exactly 5 or 6 narration-matched scenes are required.")

    normalized_queries: set[str] = set()
    scene_words = 0
    validated_scenes = []
    for index, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict):
            raise ValueError(f"scene {index} must be an object.")
        values = {k: " ".join(str(scene.get(k) or "").split())
                  for k in ("query", "beat", "narration", "caption")}
        if any(not values[k] for k in ("query", "beat", "narration", "caption")):
            raise ValueError(f"scene {index} is missing query, beat, narration, or caption.")
        if _word_count(values["query"]) > 12 or len(values["query"]) > 100:
            raise ValueError(f"scene {index} query must be a concise stock search of 12 words or fewer.")
        if _word_count(values["beat"]) > 18 or len(values["beat"]) > 160:
            raise ValueError(f"scene {index} beat must describe one short, visible action of 18 words or fewer.")
        invisible_ui = re.compile(
            r"(?i)\\b(?:virtual machine|simulation window|software interface|exact dashboard|"
            r"specific app|specific software|screen text|clicking a (?:simulation|virtual|specific))\\b"
        )
        if invisible_ui.search(values["query"] + " " + values["beat"]):
            raise ValueError(
                f"scene {index} describes a specific digital interface instead of stock-filmable action."
            )
        query_key = re.sub(r"[^a-z0-9]+", " ", values["query"].casefold()).strip()
        if query_key in normalized_queries:
            raise ValueError(f"scene query is duplicated: {values['query']!r}")
        normalized_queries.add(query_key)
        scene_words += _word_count(values["narration"])
        validated_scenes.append(values)

    combined_scene_narration = " ".join(scene["narration"] for scene in validated_scenes)
    normalize_text = lambda value: re.sub(r"\s+", " ", value).strip()
    if normalize_text(combined_scene_narration) != normalize_text(narration):
        raise ValueError("scene narration must be an exact ordered partition of the full narration.")
    for field, value in (("title", title), ("hook", hook), ("caption", caption), ("narration", narration)):
        if _contains_brand(value):
            raise ValueError(f"{field} contains a prohibited channel/brand name.")
    for index, scene in enumerate(validated_scenes, 1):
        for key, value in scene.items():
            if _contains_brand(value):
                raise ValueError(f"scene {index} {key} contains a prohibited channel/brand name.")

    return {
        "id": reel_id,
        "target": "facebook_page",
        "title": title,
        "hook": hook,
        "caption": caption,
        "narration": narration,
        "voice_channel": voice_channel,
        "scenes": validated_scenes,
    }


def generate_request(topic: str, reel_id: str, voice_channel: str, api_key: str,
                     model: str = "gemini-3.5-flash-lite") -> dict:
    """Generate grounded narration and moving-footage search briefs via Gemini."""
    prompt = f"""
Create ONE high-retention Facebook Reel about this topic: {topic}

The audience is a practical technology audience. Explain one useful, verifiable idea.
Write 145–165 spoken narration words in natural conversational English, aiming for 155. Count the narration words before returning; never return fewer than 135 words. Do not count the title, hook, captions or scene labels.
Write a short hook of 3–7 words and no more than 48 characters. It will appear as a large two-line title overlay at the top of a vertical phone video, so do not write a sentence-length hook.
Create 5 or 6 sequential scenes. Each scene's narration must partition the full
narration in order, with no missing or duplicated sentences. For each scene:
- query: a broad, concise Pexels search phrase (2–8 words) for a REAL moving stock shot; never write a sentence or describe exact on-screen text;
- beat: one physically visible action a camera can capture in ordinary stock footage, at most 18 words;
- narration: this segment's exact words from the full narration;
- caption: 3–8 words, suitable for large burned-in mobile captions.
Use different concrete people, places, actions or objects across scenes. Visuals must
be filmable in a real-world stock clip: a person typing on a laptop, a team discussing
a plan, a hand writing a checklist, a server room, a person using a phone, or another
observable human/physical action. Do not demand exact software screens, virtual
machines, simulation windows, specific applications, legible screen text, logos,
charts, still images, slideshows, or abstract stock visuals. Technical concepts in the
narration may use a clearly relevant generic real-world visual analogy; do not force
the stock clip to display an invisible technical concept. Match the subject and
action honestly, not tiny interface details that stock footage cannot prove.

The title, hook, narration and caption must not include any channel or brand names.
Do not mention any channel identity or say "welcome back". No false claims or
unsupported statistics. Return only the JSON object requested by the response schema.
""".strip()

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.45,
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
        },
    }
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    last_error = None
    for attempt in range(4):
        if last_error:
            payload["contents"][0]["parts"][0]["text"] = (
                prompt + "\n\nMANDATORY CORRECTION: your previous response failed validation: "
                + last_error
                + ". Rewrite from scratch with 150–160 narration words. Count them. "
                + "Keep the scene narration an exact ordered partition. Do not shorten."
            )
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=(20, 120))
            if response.status_code in (429, 500, 502, 503, 504):
                last_error = f"Gemini HTTP {response.status_code}: {response.text[:500]}"
                time.sleep(2 ** attempt)
                continue
            response.raise_for_status()
            result = response.json()
            candidates = result.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            raw = next((part.get("text") for part in parts if part.get("text")), "")
            if not raw:
                raise RuntimeError("Gemini returned no JSON text candidate.")
            generated = json.loads(_strip_json_fence(raw))
            return validate_reel(generated, topic, reel_id, voice_channel)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
            if attempt < 3:
                time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"Could not produce a valid Reel request after four attempts: {last_error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--topic", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument("--voice-channel", choices=("astrotobby", "digital_nomad"), default="astrotobby")
    parser.add_argument("--reel-id", default="")
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    args = parser.parse_args(argv)
    topic = " ".join(args.topic.split()).strip()
    if topic and len(topic) < 12:
        raise SystemExit("--topic must be a meaningful phrase of at least 12 characters.")
    if not topic:
        topic = (
            "Choose one original, practical, evergreen topic in AI agents, workflow "
            "automation, or cybersecurity. Focus on one concrete problem and one "
            "useful action a small business or developer can apply today."
        )
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise SystemExit("GEMINI_API_KEY is not configured.")
    reel_id = args.reel_id or re.sub(r"[^a-z0-9]+", "-", topic.casefold()).strip("-")[:48]
    job = generate_request(topic, reel_id, args.voice_channel, key, args.model)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"reels": [job]}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"request_file": str(output), "reel_id": reel_id,
                      "narration_words": _word_count(job["narration"]),
                      "scenes": len(job["scenes"]), "voice_channel": args.voice_channel}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
