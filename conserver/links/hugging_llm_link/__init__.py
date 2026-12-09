"""
This module implements an LLM analysis service using HuggingFace's API to process vCon
transcripts. It provides functionality to analyze transcribed conversations in vCon
documents using language models and stores the results. The module includes retry logic,
error tracking, and metrics collection.

Key Components:
- LLMConfig: Configuration settings for the LLM service
- HuggingFaceLLM: Handles API communication with HuggingFace
- VConLLMProcessor: Processes vCon documents for LLM analysis

Dependencies:
- HuggingFace API for language model inference
- Redis for vCon document storage
- Tenacity for retry logic
- Custom logging and metrics utilities
"""

# Standard library imports
import logging
import time
from dataclasses import dataclass
from typing import Optional, Dict, Any
from abc import ABC, abstractmethod

# Third-party imports
import requests
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    RetryError,
    before_sleep_log,
)
import anyio

# Local imports
from lib.logging_utils import init_logger
from lib.error_tracking import init_error_tracker
from lib.metrics import record_histogram, increment_counter
from lib.vcon_redis import VconRedis
from vcon import Vcon

# Initialize services
init_error_tracker()
logger = init_logger(__name__)


@dataclass
class LLMConfig:
    """Configuration settings for the LLM service."""

    huggingface_api_key: Optional[str] = None
    model: str = "meta-llama/Llama-2-70b-chat-hf"
    use_local_model: bool = False
    max_length: int = 1000
    temperature: float = 0.7

    @classmethod
    def from_dict(cls, config_dict: Dict[str, Any]) -> "LLMConfig":
        return cls(
            huggingface_api_key=config_dict.get("HUGGINGFACE_API_KEY"),
            model=config_dict.get("model", cls.model),
            use_local_model=config_dict.get("use_local_model", False),
            max_length=config_dict.get("max_length", cls.max_length),
            temperature=config_dict.get("temperature", cls.temperature),
        )


class BaseLLM(ABC):
    """Abstract base class for LLM implementations."""

    def __init__(self, config: LLMConfig):
        self.config = config

    @abstractmethod
    def analyze(self, text: str) -> Optional[Dict[str, Any]]:
        """Process text with LLM and return results."""
        pass


class HuggingFaceLLM(BaseLLM):
    """API-based LLM implementation."""

    def __init__(self, config: LLMConfig):
        super().__init__(config)

    @retry(
        wait=wait_exponential(multiplier=2, min=1, max=65),
        stop=stop_after_attempt(6),
        before_sleep=before_sleep_log(logger, logging.INFO),
    )
    async def analyze(self, text: str) -> Optional[Dict[str, Any]]:
        """Process text using HuggingFace's API.

        Args:
            text: Text to analyze

        Returns:
            Dict containing:
                - summary: Brief summary of the conversation
                - sentiment: Overall sentiment analysis
                - key_points: List of key discussion points

        Raises:
            Exception: If the API request fails after all retry attempts
            RetryError: If max retry attempts are exceeded
        """
        headers = {"Authorization": f"Bearer {self.config.huggingface_api_key}"}
        api_url = f"https://api-inference.huggingface.co/models/{self.config.model}"

        prompt = f"""Analyze the following conversation and provide:
1. A brief summary
2. The overall sentiment
3. Key discussion points

Conversation:
{text}

Provide the response in JSON format with keys: summary, sentiment, key_points"""

        response = await anyio.to_thread.run_sync(
            lambda: requests.post(
                api_url,
                headers=headers,
                json={
                    "inputs": prompt,
                    "parameters": {
                        "max_length": self.config.max_length,
                        "temperature": self.config.temperature,
                    },
                },
            )
        )

        if response.status_code != 200:
            raise Exception(f"Hugging Face API error: {response.text}")

        result = response.json()

        return {
            "analysis": result[0]["generated_text"],
            "model": self.config.model,
            "parameters": {
                "max_length": self.config.max_length,
                "temperature": self.config.temperature,
            },
        }


class LocalHuggingFaceLLM(BaseLLM):
    """Local model-based LLM implementation."""

    def __init__(self, config: LLMConfig):
        super().__init__(config)
        # transformers (and a backend such as torch) is an optional dependency.
        # The default, API-based path (use_local_model=false) does not need it, so
        # the import is deferred to here rather than loaded at module import time.
        try:
            import transformers
        except ModuleNotFoundError as e:
            # Only translate the "transformers itself is missing" case. If transformers
            # is present but raises while importing a transitive dep/backend, re-raise the
            # original error so the real cause isn't masked by the guidance below.
            if e.name != "transformers":
                raise
            raise ImportError(
                "Local HuggingFace inference requires the optional 'conserver-local' "
                "dependency group plus a model backend (e.g. torch). "
                "Install it with: uv sync --group conserver --group conserver-local. "
                "The default path (use_local_model=false) calls the HuggingFace API "
                "and needs none of this."
            ) from e
        logger.info(f"Initializing local model: {self.config.model}")
        device = "cpu"  # Always use CPU for local models
        logger.info(f"Using device: {device}")
        logger.info("Using local model")
        self.pipeline = transformers.pipeline(
            "text-generation",
            model=self.config.model,
            device=device,
        )
        logger.info("Local model initialized successfully")

    @retry(
        wait=wait_exponential(multiplier=2, min=1, max=65),
        stop=stop_after_attempt(6),
        before_sleep=before_sleep_log(logger, logging.INFO),
    )
    def analyze(self, text: str) -> Optional[Dict[str, Any]]:
        """Process text using local HuggingFace model."""
        try:
            logger.info(f"Starting local model analysis with {self.config.model}")
            prompt = f"""Analyze the following conversation and provide:
1. A brief summary
2. The overall sentiment
3. Key discussion points

Conversation:
{text}

Provide the response in JSON format with keys: summary, sentiment, key_points"""

            logger.debug(f"Input text length: {len(text)} characters")
            result = self.pipeline(
                prompt,
                max_length=self.config.max_length,
                temperature=self.config.temperature,
            )
            logger.info("Local model analysis completed successfully")

            return {
                "analysis": result[0]["generated_text"],
                "model": self.config.model,
                "parameters": {
                    "max_length": self.config.max_length,
                    "temperature": self.config.temperature,
                },
            }
        except Exception as e:
            logger.error(f"Local LLM error: {str(e)}")
            raise


class VConLLMProcessor:
    """Processes vCon documents for LLM analysis.

    This class orchestrates the LLM analysis workflow:
    1. Retrieves vCon documents from Redis
    2. Extracts transcripts from the documents
    3. Processes transcripts with LLM
    4. Updates vCon documents with analysis results
    5. Stores updated documents back to Redis
    """

    def __init__(self, config: LLMConfig):
        self.config = config
        self.llm = LocalHuggingFaceLLM(config) if config.use_local_model else HuggingFaceLLM(config)
        self.vcon_redis = VconRedis()

    def _get_llm_analysis(self, vcon) -> Optional[Dict]:
        """Get existing LLM analysis from vCon."""
        return next((a for a in vcon.analysis if a["type"] == "llm_analysis"), None)

    @staticmethod
    def _transcripts(vcon):
        """The transcript analyses that carry text, as (analysis, text) pairs.

        The one rule for which transcripts the LLM reads: the text sent to the
        LLM and the dialogs the result names both come from these.
        """
        found = []
        for analysis in vcon.analysis:
            if analysis["type"] == "transcript":
                # Decode body so a JSON-encoded transcript (post-spec-normalize)
                # still surfaces as a dict here.
                body = Vcon.decoded_body(analysis)
                if not isinstance(body, dict):
                    continue
                transcript = body.get("transcript", "")
                if transcript:
                    found.append((analysis, transcript))
        return found

    def _get_transcript_text(self, vcon) -> str:
        """Extract transcript text from vCon document."""
        transcript_text = ""
        for _, transcript in self._transcripts(vcon):
            transcript_text += transcript + "\n"
        return transcript_text.strip()

    def _transcribed_dialogs(self, vcon):
        """The dialog member for an analysis of the transcripts' text.

        draft-ietf-vcon-vcon-core-04 section 4.5.2: an analysis derived from
        dialogs names them. One dialog is named by its index, several by a
        sorted list of indices.
        """
        dialogs = set()
        for analysis, _ in self._transcripts(vcon):
            index = analysis.get("dialog")
            dialogs.update(index if isinstance(index, list) else [index])
        dialogs.discard(None)
        dialogs = sorted(dialogs)
        return dialogs[0] if len(dialogs) == 1 else dialogs

    def process_vcon(self, vcon_uuid: str, link_name: str) -> str:
        """Process a vCon document by analyzing its transcripts with LLM.

        Workflow:
        1. Retrieves vCon from Redis
        2. Extracts transcript text
        3. Processes text with LLM
        4. Updates vCon with analysis results
        5. Stores updated vCon back to Redis

        Args:
            vcon_uuid: UUID of the vCon to process
            link_name: Name of the link being processed

        Returns:
            str: UUID of the processed vCon

        Side Effects:
            - Updates vCon document in Redis
            - Records metrics and logs
        """
        logger.info("Starting huggingface LLM analysis for vCon: %s", vcon_uuid)

        vcon = self.vcon_redis.get_vcon(vcon_uuid)

        if self._get_llm_analysis(vcon):
            logger.info("VCon %s already has LLM analysis", vcon_uuid)
            return vcon_uuid

        transcript_text = self._get_transcript_text(vcon)
        if not transcript_text:
            logger.info("No transcript found in vCon: %s", vcon_uuid)
            return vcon_uuid

        attrs = {"link.name": link_name}
        try:
            start = time.time()
            result = self.llm.analyze(transcript_text)
            record_histogram("conserver.link.huggingface.llm_time", time.time() - start, attributes=attrs)
        except (RetryError, Exception) as e:
            logger.error("Failed to analyze vCon %s: %s", vcon_uuid, str(e))
            increment_counter("conserver.link.huggingface.llm_failures", attributes=attrs)
            return vcon_uuid

        self._add_analysis_to_vcon(vcon, result)

        self.vcon_redis.store_vcon(vcon)
        logger.info("Finished huggingface LLM analysis for vCon: %s", vcon_uuid)
        return vcon_uuid

    def _add_analysis_to_vcon(self, vcon, result: Dict):
        """Add LLM analysis to vCon."""
        vendor_schema = {
            "opts": {
                "model": self.config.model,
                "max_length": self.config.max_length,
                "temperature": self.config.temperature,
            }
        }

        vcon.add_analysis(
            type="llm_analysis",
            dialog=self._transcribed_dialogs(vcon),
            vendor="huggingface",
            body=result,
            extra={"vendor_schema": vendor_schema},
        )


def run(vcon_uuid: str, link_name: str, opts: Dict = None) -> str:
    """Main entry point for the LLM analysis service.

    Args:
        vcon_uuid: UUID of the vCon to process
        link_name: Name of the link being processed
        opts: Optional configuration overrides

    Returns:
        str: UUID of the processed vCon
    """
    config = LLMConfig.from_dict(opts or {})
    processor = VConLLMProcessor(config)
    return processor.process_vcon(vcon_uuid, link_name)
