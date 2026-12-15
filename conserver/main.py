"""Main server module for vCon processing.

This module handles the core vCon processing pipeline, including chain management,
link processing, and storage operations. It implements a Redis-based queue system
for processing vCons through configured processing chains.

Supports multi-worker mode for parallel vCon processing and concurrent storage
operations for improved throughput with I/O-bound workloads.
"""

import contextvars
import importlib
import logging
import multiprocessing
import os
import signal
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from typing import Dict, List, Optional, TypedDict

import follower
import redis_mgr

from config import (
    get_config,
    get_worker_count,
    is_parallel_storage_enabled,
    get_start_method,
    get_vcon_concurrency,
)
from version import get_version_string, get_version_info
import hook
import after_link_hook
from lib.encrypted_vcon import is_encrypted_vcon
from lib.vcon_redis import VconRedis
from settings import VCON_DLQ_EXPIRY
from lib.context_utils import retrieve_context, store_context_sync, extract_otel_trace_context
from lib.queue import VconQueue
from lib.tracing import init_tracing, get_tracer, tracing_enabled, shutdown_tracer_provider
from lib.span_attributes import vcon_correlation_attributes
from lib.error_tracking import init_error_tracker
from lib.metrics import record_histogram, increment_counter, add_updown_counter, shutdown_meter_provider
from storage.base import Storage

# OpenTelemetry trace context propagation
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, SpanContext, TraceFlags, Link

logger = logging.getLogger("main")
shutdown_requested = False

# Track worker processes for graceful shutdown
worker_processes: List[multiprocessing.Process] = []


class ChainConfig(TypedDict):
    """Configuration type for a vCon processing chain.

    Attributes:
        name: The name of the chain
        links: Optional list of processing link names
        storages: Optional list of storage backend names
        ingress_lists: List of input queue names
        egress_lists: Optional list of output queue names
        enabled: Whether the chain is enabled (1) or disabled (0)
        timeout: Optional processing timeout in seconds
    """
    name: str
    links: Optional[List[str]]
    storages: Optional[List[str]]
    ingress_lists: List[str]
    egress_lists: Optional[List[str]]
    enabled: int
    timeout: Optional[int]


IngressChainMap = Dict[str, ChainConfig]


config: Optional[Dict] = None


def signal_handler(signum: int, frame: Optional[object]) -> None:
    """Handle SIGTERM/SIGINT signal for graceful shutdown.
    
    In multi-worker mode, this signals all worker processes to shut down.
    Each worker will complete its current vCon processing before exiting.
    
    Args:
        signum: Signal number
        frame: Current stack frame (unused)
    """
    signal_name = "SIGTERM" if signum == signal.SIGTERM else "SIGINT"
    logger.info("%s received, initiating graceful shutdown...", signal_name)
    global shutdown_requested
    shutdown_requested = True
    
    # In main process, signal all workers to shut down
    for worker in worker_processes:
        if worker.is_alive():
            logger.info("Signaling worker %s (PID %s) to shut down", worker.name, worker.pid)
            try:
                os.kill(worker.pid, signal.SIGTERM)
            except (ProcessLookupError, OSError):
                # Worker already terminated
                pass


# Register signal handlers for graceful shutdown
signal.signal(signal.SIGTERM, signal_handler)
signal.signal(signal.SIGINT, signal_handler)

init_error_tracker()
imported_modules: Dict[str, object] = {}
# (section, entry name) pairs whose ignored pip_name has been logged, so each logs once per process.
_pip_name_warned: set[tuple[str, str]] = set()


def load_module(section: str, entry_name: str, module_name: str, pip_name: Optional[str] = None) -> object:
    """Return the module a config entry names, importing it on first use.

    The conserver never installs packages at run time. A module that cannot be
    imported, for any reason, fails here with one error line naming the module
    and the config entry, and the exception propagates: for a link the vCon goes
    to the dead letter queue, and for an ``imports`` entry the worker stops.
    ``pip_name`` is accepted so older configurations still load, but it is only
    logged, once per entry, when the entry is first used.

    Args:
        section: The config section that holds the entry: ``links``, ``tracers`` or ``imports``
        entry_name: The entry's name in that section
        module_name: The module to import
        pip_name: The entry's ``pip_name``, if it has one

    Returns:
        The imported module

    Raises:
        ImportError: If the module cannot be imported. ``ModuleNotFoundError`` when it,
            or a module it imports, is not installed
        Exception: Whatever else the module raises while it is imported
    """
    if pip_name is not None and (section, entry_name) not in _pip_name_warned:
        _pip_name_warned.add((section, entry_name))
        logger.warning(
            "%s entry %s sets pip_name %s, which is ignored: the conserver does not install packages at run time",
            section,
            entry_name,
            pip_name,
        )
    if module_name in imported_modules:
        return imported_modules[module_name]
    logger.debug("Importing module %s for %s entry %s", module_name, section, entry_name)
    try:
        module = importlib.import_module(module_name)
    except ImportError as e:
        missing = e.name if isinstance(e, ModuleNotFoundError) else None
        if missing and (missing == module_name or module_name.startswith(missing + ".")):
            logger.error(
                "Module %s, named by %s entry %s, is not installed. The conserver does not install packages "
                "at run time: install it in the image or put it on the PYTHONPATH",
                module_name,
                section,
                entry_name,
            )
        elif missing:
            logger.error(
                "Module %s, named by %s entry %s, cannot be imported: it needs %s, which is not installed",
                module_name,
                section,
                entry_name,
                missing,
            )
        else:
            logger.error(
                "Module %s, named by %s entry %s, cannot be imported: %s",
                module_name,
                section,
                entry_name,
                e,
            )
        raise
    except Exception as e:
        logger.error(
            "Module %s, named by %s entry %s, failed while importing: %s",
            module_name,
            section,
            entry_name,
            e,
            exc_info=True,
        )
        raise
    imported_modules[module_name] = module
    return module


def load_imports(imports: Dict[str, object], worker_name: str) -> None:
    """Import every module in the config's ``imports`` section, and raise on the first that fails.

    An entry is either a dict with ``module`` and an optional ``pip_name``, or, in the
    older form, a string that names the module alone.
    """
    for import_name, import_config in imports.items():
        if isinstance(import_config, str):
            module_name, pip_name = import_config, None
        elif isinstance(import_config, dict):
            module_name, pip_name = import_config.get("module"), import_config.get("pip_name")
        else:
            module_name, pip_name = None, None
        if not module_name:
            logger.error("[%s] imports entry %s names no module", worker_name, import_name)
            raise ValueError(f"imports entry {import_name} names no module")
        # load_module logs any failure, naming the module and the entry, and re-raises it
        load_module("imports", import_name, module_name, pip_name)
        logger.debug("[%s] Imported module %s", worker_name, module_name)


# Legacy vendor-specific transcription link modules are kept on disk for
# back-compat but new code should use ``links.transcribe`` with a
# ``vendor:`` option. When a chain config points at one of these legacy
# modules we route it through ``links.transcribe`` and inject the inferred
# vendor into the link options, then log a deprecation warning once per
# legacy name so noisy chains don't spam the log.
LEGACY_LINK_MODULE_ALIASES: Dict[str, str] = {
    "links.openai_transcribe": "openai",
    "links.groq_whisper": "groq",
    "links.hugging_face_whisper": "hugging_face",
    "links.deepgram_link": "deepgram",
}
_warned_legacy_modules: set = set()


def _resolve_link_module_and_options(
    module_name: str,
    options: Optional[Dict],
) -> tuple:
    """Apply legacy module aliases.

    Returns ``(effective_module_name, effective_options)``. The legacy
    vendor-specific transcription modules are remapped onto
    ``links.transcribe`` with the appropriate ``vendor`` injected. All
    other modules pass through unchanged.

    ``effective_options`` is always a dict. A link entry with no
    ``options`` key, or with the key and no value (YAML null), gets an
    empty one, so a link that merges its defaults with ``dict.update``
    or reads them with ``opts.get`` never sees ``None``.
    """
    if options is None:
        options = {}
    vendor = LEGACY_LINK_MODULE_ALIASES.get(module_name)
    if vendor is None:
        return module_name, options
    if module_name not in _warned_legacy_modules:
        logger.warning(
            "Deprecated link module %s — use module: links.transcribe with "
            "options.vendor: %s. Continuing with auto-redirect.",
            module_name,
            vendor,
        )
        _warned_legacy_modules.add(module_name)
    legacy_opts = options
    # If caller already shaped the options for the new dispatcher
    # (vendor + vendor_options), respect that. Otherwise treat the
    # entire legacy options block as vendor_options.
    if "vendor" in legacy_opts or "vendor_options" in legacy_opts:
        effective_options = dict(legacy_opts)
        effective_options.setdefault("vendor", vendor)
    else:
        effective_options = {"vendor": vendor, "vendor_options": legacy_opts}
    return "links.transcribe", effective_options

# Initialize Redis client (kept for context_utils which take a raw client).
# All queue and vCon-key TTL operations should go through ``VconQueue``.
r = redis_mgr.get_client()
queue = VconQueue()


class VconChainRequest:
    """Handles the processing of a single vCon through a configured chain.

    This class manages the execution of processing links, storage operations,
    and egress handling for a vCon as it moves through its processing chain.

    Attributes:
        vcon_id: Unique identifier for the vCon being processed
        chain_details: Configuration details for the processing chain
        context: Optional context data propagated from the API
    """

    def __init__(self, chain_details: ChainConfig, vcon_id: str, context: Optional[Dict] = None) -> None:
        """Initialize a new vCon chain processing request.

        Args:
            chain_details: Configuration for the processing chain
            vcon_id: Unique identifier for the vCon
            context: Optional context data propagated from the API (contains trace_id, span_id, etc.)
        """
        self.vcon_id = vcon_id
        self.chain_details = chain_details
        self.context = context
        self._span = None
        self._correlation_set = False
        self._encrypted: Dict[str, bool] = {}

    def process(self) -> None:
        """Process the vCon through all configured chain links.

        Executes each link in sequence, handles timing metrics, and manages
        the overall processing flow. Will stop processing if any link indicates
        the chain should not continue.
        
        Always opens a vcon_processing root span so the link.* and
        storage.* spans for this vcon nest under one trace. A span
        link to the producer's trace is attached when self.context
        carries one; otherwise the span is created without a link.

        The span is ended and detached however the chain finishes. When a
        link raises, the span records the exception and takes status ERROR,
        and the exception goes on to the caller, which moves the vCon to the
        DLQ. Left open, the span would stay current in this worker thread and
        parent every chain the thread runs after it.
        """
        with self._create_span_from_context() as span:
            self._span = span
            self._run_chain()
            span.set_status(Status(StatusCode.OK))

    def _run_chain(self) -> None:
        """Run the links, then egress and storage, inside the span ``process`` holds open."""
        vcon_started = time.time()
        logger.debug(
            "Started processing vCon %s with chain %s",
            self.vcon_id,
            self.chain_details["name"]
        )

        links = self.chain_details["links"]
        if links and self._is_encrypted():
            logger.info(
                "Skipping links %s for vCon %s: it is encrypted "
                "(draft-ietf-vcon-vcon-core-05 section 6.4), so no link can read it, "
                "and any change would break its authentication tag. "
                "Running only the storages that accept encrypted vCons.",
                ", ".join(links),
                self.vcon_id,
            )
            links = []

        should_continue_chain = self.vcon_id
        for i in range(len(links)):
            should_continue_chain = self._process_link(links, i)
            if not should_continue_chain:
                logger.info(
                    "Link %s halted chain processing for vCon %s",
                    links[i],
                    self.vcon_id,
                )
                break
            if should_continue_chain != self.vcon_id:
                logger.info(
                    "Link %s updated vCon %s to %s",
                    links[i],
                    self.vcon_id,
                    should_continue_chain,
                )
                self.vcon_id = should_continue_chain

        if should_continue_chain:
            self._wrap_up()
        vcon_processing_time = round(time.time() - vcon_started, 3)
        logger.info(
            "Completed processing vCon %s in %s seconds - Chain: %s",
            self.vcon_id,
            vcon_processing_time,
            self.chain_details["name"],
            extra={
                "vcon_processing_time": vcon_processing_time,
                "chain_name": self.chain_details["name"]
            }
        )
        chain_attrs = {"chain.name": self.chain_details["name"]}
        record_histogram("conserver.main_loop.vcon_processing_time", vcon_processing_time, attributes=chain_attrs)
        increment_counter("conserver.main_loop.count_vcons_processed", attributes=chain_attrs)

    def _set_correlation_attributes(self, vcon_dict) -> None:
        """Put ``tenant.id`` and ``call.session_id`` on the chain span.

        Takes the vCon that ``_process_link`` has already loaded for its after-link hook, so it adds
        no Redis or storage read. Span attributes only. Never copy them onto a metric: one series
        per call fills the metrics store. Skipped unless an export endpoint is configured.
        """
        if self._correlation_set:
            return
        self._correlation_set = True
        try:
            if self._span is None or not self._span.is_recording() or not tracing_enabled():
                return
            for key, value in vcon_correlation_attributes(vcon_dict).items():
                self._span.set_attribute(key, value)
        except Exception as e:
            logger.debug(f"Failed to set correlation attributes for vCon {self.vcon_id}: {e}")

    def _is_encrypted(self) -> bool:
        """True when the stored vCon is the encrypted form.

        The answer is kept per vCon id for the chain run, so the link step and
        the sequential storage step read the vCon once between them. A read
        error answers False: the links and storages then run and report it as
        they did before this check existed.
        """
        if self.vcon_id not in self._encrypted:
            try:
                self._encrypted[self.vcon_id] = is_encrypted_vcon(
                    VconRedis().get_vcon_dict(self.vcon_id)
                )
            except Exception as e:
                logger.debug("Could not read vCon %s to check for encryption: %s", self.vcon_id, e)
                return False
        return self._encrypted[self.vcon_id]

    def _create_span_from_context(self):
        """Open a vcon_processing root span for this chain run.

        vCon processing is asynchronous (the producer enqueues, this
        worker dequeues later), so the relationship to any upstream
        trace is expressed as a span *link* rather than a parent-child
        edge. A link is attached only when ``self.context`` carries a
        valid trace_id/span_id pair — set by the producer via
        ``store_context_*`` before enqueue. When no upstream context
        is propagated (e.g. an adapter that doesn't speak OTel), the
        span is created with no links so that ``link.*`` and
        ``storage.*`` child spans still nest under a single root
        instead of becoming orphan traces.

        Returns:
            The span context manager (never None).
        """
        tracer = get_tracer(__name__)
        links = []
        if self.context:
            try:
                trace_id = int(self.context.get("trace_id", "0"), 16)
                span_id = int(self.context.get("span_id", "0"), 16)
                trace_flags = self.context.get("trace_flags", 0)
                if trace_id and span_id:
                    links.append(Link(SpanContext(
                        trace_id=trace_id,
                        span_id=span_id,
                        is_remote=True,
                        trace_flags=TraceFlags(trace_flags),
                    )))
            except Exception as e:
                logger.warning(
                    f"Failed to build parent link for vCon {self.vcon_id}: {e}"
                )

        return tracer.start_as_current_span(
            f"vcon_processing.{self.chain_details['name']}",
            links=links,
            attributes={
                "vcon_id": self.vcon_id,
                "chain_name": self.chain_details["name"],
                "vcon.uuid": self.vcon_id,
            },
        )

    def _wrap_up(self) -> None:
        """Handle post-processing operations for the vCon.

        Manages egress queue placement and storage operations after
        chain processing is complete. Storage operations can run in parallel
        when CONSERVER_PARALLEL_STORAGE is enabled.
        """
        egress_lists = self.chain_details.get("egress_lists", [])
        if egress_lists:
            logger.debug(
                "Forwarding vCon %s to egress lists: %s",
                self.vcon_id,
                ", ".join(egress_lists)
            )
            # Extract current trace context to propagate to next chain
            context = extract_otel_trace_context()
            for egress_list in egress_lists:
                # Store context BEFORE adding to egress list to avoid race condition
                # The conserver might pick up the vCon before context is stored
                if context:
                    store_context_sync(r, egress_list, self.vcon_id, context)
                queue.enqueue(egress_list, self.vcon_id)

        storage_backends = self.chain_details.get("storages", [])
        if storage_backends:
            logger.debug(
                "Saving vCon %s to storage backends: %s",
                self.vcon_id,
                ", ".join(storage_backends)
            )
            
            if is_parallel_storage_enabled() and len(storage_backends) > 1:
                # Parallel storage writes using ThreadPoolExecutor
                self._process_storage_parallel(storage_backends)
            else:
                # Sequential storage writes (original behavior)
                for storage_name in storage_backends:
                    self._process_storage(storage_name)

        logger.debug(
            "Completed chain %s processing for vCon: %s",
            self.chain_details["name"],
            self.vcon_id,
        )

    def _process_storage(self, storage_name: str) -> None:
        """Save vCon to a specified storage backend.

        Args:
            storage_name: Name of the storage backend to use
        """
        # Create a span for this storage operation - automatically inherits parent span context
        tracer = get_tracer(__name__)
        with tracer.start_as_current_span(
            f"storage.{storage_name}",
            attributes={
                "vcon_id": self.vcon_id,
                "storage_name": storage_name,
                "chain_name": self.chain_details["name"]
            }
        ):
            started = time.time()
            outcome = "success"
            try:
                logger.debug("Saving vCon %s to storage %s", self.vcon_id, storage_name)
                storage = Storage(storage_name)
                if not storage.accepts_encrypted_vcon and self._is_encrypted():
                    outcome = "skipped"
                    logger.info(
                        "Skipping storage %s for vCon %s: it is encrypted "
                        "(draft-ietf-vcon-vcon-core-05 section 6.4) and this storage "
                        "module does not store encrypted vCons.",
                        storage_name,
                        self.vcon_id,
                    )
                else:
                    storage.save(self.vcon_id)
            except Exception as e:
                outcome = "error"
                # Record exception in the span
                current_span = trace.get_current_span()
                if current_span:
                    current_span.set_status(Status(StatusCode.ERROR, str(e)))
                    current_span.record_exception(e)
                logger.error(
                    "Failed to save vCon %s to storage %s: %s - Moving to storage DLQ",
                    self.vcon_id,
                    storage_name,
                    str(e),
                    exc_info=True
                )
                # Dead-letter rather than re-raise. Re-raising would send the vCon
                # to the ingress DLQ, and replaying from there re-runs the whole
                # chain including transcription that already succeeded. This DLQ
                # replays the storage write alone.
                self._dead_letter_storage(storage_name)
            finally:
                duration_ms = round((time.time() - started) * 1000, 3)
                attrs = {"backend": storage_name, "outcome": outcome}
                increment_counter("conserver.storage.count", attributes=attrs)
                record_histogram("conserver.storage.duration_ms", duration_ms, attributes=attrs)

    def _dead_letter_storage(self, storage_name: str) -> None:
        """Record a failed storage write so the vCon can be replayed later.

        Pushes onto ``DLQ:storage:<backend>`` and extends the vCon's Redis TTL
        to ``VCON_DLQ_EXPIRY`` so the body outlives the default retention and
        is still there to replay. Mirrors what the ingress DLQ path does.

        Never raises: this already runs on an error path, and losing the vCon
        outright because Redis also hiccuped is the failure mode being fixed.
        """
        try:
            queue.enqueue_storage_dlq(
                storage_name, self.vcon_id, retention_seconds=VCON_DLQ_EXPIRY
            )
        except Exception:
            logger.error(
                "Could not durably dead-letter vCon %s for storage %s; manual recovery required",
                self.vcon_id,
                storage_name,
                exc_info=True,
            )

    def _process_storage_parallel(self, storage_backends: List[str]) -> None:
        """Save vCon to multiple storage backends concurrently.
        
        Uses ThreadPoolExecutor to write to all storage backends in parallel,
        which significantly improves throughput when multiple I/O-bound storage
        operations are configured (e.g., S3 + MongoDB + PostgreSQL).

        Args:
            storage_backends: List of storage backend names to write to
        """
        storage_started = time.time()
        logger.debug(
            "Starting parallel storage writes for vCon %s to %d backends",
            self.vcon_id,
            len(storage_backends)
        )
        
        with ThreadPoolExecutor(max_workers=len(storage_backends)) as executor:
            # Submit all storage operations concurrently. Pool threads start with an
            # empty context, so each write runs in its own copy of this thread's
            # context, which carries the chain span for its storage span to nest under.
            future_to_storage = {
                executor.submit(contextvars.copy_context().run, self._process_storage, storage_name): storage_name
                for storage_name in storage_backends
            }
            
            # Wait for all operations to complete and handle results
            for future in as_completed(future_to_storage):
                storage_name = future_to_storage[future]
                try:
                    future.result()
                except Exception as e:
                    # Error already logged in _process_storage, but log again for parallel context
                    logger.error(
                        "Parallel storage operation failed for %s on vCon %s: %s",
                        storage_name,
                        self.vcon_id,
                        str(e)
                    )
        
        storage_time = round(time.time() - storage_started, 3)
        logger.debug(
            "Completed parallel storage writes for vCon %s in %s seconds (%d backends)",
            self.vcon_id,
            storage_time,
            len(storage_backends),
            extra={
                "parallel_storage_time": storage_time,
                "storage_backend_count": len(storage_backends)
            }
        )

    def _process_tracers(self, in_vcon_uuid, out_vcon_uuid, links: list[str], link_index: int) -> bool:
        if "tracers" in config:
            for tracer_name in config["tracers"]:
                tracer = config["tracers"][tracer_name]
                tracer_options = tracer.get("options")
                try:
                    tracer_started = time.time()
                    logger.debug("Processing tracer %s for vCon: %s", tracer_name, self.vcon_id)
                    tracer_module_name = tracer["module"]
                    tracer_module = load_module("tracers", tracer_name, tracer_module_name, tracer.get("pip_name"))
                    # A tracer entry with no options, or with the key and no value (YAML null),
                    # gets the tracer module's default_options, as a storage entry does.
                    if tracer_options is None:
                        tracer_options = getattr(tracer_module, "default_options", None) or {}
                    tracer_module.run(in_vcon_uuid, out_vcon_uuid, tracer_name, links, link_index, tracer_options)
                    tracer_processing_time = round(time.time() - tracer_started, 3)
                    logger.debug(
                        "Completed tracer %s (module: %s) for vCon: %s in %s seconds",
                        tracer_name,
                        tracer_module_name,
                        out_vcon_uuid,
                        tracer_processing_time,
                        extra={
                            "tracer_processing_time": tracer_processing_time,
                            "tracer_name": tracer_name,
                            "tracer_module_name": tracer_module_name
                        }
                    )
                except Exception as e:
                    logger.error(
                        "Error in tracer %s (module: %s) for vCon %s: %s",
                        tracer_name,
                        tracer_module_name,
                        out_vcon_uuid,
                        str(e),
                        exc_info=True
                    )
                    # tracer_options is still None when the module failed to load
                    if tracer_options and tracer_options.get("dlq_vcon_on_error"):
                        raise

    def _process_link(self, links: list[str], link_index: int) -> bool:
        """Process a single link in the chain.

        Args:
            links: The list of links that can be run
            link_index: Which link to run

        Returns:
            bool: Whether the chain should continue processing
        """
        link_name = links[link_index]
        # CON-763: per-link, per-vCon — ~5k lines/s at BDS volume, 38 GiB/day of log storage
        logger.debug("Processing link %s for vCon: %s", link_name, self.vcon_id)
        link = config["links"][link_name]
# Create a span for this link - automatically inherits parent span context
        tracer = get_tracer(__name__)
        with tracer.start_as_current_span(
            f"link.{link_name}",
            attributes={
                "vcon_id": self.vcon_id,
                "link_name": link_name,
                "link_index": link_index,
                "chain_name": self.chain_details["name"]
            }
        ):
            raw_module_name = link["module"]
            raw_options = link.get("options")
            module_name, options = _resolve_link_module_and_options(
                raw_module_name, raw_options
            )
            module = load_module("links", link_name, module_name, link.get("pip_name"))

            # Extract parties for the after_link hook (tel + mailto from vCon parties array).
            parties = []
            try:
                _vcon = VconRedis().get_vcon(self.vcon_id)
                if _vcon is not None:
                    self._set_correlation_attributes(_vcon.vcon_dict)
                for party in (_vcon.parties or []) if _vcon else []:
                    tel = party.get("tel") if isinstance(party, dict) else getattr(party, "tel", None)
                    mailto = party.get("mailto") if isinstance(party, dict) else getattr(party, "mailto", None)
                    if tel:
                        parties.append(tel)
                    if mailto:
                        parties.append(mailto)
            except Exception:
                pass

            link_hook_config = options.get("after_link", {})
            try:
                if link_index == 0:
                    self._process_tracers(self.vcon_id, self.vcon_id, links, -1)
                started = time.time()
                should_continue_chain = module.run(self.vcon_id, link_name, options)
                after_link_hook.after_link(
                    self.vcon_id, link_name, module, options, link_hook_config, "success", None, parties
                )
                link_processing_time = round(time.time() - started, 3)
                # NB: do NOT include vcon.uuid here. This is a Histogram metric
                # — every unique attribute combination produces its own
                # OpenTelemetry time-series, so per-vCon labels would create
                # unbounded cardinality and break percentile aggregation across
                # vCons. Trace-level vcon.uuid lives on the span (see the
                # vcon_processing.<chain_name> span this block runs inside).
                record_histogram(
                    "conserver.link.execution_time",
                    link_processing_time,
                    attributes={
                        "link.name": link_name,
                        "chain.name": self.chain_details["name"],
                    },
                )
                increment_counter(
                    "conserver.link.count",
                    attributes={
                        "link_name": link_name,
                        "outcome": "success" if should_continue_chain else "halt",
                    },
                )
                logger.debug(
                    "Completed link %s (module: %s) for vCon: %s in %s seconds",
                    link_name,
                    module_name,
                    self.vcon_id,
                    link_processing_time,
                    extra={
                        "link_processing_time": link_processing_time,
                        "link_name": link_name,
                        "module_name": module_name
                    }
                )
                if should_continue_chain:
                    self._process_tracers(should_continue_chain, self.vcon_id, links, link_index)
                else:
                    self._process_tracers(self.vcon_id, self.vcon_id, links, link_index)
                return should_continue_chain
            except Exception as e:
                increment_counter(
                    "conserver.link.count",
                    attributes={"link_name": link_name, "outcome": "error"},
                )
                try:
                    after_link_hook.after_link(
                        self.vcon_id, link_name, module, options, link_hook_config, "error", e, parties
                    )
                except Exception:
                    pass
                # Record exception in the span
                current_span = trace.get_current_span()
                if current_span:
                    current_span.set_status(Status(StatusCode.ERROR, str(e)))
                    current_span.record_exception(e)
                logger.error(
                    "Error in link %s (module: %s) for vCon %s: %s",
                    link_name,
                    module_name,
                    self.vcon_id,
                    str(e),
                    exc_info=True
                )
                raise


def get_ingress_chain_map() -> IngressChainMap:
    """Build a mapping of ingress lists to their chain configurations.

    Returns:
        Dict mapping ingress list names to their chain configurations
    """
    chains = config.get("chains", {})
    ingress_details = {}
    for chain_name, chain_config in chains.items():
        for ingress_list in chain_config.get("ingress_lists", []):
            ingress_details[ingress_list] = {"name": chain_name, **chain_config}
    return ingress_details


def log_llen(list_name: str) -> None:
    """Log the current length of a Redis list.

    Args:
        list_name: Name of the Redis list to check
    """
    llen = queue.queue_length(list_name)
    logger.debug(
        "Queue status: %s has %s pending items",
        list_name,
        llen,
        extra={"queue_length": llen, "queue_name": list_name},
    )


def _handle_vcon(
    worker_name: str,
    ingress_list: str,
    vcon_id: str,
    chain_details: ChainConfig,
) -> None:
    """Run the full chain for one vCon: retrieve context, process, DLQ on error.

    Extracted from worker_loop so the same code path runs both serially and
    inside ThreadPoolExecutor workers when CONSERVER_VCON_CONCURRENCY > 1.
    """
    context = retrieve_context(r, ingress_list, vcon_id)
    if context:
        logger.debug(
            "[%s] Retrieved context for vCon %s from ingress list %s: %s",
            worker_name, vcon_id, ingress_list, context,
        )
    else:
        logger.debug("[%s] No context found for vCon %s from ingress list %s", worker_name, vcon_id, ingress_list)

    log_llen(ingress_list)
    logger.debug(
        "[%s] Processing vCon %s with chain configuration: %s",
        worker_name,
        vcon_id,
        {
            "chain_name": chain_details["name"],
            "links": chain_details.get("links", []),
            "storages": chain_details.get("storages", []),
            "egress_lists": chain_details.get("egress_lists", []),
            "timeout": chain_details.get("timeout"),
        },
    )

    vcon_chain_request = VconChainRequest(chain_details, vcon_id, context)
    processing_error = None
    # Track in-flight count via OTel UpDownCounter. +1 on entry, -1 in finally.
    # Attribute by chain.name so the gauge groups load by chain. Per-vCon
    # uuid is NOT included — it would explode cardinality (cf. CON-561
    # follow-up on the link histogram).
    inflight_attrs = {"chain.name": chain_details["name"]}
    add_updown_counter("conserver.vcons.inflight", 1, attributes=inflight_attrs)
    try:
        context = context or {}
        context["ingress_list"] = ingress_list
        if not hook.before_processing(vcon_id, chain_details, context):
            logger.info(
                "[%s] before_processing skipped vCon %s on ingress %s",
                worker_name, vcon_id, ingress_list,
            )
            return
        vcon_chain_request.process()
    except Exception as e:
        processing_error = e
        logger.error(
            "[%s] Critical error processing vCon %s: %s - Moving to DLQ",
            worker_name, vcon_id, str(e), exc_info=True,
        )
        logger.info("[%s] Moving vCon %s to DLQ (ingress=%s)", worker_name, vcon_id, ingress_list)
        queue.enqueue_dlq(ingress_list, vcon_id)
        if VCON_DLQ_EXPIRY > 0:
            queue.set_vcon_ttl(vcon_id, VCON_DLQ_EXPIRY)
    finally:
        add_updown_counter("conserver.vcons.inflight", -1, attributes=inflight_attrs)
        hook.after_processing(
            vcon_chain_request.vcon_id,
            chain_details,
            context,
            error=processing_error,
        )


def worker_loop(worker_id: int) -> None:
    """Run one worker and flush its telemetry on the way out, normal or not.

    A forked multiprocessing child exits through ``os._exit``, which skips ``atexit``, so the
    ``atexit`` hooks on the tracer and meter providers never run there. Without this, the last
    batch of spans and metrics from every worker is lost.
    """
    try:
        _worker_loop_inner(worker_id)
    finally:
        shutdown_tracer_provider()
        shutdown_meter_provider()


def _worker_loop_inner(worker_id: int) -> None:
    """Worker process main loop for vCon processing.

    Each worker independently polls Redis queues and processes vCons.
    Multiple workers can run concurrently, with Redis BLPOP providing
    atomic distribution of work items.

    Module imports are done here (rather than in main()) to reduce memory
    when using 'spawn' start method, as each worker only loads what it needs.

    Args:
        worker_id: Unique identifier for this worker (1-based)
    """
    global config, shutdown_requested, r, queue, imported_modules

    # Initialize error tracking in this worker process
    init_error_tracker()

    # Re-instrument OpenAI in this worker process.
    # When using 'spawn', worker_loop runs in a fresh process where openai is
    # imported after the parent's init_tracing() call, so the parent's patch
    # does not carry over. Re-calling here ensures LLM spans are captured
    # regardless of start method (fork or spawn).
    init_tracing()

    # Re-initialize Redis client + queue in worker process
    r = redis_mgr.get_client()
    queue = VconQueue(r)

    # Register Redis-derived gauges. ingress_list.length samples LLEN per
    # configured ingress + DLQ; redis.memory_used_bytes samples INFO memory.
    # The ingress callback re-reads chain config on every tick, so new ingress
    # lists begin emitting series automatically without a worker restart.
    from lib.queue_metrics import register_ingress_list_length_gauge, register_redis_memory_gauge
    register_ingress_list_length_gauge(r)
    register_redis_memory_gauge(r)

    # Re-register signal handler in worker process
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)
    
    worker_name = f"Worker-{worker_id}"
    logger.info("%s started (PID %s)", worker_name, os.getpid())
    
    # Load config-specified modules in this worker process
    # This defers heavy imports until worker starts, reducing memory with 'spawn'
    config = get_config()
    imports = config.get("imports", {})
    if imports:
        logger.info("[%s] Loading %d required modules", worker_name, len(imports))
        load_imports(imports, worker_name)

    vcon_concurrency = get_vcon_concurrency()
    executor: Optional[ThreadPoolExecutor] = None
    in_flight: Dict[object, str] = {}
    if vcon_concurrency > 1:
        executor = ThreadPoolExecutor(
            max_workers=vcon_concurrency,
            thread_name_prefix=f"{worker_name}-vcon",
        )
        logger.info(
            "[%s] Per-worker vCon concurrency enabled (max in-flight=%d)",
            worker_name, vcon_concurrency,
        )

    while not shutdown_requested:
        # Refresh configuration on each iteration
        config = get_config()
        logger.debug("[%s] Refreshed configuration", worker_name)
        
        ingress_chain_map = get_ingress_chain_map()
        all_ingress_lists = list(ingress_chain_map.keys())
        logger.debug("[%s] Monitoring ingress lists: %s", worker_name, all_ingress_lists)

        if not all_ingress_lists:
            logger.warning("[%s] No ingress lists configured, retrying in 15s", worker_name)
            time.sleep(15)
            continue

        logger.debug("[%s] Waiting for vCon on ingress lists (timeout: 15s)", worker_name)
        popped_item = queue.dequeue(all_ingress_lists, timeout=15)
        if not popped_item:
            if shutdown_requested:
                logger.info("[%s] Shutdown requested, exiting", worker_name)
                break
            logger.debug("[%s] No items received within timeout period", worker_name)
            continue

        ingress_list, vcon_id = popped_item
        logger.debug("[%s] Received vCon %s from ingress list %s", worker_name, vcon_id, ingress_list)
        increment_counter(
            "conserver.main_loop.count_vcons_received",
            attributes={"ingress_list": ingress_list},
        )

        if shutdown_requested:
            logger.info(
                "[%s] Shutdown requested, returning vCon %s to queue %s",
                worker_name,
                vcon_id,
                ingress_list
            )
            # enqueue at the head so the next worker picks this vCon up first.
            queue.enqueue_front(ingress_list, vcon_id)
            break

        chain_details = ingress_chain_map[ingress_list]

        if executor is None:
            # Serial path (CONSERVER_VCON_CONCURRENCY=1): preserves original behaviour
            _handle_vcon(worker_name, ingress_list, vcon_id, chain_details)
        else:
            # Concurrent path: dispatch to thread pool, back-pressure on next iteration
            future = executor.submit(
                _handle_vcon, worker_name, ingress_list, vcon_id, chain_details
            )
            in_flight[future] = vcon_id
            future.add_done_callback(lambda f: in_flight.pop(f, None))
            # Block submitting more work until we drop below the concurrency limit
            while len(in_flight) >= vcon_concurrency and not shutdown_requested:
                wait(list(in_flight.keys()), return_when=FIRST_COMPLETED, timeout=1)
                # done callback pops finished futures; loop until in_flight shrinks

    if executor is not None:
        logger.info("[%s] Draining in-flight vCons before exit (%d remaining)", worker_name, len(in_flight))
        executor.shutdown(wait=True)

    logger.info("%s exiting", worker_name)


def main() -> None:
    """Main server entry point for vCon processing.

    Initializes the server and either runs the processing loop directly 
    (single worker) or spawns multiple worker processes (multi-worker mode)
    based on CONSERVER_WORKERS setting.
    
    Multi-worker mode enables parallel processing of vCons across multiple
    processes, improving throughput for I/O-bound workloads.
    
    Module imports are deferred to worker_loop() to reduce memory usage
    when using the 'spawn' start method.
    """
    global worker_processes
    
    # Print version information on startup
    version_info = get_version_info()
    logger.info(
        "Starting %s",
        get_version_string(),
        extra={"version_info": version_info}
    )
    logger.info(
        "Version: %s | Commit: %s | Built: %s",
        version_info["version"],
        version_info["git_commit"],
        version_info["build_time"]
    )

    worker_count = get_worker_count()
    # With several workers each child builds its own tracer provider after the fork, so the parent
    # skips it and does not hand every child an idle one.
    init_tracing(build_provider=worker_count <= 1)

    parallel_storage = is_parallel_storage_enabled()
    start_method = get_start_method()
    
    # Configure multiprocessing start method if specified
    if start_method and worker_count > 1:
        try:
            multiprocessing.set_start_method(start_method, force=True)
            logger.info("Multiprocessing start method set to: %s", start_method)
        except RuntimeError as e:
            logger.warning(
                "Could not set start method to %s (may already be set): %s",
                start_method,
                str(e)
            )
    
    current_start_method = multiprocessing.get_start_method()
    logger.info(
        "Worker configuration: workers=%d, vcon_concurrency=%d, parallel_storage=%s, start_method=%s",
        worker_count,
        get_vcon_concurrency(),
        parallel_storage,
        current_start_method,
    )
    
    logger.info("Initializing vCon server")
    global config
    config = get_config()
    logger.debug(
        "Loaded initial configuration: %s",
        {k: v for k, v in config.items() if k not in ['links', 'chains']}
    )

    follower.start_followers()
    
    if worker_count > 1:
        # Multi-worker mode: spawn worker processes
        logger.info("Starting %d worker processes", worker_count)
        
        for i in range(worker_count):
            worker_id = i + 1
            process = multiprocessing.Process(
                target=worker_loop,
                args=(worker_id,),
                name=f"vcon-worker-{worker_id}"
            )
            process.start()
            worker_processes.append(process)
            logger.info("Started Worker-%d (PID %s)", worker_id, process.pid)
        
        logger.info("All %d workers started, main process monitoring", worker_count)
        
        # Main process waits for all workers to complete
        try:
            while not shutdown_requested:
                # Check worker health periodically
                time.sleep(5)
                
                for i, process in enumerate(worker_processes):
                    if not process.is_alive() and not shutdown_requested:
                        worker_id = i + 1
                        logger.warning(
                            "Worker-%d (PID %s) died unexpectedly, restarting",
                            worker_id,
                            process.pid
                        )
                        # Restart the worker
                        new_process = multiprocessing.Process(
                            target=worker_loop,
                            args=(worker_id,),
                            name=f"vcon-worker-{worker_id}"
                        )
                        new_process.start()
                        worker_processes[i] = new_process
                        logger.info("Restarted Worker-%d (new PID %s)", worker_id, new_process.pid)
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received, shutting down workers")
            signal_handler(signal.SIGINT, None)
        
        # Wait for all workers to finish
        logger.info("Waiting for workers to finish...")
        for process in worker_processes:
            process.join(timeout=30)
            if process.is_alive():
                logger.warning("Worker %s did not exit gracefully, terminating", process.name)
                process.terminate()
                process.join(timeout=5)
        
        logger.info("All workers stopped")
    else:
        # Single-worker mode: run directly in main process
        logger.info("Server initialization complete, starting main processing loop (single worker)")
        worker_loop(1)


if __name__ == "__main__":
    main()
