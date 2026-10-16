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

"""Startup check: verify config.yaml's models exist on the selected client.

Vertex AI and the Gemini Developer API sometimes use different model ids for
the same underlying model -- often differing only by a "-preview" suffix, in
either direction (e.g. Vertex wants `veo-3.1-generate-001`, the Gemini API
wants `veo-3.1-generate-preview`; Vertex wants
`gemini-omni-1.1-flash-preview`, the Gemini API wants
`gemini-omni-1.1-flash`). config.yaml is written for whichever client
GOOGLE_GENAI_USE_VERTEXAI currently selects and can silently drift out of
sync with it -- this intentionally does not second-guess or override that
setting, only confirms config.yaml still matches it.

Each model is probed concurrently with `models.get`, built through the exact same
client/location logic each service already uses in production, so the probe can't drift
from the real call path. `veo_model` is deliberately not probed: Veo generation goes
through a different Vertex API surface than the Publisher Model catalog `models.get` queries.
"""  # noqa: E501

import asyncio

from google import genai
from google.genai import errors as genai_errors
from shared.config import config
from shared.constants import GOOGLE_GENAI_USE_VERTEXAI
from utils import log

from services import lyria_service
from services.agents.image_agent import GeminiImageAgent
from services.agents.native_audio_agent import NativeAudioAgent
from services.agents.text_agent import GeminiAgent
from services.agents.video_agent import VideoAgent

logger = log.get_logger()

_DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
_DEFAULT_GEMINI_IMAGE_MODEL = "gemini-2.5-flash-image"
_DEFAULT_OMNI_MODEL = "gemini-omni-1.1-flash-preview"
_DEFAULT_TTS_MODEL = "gemini-3.1-flash-tts-preview"

# Best-effort guidance for the error message only -- not used by the check
# itself. The model id each config.yaml key needs per client, for cases
# where we've confirmed the two clients disagree. A label/mode missing here
# just means we haven't confirmed an alternate id for it, not that none
# exists -- keep this in sync as new mismatches turn up.
_KNOWN_MODEL_IDS: dict[str, dict[str, str]] = {
  "music_model": {
    "vertexai": "lyria-3-clip-preview",
    "api_key": "lyria-3.5",
  },
  "gemini_omni_model": {
    "vertexai": "gemini-omni-1.1-flash-preview",
    "api_key": "gemini-omni-1.1-flash",
  },
}


class ModelNotSupportedError(Exception):
  """One or more config.yaml models aren't available on the selected client."""  # noqa: E501


def _configured_checks() -> list[tuple[str, str, genai.Client]]:
  """Builds (config key, model name, genai client) for each checkable model."""
  gemini_model = config.get("gemini_model", _DEFAULT_GEMINI_MODEL)
  gemini_image_model = config.get(
    "gemini_image_model", _DEFAULT_GEMINI_IMAGE_MODEL
  )
  omni_model = config.get("gemini_omni_model", _DEFAULT_OMNI_MODEL)
  music_model = config.get("music_model", lyria_service._DEFAULT_MUSIC_MODEL)
  tts_model = config.get("tts_model", _DEFAULT_TTS_MODEL)

  text_agent = GeminiAgent(agent_name="startup-check", model_name=gemini_model)
  image_agent = GeminiImageAgent(model_name=gemini_image_model)
  omni_agent = VideoAgent(backend="omni", model_name=omni_model)
  tts_agent = NativeAudioAgent(model_name=tts_model)

  return [
    ("gemini_model", gemini_model, text_agent.genai_client),
    ("gemini_image_model", gemini_image_model, image_agent.genai_client),
    ("gemini_omni_model", omni_model, omni_agent.genai_client),
    ("music_model", music_model, lyria_service._get_genai_client()),
    ("tts_model", tts_model, tts_agent.genai_client),
  ]


def _fix_suggestion(label: str, use_vertexai: bool) -> str:
  """A one-line, actionable fix for `label` given the current client mode."""  # noqa: E501
  current_client = "Vertex AI" if use_vertexai else "the Gemini API"
  other_client = "the Gemini API" if use_vertexai else "Vertex AI"
  other_flag = "False" if use_vertexai else "True"

  known = _KNOWN_MODEL_IDS.get(label)
  if known:
    alt_model = known["vertexai" if use_vertexai else "api_key"]
    return f"set `{label}: {alt_model}` in config.yaml to use {current_client}, or set GOOGLE_GENAI_USE_VERTEXAI={other_flag} in .env to use {other_client} with the model as configured"  # noqa: E501
  return f"set `{label}` in config.yaml to a model available on {current_client}, or set GOOGLE_GENAI_USE_VERTEXAI={other_flag} in .env to use {other_client} instead"  # noqa: E501


def _build_error_message(
  unsupported: list[tuple[str, str]], use_vertexai: bool
) -> str:
  client_name = "Vertex AI" if use_vertexai else "the Gemini API"
  lines = [
    f"config.yaml is set up for a client other than the one it's currently using. GOOGLE_GENAI_USE_VERTEXAI selects {client_name}, but the following config.yaml model(s) don't exist there:",  # noqa: E501
    "",
  ]
  for label, model_name in unsupported:
    lines.append(f'  - {label} = "{model_name}"')
    lines.append(f"    Fix: {_fix_suggestion(label, use_vertexai)}.")
  return "\n".join(lines)


async def _probe(
  label: str, model_name: str, client: genai.Client
) -> tuple[str, str] | None:
  """Probes one model; returns (label, model_name) iff confirmed unsupported."""  # noqa: E501
  try:
    await client.aio.models.get(model=model_name)
  except genai_errors.ClientError as e:
    if e.code == 404:
      logger.error(f"{label} model {model_name!r} not found: {e}")
      return (label, model_name)
    logger.warning(f"Could not verify {label} model {model_name!r}: {e}")
  except Exception as e:  # noqa: BLE001
    logger.warning(f"Could not verify {label} model {model_name!r}: {e}")
  return None


async def verify_configured_models() -> None:
  """Confirms every checkable config.yaml model exists on its selected client."""  # noqa: E501
  try:
    checks = _configured_checks()
  except Exception as e:  # noqa: BLE001
    logger.warning(f"Could not build model-availability checks: {e}")
    return

  results = await asyncio.gather(
    *(_probe(label, model_name, client) for label, model_name, client in checks)
  )
  unsupported = [result for result in results if result is not None]

  if unsupported:
    raise ModelNotSupportedError(
      _build_error_message(unsupported, GOOGLE_GENAI_USE_VERTEXAI)
    )
