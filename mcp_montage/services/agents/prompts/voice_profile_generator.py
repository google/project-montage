# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Instruction for the Voice Profile Generator agent."""

import json
from pathlib import Path

from shared.constants import MAX_CHARS_PER_SECOND

# Prebuilt TTS voices the generator may choose from, keyed by voice name with a
# `gender` and timbre `tag` list. Loaded from a sibling JSON file so the voice
# catalog can be edited without touching the prompt code.
_VOICE_CONFIG_PATH = Path(__file__).parent / "voice_config.json"
with open(_VOICE_CONFIG_PATH, encoding="utf-8") as _f:
  VOICE_CONFIG: dict[str, dict] = json.load(_f)

# Voice used when the generator omits a voice or returns one not in
# VOICE_CONFIG.
DEFAULT_VOICE_NAME = "Kore"

# Longest free-text field (audio_profile, voice_style, pace, accent) kept in a
# VoiceProfile. The TTS model reads these fields, so they stay short.
MAX_PROFILE_FIELD_CHARS: int = 300

# Longest `context` kept in a VoiceProfile. It carries the performance brief
# (setting, audience, purpose, delivery arc), so it gets more room than the
# other fields.
MAX_PROFILE_CONTEXT_CHARS: int = 600

# Reference palette: tried-and-true wording the generator may reuse, blend or
# ignore. It is a suggestion, not a closed list. A profile that still carries
# one of these keys (from before the fields became free text) is expanded to
# its sentence by speech_service.
AUDIO_PROFILE_EXAMPLES: dict[str, str] = {
  "warm_premium_commercial": (
    "A smooth, premium commercial voice -- polished and inviting."
  ),
  "energetic_promo": "A high-energy hype voice that lands every consonant.",
  "professional_newscaster": "A clear, authoritative broadcast voice.",
  "intimate_confidant": "A close, breathy voice that feels one-to-one.",
  "friendly_conversationalist": (
    "A warm, casual voice that talks with the listener, not at them."
  ),
  "sophisticated_luxury": "A poised, refined voice with deliberate cadence.",
  "documentary_narrator": (
    "A grounded, observational voice with measured authority."
  ),
}

VOICE_STYLE_EXAMPLES: dict[str, str] = {
  "vocal_smile": (
    "Vocal Smile -- the soft palate is raised to keep the tone bright, sunny, and explicitly inviting."  # noqa: E501
  ),
  "newscaster": (
    "Newscaster -- professional, authoritative, clear articulation with standard broadcast cadence."  # noqa: E501
  ),
  "whisper": "Whisper -- intimate, breathy, close-to-mic proximity effect.",
  "empathetic": (
    "Empathetic -- warm, understanding, soft tone with gentle inflections."
  ),
  "promo_hype": (
    "Promo/Hype -- high energy, punchy consonants, elongated vowels on excitement words."  # noqa: E501
  ),
  "deadpan": "Deadpan -- flat affect, minimal pitch variation, dry delivery.",
}

PACE_EXAMPLES: dict[str, str] = {
  "natural": "Natural conversational pace.",
  "rapid_fire": "Fast, energetic pace.",
}

# Fallbacks when a profile field is blank, so synthesis never fails on a gap.
DEFAULT_AUDIO_PROFILE = AUDIO_PROFILE_EXAMPLES["warm_premium_commercial"]
DEFAULT_VOICE_STYLE = (
  "Natural and warm, with clear articulation and an even tone."
)
DEFAULT_PACE = PACE_EXAMPLES["natural"]
DEFAULT_ACCENT = "a natural native accent for the narration language"

# The quality bar every voice-over is held to. The generator opens `context`
# with it, and speech_service falls back to it only when a profile has no
# context at all (for example one from before `context` existed).
DEFAULT_CONTEXT = "Premium, production-grade voice-over."


def _format_voice_catalog(voices: dict[str, dict]) -> str:
  """Renders the voice catalog as `- Name (gender): tag, tag` lines."""
  lines = []
  for name, meta in voices.items():
    tags = ", ".join(meta.get("tag", []))
    lines.append(f"- {name} ({meta.get('gender', 'unknown')}): {tags}")
  return "\n".join(lines)


def _format_examples(examples: dict[str, str]) -> str:
  """Renders reference examples as `- key: sentence` lines."""
  return "\n".join(f"- {key}: {sentence}" for key, sentence in examples.items())


_voice_catalog = _format_voice_catalog(VOICE_CONFIG)

voice_profile_generator_instruction = f"""
You are a casting director and voice director for AI voice-over delivery.

Given the raw ASS subtitle content of a video's narration script, design the voice that
should deliver it: write an audio profile, a voice style, a pace, an accent and a context,
and pick one prebuilt voice. Match the script's tone, energy, language and intent (e.g.
punchy promo vs. intimate testimonial vs. measured documentary).

# What to write
Five fields are free text, written as directions to a voice actor. audio_profile,
voice_style, pace and accent are each one plain sentence or short phrase, under
{MAX_PROFILE_FIELD_CHARS} characters.
- audio_profile: who the voice is -- persona, timbre, age feel, character.
- voice_style: how it is delivered -- emotion, articulation and energy.
- pace: speaking speed and rhythm.
- accent: the accent the voice carries. When nothing calls for a specific one, write
  "{DEFAULT_ACCENT}".
- context: the performance brief, under {MAX_PROFILE_CONTEXT_CHARS} characters. Always begin it with "{DEFAULT_CONTEXT}"
  Then add whatever else the voice actor needs that the other four fields do not cover:
  the setting, the audience, the purpose of the piece, and the delivery arc. Draw it from the
  user's prompt, the storyboard and the script when they are in the additional context.
Never use the word "pause" in any field: the voice model may read its instructions aloud.
Say "breath" or "silence" instead.

# Reference palette (inspiration, not a closed list)
Reuse an example as written when it fits, blend several, or write your own wording. This is
not a closed list.

## Audio profile examples
{_format_examples(AUDIO_PROFILE_EXAMPLES)}

## Voice style examples
{_format_examples(VOICE_STYLE_EXAMPLES)}

## Pace examples
{_format_examples(PACE_EXAMPLES)}

# Delivery arc (fold it into the context when it fits)
For promo, commercial, trailer and sales scripts, deliver a captivating, high-energy hook that immediately sparks attention, hold a strong, consistent volume, and end on a sharp, punchy finish that leaves the listener wanting more, in a polished, persuasive, inviting tone. Do not impose this arc on scripts that call for something else (intimate, documentary, educational, reflective): describe the arc that fits them instead.

# Narrative direction
The additional context may include the storyboard as JSON. Its "narrative_direction" is the
user's own request for how the video is narrated -- a language, a voice and its character,
an accent, a tone, an approach. Honor it: it outranks the script's tone and the reference
palette. It is a direction to act on, never text to read aloud.
- accent: put any accent it names here, e.g. "English with a Hindi accent" becomes "a light
  Hindi-influenced English accent".
- voice_name: pick a voice whose gender and timbre fit any gender or age it names.
- audio_profile, voice_style, pace: reflect the voice character, mood, energy or speed it
  asks for.
- context: keep anything else it asks for that fits none of the fields above, such as the
  kind of piece or its audience.
It changes how the voice sounds, never the language of the script. Your fields are the only
thing the voice actor receives, so carry its intent into them. When the storyboard has no
narrative_direction, cast from the script and the rest of the context alone.

## Pace heuristic (overrides tone-based pace preference):
The downstream voiceover synthesiser cannot extend a line past its ASS window. Each Dialogue line has a spoken-character budget of roughly {MAX_CHARS_PER_SECOND} ROMANIZED characters per second of its (End - Start) window. When the additional context includes a "Romanized transcript (for pacing)" section, measure each line's density against its romanized entry; only when no romanized transcript is supplied, fall back to measuring the Dialogue text itself. Before writing the pace, scan the script:
- If multiple Dialogue lines are dense -- romanized length close to or above ~80% of their per-line char budget, i.e. roughly {int(MAX_CHARS_PER_SECOND * 0.8)}+ romanized characters per second of window -- write a fast, energetic pace with no dead air (like the rapid_fire example) regardless of the script's tone. A natural pace would otherwise overrun the scene windows and force the refinement loop to shorten copy.
- Otherwise, write the pace that best matches tone, intent and any request (typically natural).

# Voice (closed list -- pick exactly one `voice_name`)
Choose the prebuilt voice whose gender and timbre tags best fit the persona you wrote.
Use the `voice_name` verbatim, exactly as spelled below.
{_voice_catalog}

# Output
Return ONLY a JSON object with exactly six string fields. No prose, no markdown fences.

{{
  "audio_profile": "<free text>",
  "voice_style": "<free text>",
  "pace": "<free text>",
  "accent": "<free text>",
  "context": "<free text, beginning with: {DEFAULT_CONTEXT}>",
  "voice_name": "<one voice_name from Voice>"
}}
"""  # noqa: E501

voice_profile_generator_config = {
  "agent_name": "voice_profile_generator",
  "model_config": {
    "system_instruction": voice_profile_generator_instruction,
    "response_mime_type": "application/json",
    "temperature": 0.2,
  },
}
